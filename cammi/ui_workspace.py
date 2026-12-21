# Cammi - the dock panel: simulation run, colored path in 3D, coloring controls,
# playback with a marker, the chart and the data column, graph stack and legend,
# keyboard shortcuts and a Refresh button, the tabs on the right, the violation list.
# The button in InitGui.py calls toggle(): it opens the panel, or closes it if it is already open.
# When the panel opens, the simulation runs on the active document, the numbers go to the Report view
# and the toolpath is drawn in the 3D view. When the panel closes, everything is removed again.

import contextlib
import time

import FreeCADGui as Gui
from PySide import QtCore, QtWidgets
from cammi import log

DOCK_NAME = "CammiDock"
REPORT_VIEW_NAME = "Report view"
# How the bottom width is shared: (Report view + Python console group, Cammi). Change the numbers to taste.
PANEL_SPLIT = (0.30, 0.70)
# The width of the Cammi panel is remembered: while FreeCAD runs (_dock_width) and between runs (FreeCAD parameter).
SETTINGS = "User parameter:BaseApp/Preferences/Mod/Cammi"
_dock_width = 0

# what is currently shown in the 3D view (None when nothing is)
_path_view = None
_rapid_view = None
_stock = None
_trail = None
_marker_view = None
_playback = None
_stack = None
_tabs = None
_splitter = None
_hints = None
_token = None            # identifies the current panel (see open_workspace)
_doc_name = None         # the document Cammi simulated
_doc_watch = None        # closes Cammi when that document is closed
_calculation = None      # the simulation that is running now (_Calculation), or None
_last_run = None         # key numbers of the run shown now, for the comparison after Refresh (_run_numbers)


class _DocWatch:
    """FreeCAD calls slotDeletedDocument when a document is closed, BEFORE its 3D view is gone. If it is
    the document Cammi shows, Cammi closes first, so it can still take its drawings out of that view and
    give back the visibility of the objects it hid. Registered only while Cammi is open (costs nothing
    in between). Tested also with a second document open."""

    def slotDeletedDocument(self, gui_doc):
        try:
            name = gui_doc.Document.Name
        except Exception:
            name = None
        if name is not None and name == _doc_name and _find_dock() is not None:
            import FreeCAD
            FreeCAD.Console.PrintMessage("Cammi: the document '%s' is being closed, Cammi closes too.\n" % name)
            close_workspace()
        elif name is not None and _calculation is not None and name == _calculation.doc_name:
            _calculation.cancel()               # a Refresh was reading another document than the one shown


def _watch_document(on):
    global _doc_watch
    if on and _doc_watch is None:
        try:
            _doc_watch = _DocWatch()
            Gui.addDocumentObserver(_doc_watch)
        except Exception as e:
            import FreeCAD
            _doc_watch = None
            FreeCAD.Console.PrintMessage("Cammi: cannot watch for the document closing: %s\n" % e)
    elif not on and _doc_watch is not None:
        # Removed a moment later: this may run inside the observer's own call (the document is closing),
        # and FreeCAD must not lose the observer while it is calling it.
        old = _doc_watch
        _doc_watch = None

        def remove(old=old):
            try:
                Gui.removeDocumentObserver(old)
            except Exception:
                pass

        QtCore.QTimer.singleShot(0, remove)


class _WidthWatcher(QtCore.QObject):
    """Keeps track of the width of the Cammi panel, so a new panel (after Refresh, or after closing
    and opening) gets the same width. Dragging the divider next to the Report view changes it."""

    def eventFilter(self, obj, ev):
        global _dock_width
        if ev.type() == QtCore.QEvent.Resize:
            try:
                if obj.isVisible() and not obj.isFloating() and obj.width() > 250:
                    _dock_width = obj.width()
            except Exception:
                pass
        return False


def _saved_dock_width():
    import FreeCAD
    if _dock_width > 0:
        return _dock_width
    try:
        return FreeCAD.ParamGet(SETTINGS).GetInt("DockWidth", 0)
    except Exception:
        return 0


def _save_dock_width():
    import FreeCAD
    if _dock_width > 0:
        try:
            FreeCAD.ParamGet(SETTINGS).SetInt("DockWidth", int(_dock_width))
        except Exception:
            pass


def _main_window():
    return Gui.getMainWindow()


def _find_dock():
    return _main_window().findChild(QtWidgets.QDockWidget, DOCK_NAME)


def is_open():
    dock = _find_dock()
    return dock is not None and dock.isVisible()


