# Cammi - ui_playback.py
# The playback block: data column (tool card, values), buttons (to start, previous, play/pause, next, to end), speed slider.
# It moves the marker in the 3D view along the toolpath. One self-contained widget.

import bisect
import math
import time

from PySide import QtCore, QtGui, QtWidgets

from cammi import colors, data_builder
from cammi import log

SPEED_MIN = 1        # playback speed slider range, x real cutting time
SPEED_MAX = 1000
SPEED_STEPS = 300
BUTTON_H = 24        # height of the playback buttons (pixels)
GROUP_BUTTON_W = 30  # width of one button in the start/prev/play/next/end group
CORNER = 4.0         # corner radius of the buttons and the group
FRAME_MS = 30        # playback: time between two frames
SETTINGS = "User parameter:BaseApp/Preferences/Mod/Cammi"
FPS_REPORT_S = 2.0   # the frame rate meter prints this often (seconds)
# The peck motion: while playing, the tool also travels the rapid moves
# between two pieces (a peck's retract and return, a move to the next hole), at the rapid speed times the
# playback speed. The playback clock (cutting time: graphs, stock view, G-code) waits meanwhile. Stepping,
# scrubbing and jumps still go straight to the pieces. Cost: a list of rapids per piece, built once.
RAPID_FALLBACK = 5000.0   # mm/min, when neither the tool controller nor the machine gives a rapid speed
RAPID_MAX_S = 2.0         # seconds on screen at most for the rapids between two pieces


class FpsMeter:
    """Frame rate of the playback, printed to the Report view every FPS_REPORT_S seconds while playing.
    Off by default; switched on with the FreeCAD parameter Mod/Cammi/MeasureFps (read when Play is pressed).
    fps counts whole frames, Cammi's own work plus FreeCAD drawing the 3D view; 'Cammi' is the part spent
    in Cammi's code. Cost when off: one check per frame."""

    def __init__(self):
        self.on = False

    def start(self):
        import FreeCAD
        self.on = FreeCAD.ParamGet(SETTINGS).GetBool("MeasureFps", False)
        self.t0 = time.perf_counter()
        self.frames = 0
        self.work = 0.0
        self.work_max = 0.0
        self.gap_max = 0.0
        self.last = self.t0

    def frame(self, began, ended):
        """began / ended: perf_counter at the start and end of Cammi's work for this frame."""
        self.frames += 1
        w = ended - began
        self.work += w
        self.work_max = max(self.work_max, w)
        self.gap_max = max(self.gap_max, began - self.last)
        self.last = began
        span = ended - self.t0
        if span >= FPS_REPORT_S:
            import FreeCAD
            log.detail(
                "Cammi playback: %.1f fps (most %.0f), slowest frame %.0f ms; Cammi %.1f ms avg, %.1f ms max\n"
                % (self.frames / span, 1000.0 / FRAME_MS, self.gap_max * 1000.0,
                   self.work / self.frames * 1000.0, self.work_max * 1000.0))
            self.t0 = ended
            self.frames = 0
            self.work = 0.0
            self.work_max = 0.0
            self.gap_max = 0.0


def _op_spans(records, starts, ends):
    """The operations in job order: [(name, start time, end time, tool name)], one pass at start-up."""
    spans = []
    for r, t0, t1 in zip(records, starts, ends):
        if spans and spans[-1][0] == r.op:
            spans[-1][2] = t1
        else:
            spans.append([r.op, t0, t1, r.info.get("tool_label") or r.info.get("label", "")])
    return [tuple(s) for s in spans]