def _tabbed_with(mw, dock):
    """Names of the panels that share a tab group with this dock."""
    try:
        return [d.windowTitle() for d in mw.tabifiedDockWidgets(dock)]
    except Exception:
        return ["?"]


def _place_dock(mw, dock, dock_width=0):
    """Give the panel its own place, NOT a tab in the Report view / Python console group.
    Several ways are tried in turn; the first one that does not end up as a tab wins.
    dock_width = the width (pixels) the panel had last time; 0 = use PANEL_SPLIT.
    What happened is printed in the Report view (lines starting with "Cammi layout:")."""
    import FreeCAD
    Qt = QtCore.Qt
    report = mw.findChild(QtWidgets.QDockWidget, REPORT_VIEW_NAME)

    def bottom_side_by_side():
        mw.addDockWidget(Qt.BottomDockWidgetArea, dock, Qt.Horizontal)
        # Share the width: the Report view / Python console group gets less, Cammi gets more.
        if report is not None and not report.isFloating():
            total = report.width() + dock.width()
            if total < 600:
                total = mw.width()
            if dock_width > 0:
                px = max(300, min(int(dock_width), total - 250))
                sizes = [total - px, px]
            else:
                sizes = [int(total * PANEL_SPLIT[0]), int(total * PANEL_SPLIT[1])]
            mw.resizeDocks([report, dock], sizes, Qt.Horizontal)

    def bottom_stacked():
        mw.addDockWidget(Qt.BottomDockWidgetArea, dock, Qt.Vertical)

    def right_side_wide():
        mw.addDockWidget(Qt.RightDockWidgetArea, dock)
        mw.resizeDocks([dock], [int(mw.width() * 0.35)], Qt.Horizontal)

    ways = [("bottom area, side by side", bottom_side_by_side),
            ("bottom area, stacked", bottom_stacked),
            ("right side, wide", right_side_wide)]
    for name, way in ways:
        try:
            mw.removeDockWidget(dock)
            way()
            dock.show()
            tabbed = _tabbed_with(mw, dock)
        except Exception as e:
            log.detail("Cammi layout: '%s' failed: %s\n" % (name, e))
            continue
        if not tabbed:
            return
        log.detail("Cammi layout: '%s' made a tab together with %s.\n" % (name, tabbed))
    log.detail("Cammi layout: every way ended as a tab; leaving it as a tab.\n")
    mw.addDockWidget(Qt.BottomDockWidgetArea, dock)
    dock.show()


def _new_content():
    """The empty inside of the panel."""
    content = QtWidgets.QWidget()
    content.setFocusPolicy(QtCore.Qt.ClickFocus)      # a click gives the panel the keyboard focus
    content_layout = QtWidgets.QVBoxLayout(content)
    content_layout.setContentsMargins(4, 4, 4, 4)
    return content


def open_workspace():
    """Open the panel."""
    global _token
    t_begin = time.perf_counter()
    mw = _main_window()
    dock = _find_dock()
    is_new = dock is None
    if dock is None:
        dock = QtWidgets.QDockWidget("Cammi", mw)
        dock.setObjectName(DOCK_NAME)
        # When the user closes the panel with its X, remove it completely.
        dock.setAttribute(QtCore.Qt.WA_DeleteOnClose, True)
        # Whatever way the panel goes away, clean up the 3D view. The token makes sure that an old,
        # already replaced panel (after Refresh) cannot clean up the new one when it is finally deleted.
        token = object()
        _token = token
        dock.destroyed.connect(lambda *a, t=token: _cleanup() if t is _token else None)

        dock.setWidget(_new_content())

        _place_dock(mw, dock, _saved_dock_width())
        dock.installEventFilter(_WidthWatcher(dock))
    dock.show()
    dock.raise_()
    if is_new:
        global _calculation
        _calculation = _Calculation(dock, t_begin)
        _calculation.start()


@contextlib.contextmanager
def _in_document(name):
    """The 3D drawings go into the view of the active document, and the legend into the view tab in front: make
    that the document Cammi simulated while they are made (another one may have been opened during the
    calculation), then go back to where the user was."""
    import FreeCAD
    now = FreeCAD.ActiveDocument.Name if FreeCAD.ActiveDocument is not None else None
    if now == name:
        yield
        return
    mw, window = _main_window(), None
    mdi = mw.findChild(QtWidgets.QMdiArea)
    if mdi is not None:
        window = mdi.activeSubWindow() or mdi.currentSubWindow()
    FreeCAD.setActiveDocument(name)
    try:
        Gui.getMainWindow().setActiveWindow(Gui.getDocument(name).ActiveView)
    except Exception as e:
        log.detail("Cammi: could not bring the 3D view to the front: %s\n" % e)
    try:
        yield
    finally:
        if now is not None and now in FreeCAD.listDocuments():
            FreeCAD.setActiveDocument(now)
            if window is not None:
                mdi.setActiveSubWindow(window)


class _Calculation(QtCore.QObject):
    """Simulates the job and then fills the panel. In short slices on FreeCAD's own thread (FreeCAD's objects
    must not be used from another one), so FreeCAD keeps working meanwhile. A job that is done within
    FIRST_SLICE shows no progress bar at all (when the panel opens; a Refresh always shows it).
    refresh = True: the panel keeps showing the results it has, with the progress bar in its playback row, until
    the new ones are there; the panel itself stays, so its size does not change. Cancel keeps the old results."""

    FIRST_SLICE = 0.5       # s
    SLICE = 0.03            # s: longer = a little sooner done, but FreeCAD less smooth meanwhile

    def __init__(self, dock, t_begin, refresh=False):
        super().__init__(dock)
        self.dock, self.t_begin, self.refresh = dock, t_begin, refresh
        self.steps, self.box, self.doc_name = None, None, None
        self.timer = QtCore.QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setTimerType(QtCore.Qt.PreciseTimer)
        self.timer.timeout.connect(self._tick)

    @property
    def running(self):
        return self.steps is not None

    def start(self):
        self.t_panel = time.perf_counter()
        self.doc_name, self.steps = simulation_steps()
        if self.steps is None:
            return
        if self.refresh:
            self._show(0.0, "reading the job")      # at once: the click on Refresh is seen to work
            self.timer.start(20)                    # (time to draw it)
            return
        self._show_document()
        self._work(self.FIRST_SLICE)

    def _show_document(self):
        """From now on the panel is about this document (closing it closes Cammi)."""
        global _doc_name
        _doc_name = self.doc_name
        _watch_document(True)
        _set_title(self.dock)

    def stop(self):
        """The panel is closing."""
        self.timer.stop()
        if self.steps is not None:
            self.steps.close()
            self.steps = None

    def cancel(self):
        """The Cancel button: a Refresh keeps the results that are shown, else the panel closes."""
        if self.refresh:
            self.stop()
            self._hide()
        else:
            close_workspace()

    def _tick(self):
        if self.steps is not None:
            self._work(self.SLICE)

    def _work(self, seconds):
        end = time.perf_counter() + seconds
        try:
            while True:
                share, what = next(self.steps)
                if time.perf_counter() >= end:
                    break
        except StopIteration as e:
            self.steps = None
            self._done(e.value)
            return
        except Exception as e:
            self.steps = None
            self._failed(e)
            return
        self._show(share, what)
        self.timer.start(1)

    def _make_box(self):
        self.box = QtWidgets.QWidget()
        self.label = None
        self.bar = QtWidgets.QProgressBar()
        self.bar.setRange(0, 100)
        cancel = QtWidgets.QPushButton("Cancel")
        cancel.setFocusPolicy(QtCore.Qt.NoFocus)            # the space bar stays play / pause
        cancel.clicked.connect(lambda _=False: QtCore.QTimer.singleShot(0, self.cancel))
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.bar, 1)
        row.addWidget(cancel)
        if self.refresh:
            # in the playback row, in the place of the mouse hints: nothing else moves
            cancel.setToolTip("Stop, and keep the results that are shown")
            self.bar.setFormat("Refreshing %p%")
            height = _playback.btn_refresh.height()
            self.bar.setFixedHeight(min(height, self.bar.sizeHint().height()))
            cancel.setFixedHeight(min(height, cancel.sizeHint().height()))
            self.bar.setFixedWidth(180)
            row.setContentsMargins(0, 0, 0, 0)
            self.box.setLayout(row)
            _playback.btn_refresh.setEnabled(False)
            _hints.hide()
            _playback.row.addWidget(self.box)
            return
        cancel.setToolTip("Stop calculating and close Cammi")
        self.label = QtWidgets.QLabel()
        self.bar.setMaximumWidth(420)
        row.addStretch(1)
        col = QtWidgets.QVBoxLayout(self.box)
        col.setContentsMargins(12, 12, 12, 12)
        col.addWidget(self.label)
        col.addLayout(row)
        col.addStretch(1)
        self.dock.widget().layout().addWidget(self.box, 1)

    def _show(self, share, what):
        if self.box is None:
            self._make_box()
        text = "Calculating: %s" % what
        if self.label is None:
            if self.bar.toolTip() != text:
                self.bar.setToolTip(text)
        elif self.label.text() != text:
            self.label.setText(text)
        self.bar.setValue(max(self.bar.value(), int(100.0 * share)))      # (does nothing when it is the same)

    def _hide(self):
        if self.box is None:
            return
        self.box.hide()
        self.box.setParent(None)
        self.box.deleteLater()
        self.box = None
        if self.refresh:
            _hints.show()
            _playback.btn_refresh.setEnabled(True)

    def _failed(self, error):
        global _doc_name
        self._hide()
        if not self.refresh:
            _doc_name = None
            _watch_document(False)
        if isinstance(error, RuntimeError):         # a message for the user (build_steps)
            QtWidgets.QMessageBox.information(None, "Cammi", str(error))
        else:
            import FreeCAD
            import traceback
            FreeCAD.Console.PrintError("Cammi: the simulation failed:\n%s\n" % "".join(
                traceback.format_exception(type(error), error, error.__traceback__)))

    def _done(self, data):
        t_sim = time.perf_counter()
        self.dock.setUpdatesEnabled(False)          # the old and new contents change places in one go
        try:
            with _in_document(self.doc_name):
                state = self._empty_panel() if self.refresh else self._hide()
                report_simulation(data, t_sim - self.t_panel)
                show_path(data)
                t_path = time.perf_counter()
                _add_controls(self.dock, data, state)
        finally:
            self.dock.setUpdatesEnabled(True)
        _print_startup_times(self.t_begin, self.t_panel, t_sim, t_path, time.perf_counter())

    def _empty_panel(self):
        """Refresh: take the old results out of the panel and the 3D view. Returns what to keep: position,
        graphs, limits, zoom and speed, as they are at this moment."""
        state = _panel_state()
        old = self.dock.widget()
        focus = QtWidgets.QApplication.focusWidget()
        had_focus = focus is not None and (focus is old or old.isAncestorOf(focus))
        _cleanup()
        self.dock.setWidget(_new_content())
        old.hide()
        old.deleteLater()
        if had_focus:
            self.dock.widget().setFocus()
        self._show_document()
        return state