class IconButton(QtWidgets.QToolButton):
    """A small transport button with a hand-drawn icon (so it needs no font and follows the theme).
    kinds: start, prev, play, pause, next, end, over"""

    def __init__(self, kind, tooltip, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.place = None        # inside a ButtonGroup: "left", "middle" or "right" (no own border then)
        self.setToolTip(tooltip)
        self.setFixedSize(30, BUTTON_H)
        self.setAttribute(QtCore.Qt.WA_Hover, True)
        self.setCursor(QtCore.Qt.PointingHandCursor)

    def set_kind(self, kind):
        self.kind = kind
        self.update()

    def enterEvent(self, ev):
        self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self.update()
        super().leaveEvent(ev)

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        pal = self.palette()
        glyph = pal.buttonText().color()
        edge = QtGui.QColor(glyph)
        edge.setAlpha(90)
        hover = self.underMouse() or self.isDown()
        fill = QtGui.QColor(glyph)
        fill.setAlpha(self.isDown() and 70 or 35)
        if self.place is None:               # a button on its own: own rounded border
            p.setBrush(fill if hover else QtCore.Qt.NoBrush)
            p.setPen(QtGui.QPen(edge, 1))
            p.drawRoundedRect(QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), CORNER, CORNER)
        elif hover:                          # in a group: the group draws the border; round only the outer end
            r = QtCore.QRectF(self.rect())
            shape = QtGui.QPainterPath()
            if self.place == "left":
                shape.addRoundedRect(r.adjusted(0, 0, CORNER * 2, 0), CORNER - 1, CORNER - 1)
            elif self.place == "right":
                shape.addRoundedRect(r.adjusted(-CORNER * 2, 0, 0, 0), CORNER - 1, CORNER - 1)
            else:
                shape.addRect(r)
            own = QtGui.QPainterPath()
            own.addRect(r)
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(fill)
            p.drawPath(shape.intersected(own))

        cx, cy = self.width() / 2.0, self.height() / 2.0
        warn = QtGui.QColor("#e0702a")
        p.setPen(QtCore.Qt.NoPen)

        def tri(x, direction, size=5.0, color=glyph):
            """A triangle with its tip at x (direction +1: points right, -1: points left)."""
            p.setBrush(color)
            pts = [QtCore.QPointF(x, cy),
                   QtCore.QPointF(x - direction * size * 1.4, cy - size),
                   QtCore.QPointF(x - direction * size * 1.4, cy + size)]
            p.drawPolygon(QtGui.QPolygonF(pts))

        def bar(x, color=glyph):
            p.setBrush(color)
            p.drawRect(QtCore.QRectF(x, cy - 5, 2, 10))

        # every icon is centered on (cx, cy): a triangle is 7 wide, a bar 2 wide
        k = self.kind
        if k == "start":
            bar(cx - 6)
            tri(cx - 1, -1)
        elif k == "end":
            tri(cx + 1, 1)
            bar(cx + 4)
        elif k == "prev":
            tri(cx - 7, -1)
            tri(cx, -1)
        elif k == "next":
            tri(cx, 1)
            tri(cx + 7, 1)
        elif k == "play":
            tri(cx + 4.5, 1, 6.0)
        elif k == "pause":
            bar(cx - 4)
            bar(cx + 2)
        elif k == "over":
            tri(cx + 1, 1, 5.0, warn)
            # a "!" in place of the end bar: a short stem and a dot, together as tall as the bar
            p.setBrush(warn)
            p.drawRect(QtCore.QRectF(cx + 4, cy - 5, 2, 6))
            p.drawRect(QtCore.QRectF(cx + 4, cy + 3, 2, 2))
        elif k == "refresh":
            # an open circle with an arrow head: run the simulation again
            p.setBrush(QtCore.Qt.NoBrush)
            p.setPen(QtGui.QPen(glyph, 1.8))
            p.drawArc(QtCore.QRectF(cx - 6, cy - 6, 12, 12), 100 * 16, 270 * 16)
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(glyph)
            ex, ey = cx + 5.9, cy - 1.0
            p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(ex, ey - 4.5), QtCore.QPointF(ex - 3.8, ey + 0.8),
                                           QtCore.QPointF(ex + 3.8, ey + 0.8)]))
        p.end()


class ButtonGroup(QtWidgets.QWidget):
    """Buttons side by side in one rounded box with thin lines between them (a segmented control).
    Paints only when Qt asks (hover, theme change): costs nothing while playing."""

    def __init__(self, buttons, parent=None):
        super().__init__(parent)
        self.buttons = list(buttons)
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(1, 1, 1, 1)       # the border stays visible around the buttons
        lay.setSpacing(0)
        for k, b in enumerate(self.buttons):
            b.place = "left" if k == 0 else ("right" if k == len(self.buttons) - 1 else "middle")
            b.setFixedSize(GROUP_BUTTON_W, BUTTON_H - 2)
            lay.addWidget(b)

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        edge = QtGui.QColor(self.palette().buttonText().color())
        edge.setAlpha(90)
        p.setPen(QtGui.QPen(edge, 1))
        p.setBrush(QtCore.Qt.NoBrush)
        p.drawRoundedRect(QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), CORNER, CORNER)
        line = QtGui.QColor(edge)
        line.setAlpha(55)                        # the lines between the buttons are fainter than the border
        p.setPen(QtGui.QPen(line, 1))
        for b in self.buttons[1:]:
            x = b.geometry().left() + 0.5
            p.drawLine(QtCore.QPointF(x, 5), QtCore.QPointF(x, self.height() - 5))
        p.end()


def _rapids_after(data, records):
    """Per piece, the rapid moves that follow it before the next piece: {piece: [(p0, p1, minutes)]}.
    A rapid's rec_index is the number of pieces finished before it."""
    out = {}
    sim = getattr(data, "sim", None)
    machine = getattr(data, "machine", None)
    n = len(records)
    for rap in getattr(sim, "rapids", []) or []:
        i = rap.rec_index - 1
        if i < 0 or i >= n - 1 or rap.p0 == rap.p1:
            continue                            # before the first piece or after the last: nothing to show
        m = data_builder.rapid_minutes(rap, records[i].info, machine)
        if m is None:
            m = math.dist(rap.p0, rap.p1) / RAPID_FALLBACK
        out.setdefault(i, []).append((rap.p0, rap.p1, m))
    return out


class PlaybackControls(QtWidgets.QWidget):
    """Transport buttons + the data column (tool card and table of values). metric_info() must return
    (label, key, limits) of the current coloring (limits: one per piece), so the table can mark it and show
    its limit."""

    def __init__(self, data, marker, metric_info, parent=None):
        super().__init__(parent)
        self.records = data.records
        self.marker = marker
        self.metric_info = metric_info
        self.n = len(self.records)
        self.starts, self.ends, self.total = data_builder.timeline(self.records)
        self.t = 0.0
        self.last_tick = 0.0
        self.on_move = []          # functions called with the new time after every move
        self.on_pause = []         # functions called when the play button stops the playback
        self.on_leave = []         # functions called on Play, go to start and go to end (moving on)
        self.on_over = []          # functions called with the piece the "next over the limit" button went to
        self.next_issue = None     # set by the panel: next_issue(t) goes to the next issue, False if none

        # default speed: the whole job in about 90 seconds or less
        default_speed = min(SPEED_MAX, max(SPEED_MIN, math.ceil(self.total * 60.0 / 90.0)))
        speed_pos = int(round(SPEED_STEPS * math.log(default_speed / SPEED_MIN)
                              / math.log(SPEED_MAX / float(SPEED_MIN))))

        from cammi import ui_datacol, ui_toolcard
        # the data column (placed on the left by whoever builds the panel): tool card + table of values
        self.tool_card = ui_toolcard.ToolCard()
        self.data_col = ui_datacol.DataColumn()
        self.graphs = None         # the GraphStack, set by the panel: which metrics have a graph, their limits
        self.op_spans = _op_spans(self.records, self.starts, self.ends)
        self.rapids_after = _rapids_after(data, self.records)   # piece -> [(p0, p1, minutes)]
        self._rapid = None         # the rapids being travelled: [segments, wall seconds done, wall total, i, tt]
        self._rapid_done = -1      # the piece whose rapids were travelled last (not again from its end)
        self._op_starts = [s[1] for s in self.op_spans]
        self.on_op_zoom = None     # zoom the graphs to an operation (t0, t1), set by the panel
        self.data_col.set_ops(self.op_spans)
        self.data_col.on_pick_op = self.go_to_op
        self.btn_start = IconButton("start", "Go to the start")
        self.btn_prev = IconButton("prev", "Previous piece of the path")
        self.btn_play = IconButton("play", "Play / pause")
        self.btn_next = IconButton("next", "Next piece of the path")
        self.btn_end = IconButton("end", "Go to the end")
        self.btn_over = IconButton("over", "Jump to the next issue: over the limit, plunge too fast, chip "
                                           "too thin, collision ... (the kinds the Issues tab shows)")
        self.btn_refresh = IconButton("refresh", "Refresh: read the job and simulate again "
                                                 "(keeps position, graphs, limits and zoom)")
        self.speed_slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.speed_slider.setRange(0, SPEED_STEPS)
        self.speed_slider.setValue(speed_pos)
        self.speed_label = QtWidgets.QLabel("")
        self.speed_label.setMinimumWidth(56)

        row = QtWidgets.QHBoxLayout()
        self.row = row          # the caller may add more widgets (the graph buttons)
        self.transport = ButtonGroup((self.btn_start, self.btn_prev, self.btn_play, self.btn_next, self.btn_end))
        row.addWidget(self.transport)
        row.addSpacing(6)
        row.addWidget(self.btn_over)
        row.addSpacing(6)
        row.addWidget(self.btn_refresh)
        row.addSpacing(10)
        row.addWidget(QtWidgets.QLabel("Speed:"))
        self.speed_slider.setFixedWidth(150)
        row.addWidget(self.speed_slider)
        row.addWidget(self.speed_label)
        row.addStretch(1)                     # free space at the right, for more buttons later
        # Only the button row lives in this widget. self.tool_card and self.data_col are
        # placed by whoever builds the panel (the data column on the left).
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.addLayout(row)

        self.timer = QtCore.QTimer(self)
        self.fps = FpsMeter()
        self.timer.timeout.connect(self._on_tick)
        self.btn_start.clicked.connect(self._go_start)
        self.btn_end.clicked.connect(self._go_end)
        self.btn_prev.clicked.connect(self._on_prev)
        self.btn_next.clicked.connect(self._on_next)
        self.btn_play.clicked.connect(self._on_play)
        self.btn_over.clicked.connect(self._on_next_over)
        self.speed_slider.valueChanged.connect(self._on_speed)
        self._on_speed()
        self.show_at(0.0)

    # ---- helpers ----
    def index_at(self, tt):
        i = bisect.bisect_left(self.ends, tt)
        return min(i, self.n - 1)

    def current_speed(self):
        return SPEED_MIN * (SPEED_MAX / float(SPEED_MIN)) ** (
            self.speed_slider.value() / float(SPEED_STEPS))

    # ---- show a moment of the job ----
    def show_at(self, tt):
        if self.n == 0:
            return
        self._rapid = None
        tt = max(0.0, min(self.total, tt))
        self.t = tt
        i = self.index_at(tt)
        r = self.records[i]
        frac = (tt - self.starts[i]) / r.time_min if r.time_min > 0 else 0.0
        x, y, z = data_builder.point_at(r.points, frac)
        self.marker.set_tool(r.info)
        self.marker.set_position(x, y, z)
        self.tool_card.show_record(r)
        self._update_data(r, x, y, z)
        for callback in self.on_move:
            callback(tt)

    def refresh(self):
        """The coloring (metric or limit) changed: show the data column again."""
        self.show_at(self.t)

    def _update_data(self, r, x, y, z):
        """The table in the data column: every metric's value; a bar (% of limit) for those with a graph."""
        label, color_key, color_limit = self.metric_info()
        i = self.index_at(self.t)
        values = {key: data_builder.value_of(r, key) for _, key in data_builder.METRICS}
        limits = {color_key: float(color_limit[i])}         # one limit per piece (per tool)
        g = self.graphs
        if g is not None:
            for slot in g.slots:
                limits[slot.key] = g.limit_at(slot.key, i)
        k = self.op_index()
        self.data_col.set_moment(r.op, values, limits, color_key, (x, y, z), self.t, self.total, k)

    def refresh_data(self):
        """Only the data column again (a graph was added, closed or switched, or a limit changed): does not
        move the tool or tell the other views, so it is light enough to run while a limit is dragged."""
        if self.n == 0:
            return
        i = self.index_at(self.t)
        r = self.records[i]
        frac = (self.t - self.starts[i]) / r.time_min if r.time_min > 0 else 0.0
        x, y, z = data_builder.point_at(r.points, frac)
        self._update_data(r, x, y, z)

    def op_index(self):
        """The operation the playback is in (job order, as the operation list of the data column)."""
        return max(0, bisect.bisect_right(self._op_starts, self.t) - 1) if self.op_spans else 0

    def go_to_op(self, k):
        """Zoom the graphs to operation k and put the playback at its start (like clicking its name in a
        graph). Used by the operation header of the data column."""
        if not self.op_spans:
            return
        k = max(0, min(len(self.op_spans) - 1, k))
        name, t0, t1, tool = self.op_spans[k]
        if self.on_op_zoom:
            self.on_op_zoom(t0, t1)
        self.show_at(t0 + 1e-6)          # a hair past the boundary: the first piece of THIS operation

    # ---- buttons ----
    def _on_speed(self, _value=0):
        sp = self.current_speed()
        self.speed_label.setText("x%.1f" % sp if sp < 10 else "x%.0f" % sp)

    def _on_tick(self):
        now = time.perf_counter()
        dt = min(0.25, now - self.last_tick)
        self.last_tick = now
        if self._rapid is not None:
            self._travel(dt)
            return
        tt = self.t + dt / 60.0 * self.current_speed()
        # rapids between this piece and the one tt falls in: stop at the end of the piece and travel them
        i0, i1 = self.index_at(self.t), self.index_at(tt)
        for i in range(i0, i1):
            if i in self.rapids_after and not (i == self._rapid_done and self.t >= self.ends[i]):
                segs = self.rapids_after[i]
                total = min(RAPID_MAX_S, sum(m for _, _, m in segs) * 60.0 / self.current_speed())
                if total < FRAME_MS / 1000.0:
                    continue                # shorter than a frame: not seen anyway, do not hold the playback
                self.show_at(self.ends[i])
                self._rapid = [segs, 0.0, total, i]
                self._rapid_done = i
                return
        if tt >= self.total:
            self.timer.stop()
            self.btn_play.set_kind("play")
            self.show_at(self.total)
        else:
            self.show_at(tt)
            if self.fps.on:
                self.fps.frame(now, time.perf_counter())

    def _travel(self, dt):
        """One frame of the rapids between two pieces: the tool moves, the clock waits."""
        segs, done, total, i = self._rapid
        done += dt
        if done >= total:
            self.show_at(self.ends[i] + 1e-9)       # on with the next piece (clears self._rapid)
            return
        self._rapid[1] = done
        whole = sum(m for _, _, m in segs) or 1.0
        left = done / total * whole if total > 0 else whole
        for k, (p0, p1, m) in enumerate(segs):
            if left <= m or k == len(segs) - 1:
                f = max(0.0, min(1.0, left / m)) if m > 0 else 1.0
                self.marker.set_position(*(a + (b - a) * f for a, b in zip(p0, p1)))
                return
            left -= m

    def _on_play(self):
        if self.timer.isActive():
            self.timer.stop()
            self.btn_play.set_kind("play")
            for callback in self.on_pause:
                callback()
        else:
            if self.t >= self.total:
                self.t = 0.0                    # at the end: start again from the beginning
            self._leave()
            self.btn_play.set_kind("pause")
            self.last_tick = time.perf_counter()
            self.fps.start()
            self.timer.start(FRAME_MS)

    def _leave(self):
        for callback in self.on_leave:
            callback()

    def _go_start(self):
        self._leave()
        self.show_at(0.0)

    def _go_end(self):
        self._leave()
        self.show_at(self.total)

    def _jump_to(self, i):
        i = max(0, min(self.n - 1, i))
        self.show_at(self.starts[i] + self.records[i].time_min * 0.5)

    def _on_prev(self):
        self._jump_to(self.index_at(self.t) - 1)

    def _on_next(self):
        self._jump_to(self.index_at(self.t) + 1)

    def _on_next_over(self):
        """Jump to the next issue after the playback time, as the Issues tab lists them (its filter): over the
        limit, plunges too fast, chips too thin, collisions ... (it skipped plunges).
        Without an Issues tab: the next stretch over the limit of the coloring graph."""
        if self.next_issue is not None:
            if not self.next_issue(self.t):
                QtWidgets.QToolTip.showText(self.btn_over.mapToGlobal(QtCore.QPoint(0, -30)),
                                            "No further issue", self.btn_over)
            return
        label, key, limit = self.metric_info()
        i = self.index_at(self.t)
        value = lambda k: data_builder.value_of(self.records[k], key)
        target = data_builder.is_target(key)       # above a target is fine: nothing to stop at
        over = lambda k: not target and colors.is_over(value(k), limit[k])
        while i < self.n and over(i):                  # leave the stretch we may be standing in
            i += 1
        while i < self.n and not over(i):
            i += 1
        if i < self.n:
            self._jump_to(i)
            for f in self.on_over:
                f(i)
        else:
            QtWidgets.QToolTip.showText(self.btn_over.mapToGlobal(QtCore.QPoint(0, -30)),
                                        "No further piece over the limit", self.btn_over)

    # ---- keyboard shortcuts (active while the keyboard focus is inside the panel) ----
    def install_shortcuts(self, parent):
        shortcut_class = getattr(QtWidgets, "QShortcut", None) or QtGui.QShortcut
        self._shortcuts = []
        keys = (("Space", self._on_play), ("Left", self._on_prev), ("Right", self._on_next),
                ("Home", self._go_start), ("End", self._go_end))
        for sequence, action in keys:
            sc = shortcut_class(QtGui.QKeySequence(sequence), parent)
            sc.setContext(QtCore.Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(action)
            self._shortcuts.append(sc)

    # ---- state, for Refresh ----
    def get_state(self):
        return {"t": self.t, "speed": self.speed_slider.value()}

    def set_state(self, state):
        self.speed_slider.setValue(int(state.get("speed", self.speed_slider.value())))
        self.show_at(float(state.get("t", 0.0)))

    def stop(self):
        self.timer.stop()