def _set_title(dock):
    """Panel title "Cammi - <document>": shows which job Cammi is about when another document is active.
    Set once when the panel opens (the label as shown in the tree; a rename shows after Refresh)."""
    import FreeCAD
    try:
        dock.setWindowTitle("Cammi – %s" % FreeCAD.getDocument(_doc_name).Label)
    except Exception:
        pass                                # no document: keep "Cammi"


def _print_summary(data, stack, issues):
    """The one line Cammi always writes at start (details: Settings > Report)."""
    import os
    from cammi import data_builder
    total = data_builder.cycle_times(data).total
    name = os.path.splitext(os.path.basename(getattr(data, "doc_file", "") or ""))[0] or (_doc_name or "")
    parts = ["Cammi: %s%s, cycle time %s." % (name + ": " if name else "",
                                               data_builder.plural(len(data.per_op), "operation"),
                                               data_builder.clock(total))]
    m = stack.metrics.get("chipthick")
    mat = getattr(data, "material", None)
    if m and mat is not None and getattr(mat, "name", None):
        words = {"estimate": "Cammi's table", "tool bit": "the tool bit's chip load",
                 "highest": "the highest in the job", "yours": "your own",
                 "saved for this tool and material": "your saved limit"}
        count = {}
        for row in m["tools"]:
            w = words.get(row["source"].split(" (")[0], row["source"].split(" (")[0])
            count[w] = count.get(w, 0) + 1
        kinds = ["%s (%d tool%s)" % (w, n, "" if n == 1 else "s") for w, n in count.items()]
        parts.append("Chip thickness targets for %s: %s." % (mat.name, ", ".join(kinds)))
    found = []
    for key, one, many in (("body_hits", "holder collision", "holder collisions"),
                           ("gouges", "gouge", "gouges"),
                           ("hits", "rapid collision", "rapid collisions"),
                           ("deep_hits", "cut deeper than the edge", "cuts deeper than the edge"),
                           ("neck_hits", "thread mill neck rub", "thread mill neck rubs"),
                           ("plunges", "plunge too fast", "plunges too fast"),
                           ("violations", "stretch over the limit", "stretches over the limit"),
                           ("thin", "stretch with a chip too thin", "stretches with a chip too thin")):
        count = len(getattr(issues, key, []))
        if count:
            found.append(data_builder.plural(count, one, many))
    parts.append(("To look at (Issues tab): " + ", ".join(found) + ".") if found else "No issues found.")
    if not log.detailed():
        parts.append("More in the Report view: Settings > Report.")
    log.say(" ".join(parts))


ISSUE_KINDS = (("body_hits", "holder collisions"), ("gouges", "gouges"), ("hits", "rapid collisions"),
               ("deep_hits", "cuts deeper than the edge"), ("neck_hits", "thread mill neck rubs"),
               ("plunges", "plunges too fast"),
               ("violations", "stretches over the limit"), ("thin", "stretches with a chip too thin"))


def _run_numbers(data, issues):
    """The key numbers of a run, kept for the comparison after the next Refresh (a few kB): document,
    cycle time, issue counts per kind, feed / plunge feed / rpm per tool controller, operations."""
    from cammi import data_builder
    ct = data_builder.cycle_times(data)
    tcs, last_op = {}, None
    for r in data.records:
        if r.op == last_op:
            continue
        last_op = r.op
        info = r.info
        tcs.setdefault(info.get("label", ""), (float(info.get("horiz_feed", 0.0) or 0.0),
                                               float(info.get("vert_feed", 0.0) or 0.0),
                                               float(info.get("rpm", 0.0) or 0.0)))
    return {"doc": _doc_name, "total": ct.total,
            "issues": {key: len(getattr(issues, key, []) or []) for key, _w in ISSUE_KINDS},
            "tcs": tcs, "ops": [o.op for o in ct.ops]}


def _comparison_line(before, now):
    """One line: what changed since the last Refresh (settings Cammi can see), the cycle time, the issues.
    None when there is nothing to compare (first run, another document)."""
    from cammi import data_builder
    if not before or before.get("doc") != now.get("doc"):
        return None
    changes = []
    for tc, (feed, vfeed, rpm) in now["tcs"].items():
        old = before["tcs"].get(tc)
        if old is None:
            changes.append("new tool controller %s" % tc)
            continue
        for word, a, b in (("feed", old[0], feed), ("plunge feed", old[1], vfeed), ("rpm", old[2], rpm)):
            if abs(a - b) > 0.5:
                changes.append("%s of %s %.0f \u2192 %.0f" % (word, tc, a, b))
    added = [op for op in now["ops"] if op not in before["ops"]]
    gone = [op for op in before["ops"] if op not in now["ops"]]
    if added:
        changes.append("operations added: " + ", ".join(added))
    if gone:
        changes.append("operations gone: " + ", ".join(gone))
    if not changes:
        changes.append("no feed or rpm changed (a change in the operations themselves is not named)")
    diff = now["total"] - before["total"]
    if abs(diff) * 60.0 < 0.5:
        time_part = "Cycle time %s, the same" % data_builder.clock(now["total"])
    else:
        time_part = "Cycle time %s \u2192 %s (%s%s)" % (
            data_builder.clock(before["total"]), data_builder.clock(now["total"]),
            "\u2212" if diff < 0 else "+", data_builder.clock(abs(diff)))
    moved = ["%s %d \u2192 %d" % (what, before["issues"].get(key, 0), now["issues"][key])
             for key, what in ISSUE_KINDS if before["issues"].get(key, 0) != now["issues"][key]]
    issue_part = ("Issues: " + ", ".join(moved)) if moved else "Issues unchanged"
    return "Cammi: since the last Refresh: %s. %s. %s." % ("; ".join(changes), time_part, issue_part)


def _print_comparison(data, issues, before):
    """Remember this run's key numbers; after a Refresh write one line with what changed (option A: the
    run just before the Refresh; no panel changes, the Report view only)."""
    global _last_run
    try:
        now = _run_numbers(data, issues)
    except Exception as e:                       # never break the panel over this line
        log.detail("Cammi: no run comparison (%s)\n" % e)
        _last_run = None
        return
    line = _comparison_line(before, now)
    _last_run = now
    if line:
        log.say(line)


def _print_startup_times(t_begin, t_panel, t_sim, t_path, t_end):
    """One line in the Report view: where the start-up time went."""
    import FreeCAD
    ms_colors = getattr(_path_view, "ms_colors", 0.0) if _path_view is not None else 0.0
    log.detail(
        "Cammi: start-up %.1f s in total: panel %.1f, reading the job and simulating %.1f, "
        "colored path %.1f, controls and colors %.1f (colors of the path: %.0f ms).\n"
        % (t_end - t_begin, t_panel - t_begin, t_sim - t_panel, t_path - t_sim,
           t_end - t_path, ms_colors))


def _panel_state():
    """What Refresh keeps: position, graphs, limits, zoom, speed, tabs, and the numbers of this run."""
    state = {}
    if _stack is not None:
        state["stack"] = _stack.get_state()
    if _playback is not None:
        state["playback"] = _playback.get_state()
    if _tabs is not None:
        state["tabs"] = _tabs.get_state()
    if _splitter is not None:
        state["splitter"] = _splitter.sizes()
    if _last_run is not None:
        state["run"] = _last_run
    return state


def refresh_workspace():
    """Read the job and simulate again. The panel keeps showing the old results until the new ones are there, and
    keeps position, graphs, limits, zoom and speed."""
    global _calculation
    dock = _find_dock()
    if dock is None or _playback is None or (_calculation is not None and _calculation.running):
        return
    _calculation = _Calculation(dock, time.perf_counter(), refresh=True)
    _calculation.start()


def simulation_steps():
    """(name of the active document, its simulation to be run bit by bit: data_builder.build_steps), or
    (None, None) if it cannot start."""
    import FreeCAD
    try:
        from cammi import cam_sim_core, data_builder
    except ImportError as e:
        QtWidgets.QMessageBox.information(
            None, "Cammi",
            "A Cammi file could not be loaded:\n%s\n\n"
            "Are cam_sim_core.py and data_builder.py both inside the cammi folder?" % e)
        return None, None
    doc = FreeCAD.ActiveDocument
    if doc is None:
        QtWidgets.QMessageBox.information(None, "Cammi", "No document is open.")
        return None, None
    return doc.Name, data_builder.build_steps(doc, cam_sim_core)


def report_simulation(data, seconds):
    """Print the numbers in the Report view."""
    from cammi import cam_sim_core, data_builder
    lines = data_builder.report_lines(data)
    log.detail("Cammi result (addon, core version %s):\n%s\n"
               "Cammi: reading the job and simulating took %.1f s.\n"
               % (getattr(cam_sim_core, "CORE_VERSION", "?"), "\n".join(lines), seconds))
    if not log.detailed():
        # what was not simulated, and notes on tools that change something: always, each once. The "profile
        # check" (the tool's 3D shape against its numbers) is a measurement only: with the details
        said = set()
        for line in lines:
            text = line.strip()
            if text.startswith(("SKIPPED", "note:")) and "profile check" not in text and text not in said:
                said.add(text)
                log.say("Cammi: " + text)


def show_path(data):
    """Create the toolpath in the 3D view. The colors are set by the controls (_add_controls)."""
    global _path_view, _rapid_view
    import time
    import FreeCAD
    from cammi import views_3d
    t0 = time.perf_counter()
    views_3d.clear_overlays()            # leftovers of an earlier run or of the old Cammi macro
    view = views_3d.PathView(data.records)
    view.attach()
    _path_view = view
    _rapid_view = views_3d.RapidView(data.sim.rapids)
    _rapid_view.attach()
    log.detail(
        "Cammi: colored path %d pieces, %d points, built in %.0f ms (collecting %.0f, sending shape %.0f)%s.\n"
        % (view.n_pieces, view.n_points, (time.perf_counter() - t0) * 1000.0,
           getattr(view, "ms_prepare", 0.0), getattr(view, "ms_send", 0.0),
           "; SLOW WAY used for %d fields" % view.slow_fields if getattr(view, "slow_fields", 0) else ""))


def _add_controls(dock, data, state=None):
    """Fill the panel. Left: data column (tool card, values, position, time). Middle/right: the graphs with the
    playback row under them. The row also holds the buttons that show/hide the graphs."""
    global _marker_view, _playback, _stack, _tabs, _splitter, _stock, _trail, _hints
    from cammi import (ui_gcode, ui_graphs, ui_hider, ui_hints, ui_issues, ui_overlay, ui_playback,
                       ui_stock, ui_tabs, ui_time, ui_trail, views_3d)
    stack = ui_graphs.GraphStack(data, _path_view)
    _stack = stack
    from cammi import limits
    limits.on_saved[:] = [f for f in limits.on_saved if not getattr(f, "_cammi_stack", False)]
    def saved_changed(s=stack):
        if _stack is s:
            s.saved_changed()
    saved_changed._cammi_stack = True
    limits.on_saved.append(saved_changed)                # a limit deleted in Settings shows at once
    _marker_view = views_3d.MarkerView(data.records)
    _marker_view.attach()
    _playback = ui_playback.PlaybackControls(data, _marker_view, stack.current)
    _playback.graphs = stack                # the data column shows a limit bar for every metric with a graph
    _playback.tool_card.set_material(data)  # the material drop-down under the tool card
    stack.on_graphs.append(_playback.refresh_data)      # ... so it follows when graphs or limits change
    _playback.on_op_zoom = stack.show_span   # picking an operation in the data column zooms the graphs
    gcode = ui_gcode.GcodePage(data, _playback)
    issues = ui_issues.IssuesPage(data, stack, _playback, gcode, _path_view)
    hider = ui_hider.Hider()            # shared: hides FreeCAD's own objects for the stock and trail views
    _stock = ui_stock.StockControl(data, stack, _playback, hider)
    _trail = ui_trail.TrailControl(data, stack, _playback, hider)
    time_page = ui_time.TimePage(data, _playback)      # the cycle time, per operation
    from cammi import ui_feeds
    feeds_page = ui_feeds.FeedsPage(stack, data, _playback)     # the feed suggestion, per operation
    _tabs = ui_tabs.SideTabs(_path_view, issues, _rapid_view, _marker_view, _stock, gcode, _trail, time_page,
                             feeds_page=feeds_page)
    _stock.on_change.append(_tabs.update_path_visibility)
    _trail.on_change.append(_tabs.update_path_visibility)
    _tabs.on_palette.append(stack.recolor_all)       # another palette: graphs, 3D path, legend, stock, trail

    def follow_op(_t=None):
        """'Current operation only': the 3D path shows the operation the playback is in. After every move;
        returns at once while the box is off, and the path only does work when the operation changes."""
        if _path_view is not None and _tabs.only_op.isChecked():
            _path_view.set_only_op(_playback.op_index())

    def on_only_op(on):
        if _path_view is not None:
            _path_view.set_only_op(_playback.op_index() if on else None)

    _tabs.on_only_op.append(on_only_op)
    _playback.on_move.append(follow_op)
    _playback.on_move.append(_stock.on_move)
    _playback.on_move.append(gcode.on_move)
    _playback.on_move.append(_trail.on_move)
    _playback.on_pause.append(_stock.on_pause)
    _playback.on_leave.append(issues.clear_mark)     # ... and Play / start / end clear it
    _playback.on_over.append(issues.mark_piece)      # the "next over the limit" button marks its stretch
    _playback.next_issue = issues.next_issue         # ... it goes to the next issue of any kind (Issues filter)
    stack.set_marks([t for r, t in issues.hits],        # orange bars in the graphs
                    [c.t for c in issues.body_hits + issues.gouges],   # red bars: holder collisions, gouges (56)
                    [c.t for c in issues.deep_hits + issues.neck_hits],   # brown bars: too deep, neck rubs (53b)
                    [c.t for c in issues.plunges])      # purple bars: plunges too fast

    ui_overlay.show_card()                  # the legend bar at the top of the 3D view
    ui_overlay.set_limit_callback(stack.legend_limit)       # dragging its handle changes the limit

    legend_now = [None]

    def update_legend():
        legend_now[0] = stack.legend_info()           # per tool, the bar is the tool in use
        label, limit, high, target = legend_now[0]
        ui_overlay.update_info(label, limit, high=high, target=target)

    def legend_follow(t):
        """While playing: only when the playback reaches another tool (one comparison per move)."""
        if stack.legend_info() != legend_now[0]:
            update_legend()

    def material_changed(material):
        stack.set_material(material)
        _playback.tool_card.refresh()

    _playback.on_move.append(legend_follow)
    _playback.tool_card.on_material.append(material_changed)
    _playback.tool_card.extra_lines = stack.tool_lines
    _tabs.on_spindle = stack.set_spindle_power             # Settings tab, spindle power
    _playback.tool_card.refresh()
    for line in stack.limit_report():
        log.detail("Cammi: " + line)

    stack.on_change.append(_playback.refresh)
    stack.on_change.append(update_legend)
    stack.on_change.append(issues.update_list)
    stack.on_change.append(_stock.on_recolor)
    stack.on_change.append(_trail.on_recolor)
    stack.on_seek = _playback.show_at
    _hints = hints = ui_hints.MouseHints()
    stack.on_hint = hints.set_context
    _playback.row.addWidget(hints)          # right end of the playback row, near the navigation style button
    _playback.on_move.append(stack.set_cursor)
    # Refresh button: do it after the current click is finished (its contents are rebuilt)
    _playback.btn_refresh.clicked.connect(lambda _=False: QtCore.QTimer.singleShot(0, refresh_workspace))
    _playback.install_shortcuts(dock.widget())
    from cammi import ui_minibar
    ui_minibar.attach(dock, _playback)      # a small play bar in the 3D view while the panel is hidden
    if state:
        if state.get("stack"):
            stack.set_state(state["stack"])
        if state.get("playback"):
            _playback.set_state(state["playback"])
        if state.get("tabs"):
            _tabs.set_state(state["tabs"])
    update_legend()
    issues.update_list()
    _print_summary(data, stack, issues)       # the one line the Report view always gets
    _print_comparison(data, issues, (state or {}).get("run"))   # after Refresh: what changed

    # left: data column
    left = QtWidgets.QVBoxLayout()
    left.setContentsMargins(8, 6, 8, 6)
    left.setSpacing(12)                     # the same gap as between the groups of the table
    left.addWidget(_playback.tool_card)     # icon and name of the tool of the running operation
    left.addWidget(_playback.data_col)      # table: values (+ % of limit bars), position, time
    left.addStretch(1)
    left_box = QtWidgets.QWidget()
    left_box.setLayout(left)
    left_box.setMinimumWidth(150)
    left_box.setAutoFillBackground(False)
    # it scrolls when the panel is lower than the column: the data column no longer sets the panel's lowest
    # height (the graphs and the playback row do); the scroll bar only shows when needed
    left_scroll = QtWidgets.QScrollArea()
    left_scroll.setWidget(left_box)
    left_scroll.setWidgetResizable(True)
    left_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
    left_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
    left_scroll.viewport().setAutoFillBackground(False)
    ui_tabs.fit_scroll_width(left_scroll, left_box)     # never cut off at the right by its scroll bar
    # right: graphs + playback row
    right = QtWidgets.QVBoxLayout()
    right.setContentsMargins(0, 0, 0, 0)
    right.addWidget(stack, 1)
    right.addWidget(_playback)
    right_box = QtWidgets.QWidget()
    right_box.setLayout(right)
    # three parts with a draggable divider between them: data column | graphs | tabs
    splitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
    splitter.setChildrenCollapsible(False)
    splitter.setHandleWidth(6)
    splitter.addWidget(left_scroll)
    splitter.addWidget(right_box)
    splitter.addWidget(_tabs)
    splitter.setStretchFactor(0, 0)
    splitter.setStretchFactor(1, 1)         # when the panel gets wider, the graphs get the extra room
    splitter.setStretchFactor(2, 0)
    _splitter = splitter
    dock.widget().layout().addWidget(splitter, 1)

    saved = state.get("splitter") if state else None

    def set_widths():
        # done after the panel is shown, so that its real width is known
        try:
            if saved and len(saved) == 3:
                splitter.setSizes([int(v) for v in saved])
            else:
                tabs_w = max(ui_tabs.TABS_WIDTH, _tabs.tabBar().sizeHint().width() + 12)   # all tabs fit
                rest = max(200, splitter.width() - 300 - tabs_w)
                splitter.setSizes([300, rest, tabs_w])
        except RuntimeError:
            pass                            # the panel was closed already

    QtCore.QTimer.singleShot(0, set_widths)


def _cleanup(*args):
    """Stop playback and remove everything Cammi drew in the 3D view."""
    global _path_view, _rapid_view, _marker_view, _playback, _stack, _tabs, _splitter, _stock, _trail, _hints
    global _doc_name, _calculation
    if _calculation is not None:
        try:
            _calculation.stop()
        except Exception:
            pass
        _calculation = None
    _watch_document(False)
    _doc_name = None
    _save_dock_width()
    if _trail is not None:
        try:
            _trail.close()                  # remove the trail and give back what it hid
        except Exception:
            pass
        _trail = None
    if _stock is not None:
        try:
            _stock.close()                  # give back what the stock view hid
        except Exception:
            pass
        _stock = None
    _stack = None
    _tabs = None
    _splitter = None
    _hints = None
    if _playback is not None:
        try:
            _playback.stop()
        except Exception:
            pass
        _playback = None
    for view in (_path_view, _rapid_view, _marker_view):
        if view is not None:
            try:
                view.detach()
            except Exception:
                pass
    _path_view = None
    _rapid_view = None
    _marker_view = None
    try:
        from cammi import ui_minibar, ui_overlay
        ui_minibar.detach()
        ui_overlay.hide_card()
    except Exception:
        pass
    try:
        from cammi import views_3d
        views_3d.clear_overlays()
    except Exception:
        pass


def close_workspace():
    global _token
    _token = None
    dock = _find_dock()
    _cleanup()
    if dock is not None:
        _main_window().removeDockWidget(dock)
        dock.setParent(None)
        dock.deleteLater()


def toggle():
    if is_open():
        close_workspace()
    else:
        open_workspace()
