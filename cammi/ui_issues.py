# Cammi - ui_issues.py
# The Issues tab: one list with
#  - the stretches over the limit (of the graph that colors the 3D path), and
#  - the rapid collisions (rapid moves that would cut material), and
#  - the holder / shank collisions (the part of the tool that does not cut runs into the stock), and
#  - the cuts deeper than the cutting edge (the part above the flutes removes material: it rubs), and
#  - the stretches where the chip is thinner than the material's minimum (the edge rubs: heat and
#    wear), at least THIN_MIN_SECONDS long (every cut starts and ends with a thin chip for a moment), and
#  - the moves going down faster than the tool controller's plunge feed (steep ramps included).
# The header also names the operations that were not simulated (their tool type is not supported).
# A filter chooses All / Over limit / Rapid collisions / Holder collisions / Too deep / Chip too thin /
# Plunge too fast, a second box the order.
#   click        = jump to the spot (for a rapid: the tool goes to the worst spot of the move)
#   double-click = also zoom the graphs there
# The stretches are also drawn as magenta bars at the top of the coloring graph, the rapid
# collisions as orange bars, the holder collisions as red bars and the too deep cuts as brown bars at the
# top of the graphs.
# The clicked issue is also marked on the colored path: its stretch with a white outline and a pin at its
# worst spot, in the issue's color (views_3d.PathView.set_issue). It shows and hides with the colored path.
# It stays while you step, scrub or zoom around it, and goes away on Play, go to start / end (moving on)
# and when the list changes. Built once per click, nothing per frame.
# The grouping itself (find_violations) is in cam_sim_core.py.

from PySide import QtCore, QtGui, QtWidgets

import numpy as np

from cammi import data_builder

MAX_LIST = 400          # the list shows at most this many stretches (the worst ones)
RAPID_COLOR = "#d06000"
HOLDER_COLOR = "#c0203c"
DEEP_COLOR = "#8a5a00"
GOUGE_COLOR = "#c8102e"      # cut into the part
GOUGE_BAND_MM = 1.0          # a gouge narrower than this is shown as a band (a wall cut too far)
THIN_COLOR = "#3f7fc0"      # the blue of the minimum line in the graphs
PLUNGE_COLOR = "#7a3fb0"
THIN_MIN_SECONDS = 0.5      # a thin chip shorter than this is the normal start or end of a cut: not listed


class IssuesPage(QtWidgets.QWidget):
    def __init__(self, data, stack, playback, gcode=None, path_view=None, parent=None):
        super().__init__(parent)
        self.core = data.core
        self.records = data.records
        self.commands = data.commands      # per operation: the path commands (G-code of the job)
        self.stack = stack
        self.playback = playback
        self.gcode = gcode                 # the G-code tab: clicking an issue shows its command there
        self.path_view = path_view         # the colored path: the clicked issue is marked on it
        self.starts, self.ends, self.total = data_builder.timeline(self.records)
        self.n_rapids = len(data.sim.rapids)
        self.hits = data_builder.rapid_hits(data)      # [(rapid, time)] in program order
        self.body_hits = data_builder.holder_hits(data)  # holder / shank collisions in program order
        self.deep_hits = data_builder.deep_hits(data)    # cuts deeper than the cutting edge, program order
        self.gouges = data_builder.gouge_hits(data)      # cut into the part (at the end of the job)
        self.compared = getattr(data, "part_compare", None) is not None
        self.neck_hits = data_builder.neck_hits(data)    # a thread mill's neck cuts (listed with "too deep")
        self.plunges = data_builder.plunge_hits(data)    # going down faster than the plunge feed
        self.thin = []                                   # chip thinner than the minimum (update_list)
        self.skipped = list(getattr(data, "skipped", []))  # operations not simulated (their tool type)
        self.shown = []

        self.header = QtWidgets.QLabel("")
        self.header.setWordWrap(True)
        self.filter_box = QtWidgets.QComboBox()
        self.filter_box.addItems(["All", "Over limit", "Rapid collisions", "Holder collisions", "Too deep",
                                  "Chip too thin", "Plunge too fast", "Gouges"])
        self.sort_box = QtWidgets.QComboBox()
        self.sort_box.addItems(["Worst first", "Program order"])
        self.list = QtWidgets.QListWidget()
        # long lines wrap inside the narrow tab instead of running off to the right
        self.list.setWordWrap(True)
        self.list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.list.setResizeMode(QtWidgets.QListView.Adjust)
        self.list.setUniformItemSizes(False)
        self.list.setToolTip("Click: go to the spot.\nDouble-click: also zoom the graphs there.")

        boxes = QtWidgets.QHBoxLayout()
        boxes.addWidget(self.filter_box)
        boxes.addWidget(self.sort_box)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addWidget(self.header)
        layout.addLayout(boxes)
        layout.addWidget(self.list, 1)

        self.filter_box.currentIndexChanged.connect(self.update_list)
        self.sort_box.currentIndexChanged.connect(self.update_list)
        self.list.itemClicked.connect(self._on_click)
        self.list.itemDoubleClicked.connect(self._on_double)

    def peak_time(self, v):
        """Cutting time in the middle of the worst piece of a stretch."""
        return self.starts[v.peak_index] + self.records[v.peak_index].time_min * 0.5

    def _where(self, op, index):
        """'#command number  G1 X.. Y.. Z..' of one path command."""
        cmds = self.commands.get(op, [])
        if 0 <= index < len(cmds):
            return "#%d  %s" % (index + 1, data_builder.command_text(cmds[index], feed=False))
        return "(no G-code command found)"

    def _thin_stretches(self):
        """Stretches where the chip thickness is under its tool's minimum (the blue dotted line), at least
        THIN_MIN_SECONDS long; ratio = how many times too thin the thinnest piece is."""
        m = self.stack.metrics.get("chipthick")
        mins = m.get("mins") if m else None
        if mins is None:
            return []
        raw = m.get("raw")
        raw = np.asarray(m["values"] if raw is None else raw, dtype=float)
        ok = (raw > 0) & np.isfinite(mins) & (raw < mins)
        share = np.where(ok, mins / np.where(raw > 0, raw, 1.0), 0.0)
        out = []
        for v in self.core.find_violations(self.records, share.tolist(), 1.0):
            if v.seconds < THIN_MIN_SECONDS:
                continue
            v.value, v.minimum = float(raw[v.peak_index]), float(mins[v.peak_index])
            out.append(v)
        return out

    def update_list(self, *_):
        """Group the pieces over the limit into stretches, add the rapid collisions, fill the list.
        Called whenever the limit or the graph that colors the 3D path changes."""
        label, key, limit = self.stack.current()
        values = self.stack.metrics[key]["values"]
        target = data_builder.is_target(key)        # above a target is fine: no stretches "over" it
        everything = [] if target else self.core.find_violations(self.records, values, limit)
        self.violations = everything
        worst_first = self.sort_box.currentIndex() == 0
        which = self.filter_box.currentIndex()   # 0 all, 1 over limit, 2 rapid, 3 holder, 4 too deep, 5 thin, 6 plunge, 7 gouge
        self.thin = self._thin_stretches()

        stretches = sorted(everything, key=lambda v: -v.ratio)[:MAX_LIST]
        items = []
        if which in (0, 1):
            items += [("viol", v, v.t0) for v in stretches]
        if which in (0, 2):
            items += [("rapid", r, t) for r, t in self.hits]
        if which in (0, 3):
            items += [("body", c, c.t) for c in self.body_hits]
        if which in (0, 4):
            items += [("deep", c, c.t) for c in self.deep_hits + self.neck_hits]
        if which in (0, 6):
            items += [("plunge", c, c.t) for c in self.plunges]
        if which in (0, 7):
            items += [("gouge", c, c.t) for c in self.gouges]
        if which in (0, 5):
            items += [("thin", v, v.t0) for v in sorted(self.thin, key=lambda v: -v.seconds)[:MAX_LIST]]
        if worst_first:
            # holder collisions first (deepest first), then rapid collisions (biggest first), then too
            # deep cuts (most first), plunges too fast (fastest first), the stretches over the limit (worst
            # first), and last the chips too thin (longest first)
            order = {"body": lambda o: (0, -o.depth), "gouge": lambda o: (0.5, -o.depth),
                     "rapid": lambda o: (1, -o.hit_volume),
                     "deep": lambda o: (2, -o.depth), "plunge": lambda o: (3, -o.ratio),
                     "viol": lambda o: (4, -o.ratio), "thin": lambda o: (5, -o.seconds)}
            items.sort(key=lambda it: order[it[0]](it[1]))
        else:
            items.sort(key=lambda it: it[2])
        self.shown = items
        if self.path_view is not None:
            self.path_view.clear_issue()   # the marked issue may not be in the new list

        orange = QtGui.QBrush(QtGui.QColor(RAPID_COLOR))
        red = QtGui.QBrush(QtGui.QColor(HOLDER_COLOR))
        brown = QtGui.QBrush(QtGui.QColor(DEEP_COLOR))
        blue = QtGui.QBrush(QtGui.QColor(THIN_COLOR))
        purple = QtGui.QBrush(QtGui.QColor(PLUNGE_COLOR))
        self.list.blockSignals(True)
        self.list.clear()
        for k, (kind, obj, t) in enumerate(items):
            if kind == "viol":
                text = ("%.2fx  %s  %.1f s\n   %s%s"
                        % (obj.ratio, obj.op, obj.seconds,
                           self._where(obj.op, self.records[obj.peak_index].cmd_last),
                           "  ramp" if obj.kind != "cut" else ""))
            elif kind == "plunge":
                how = "straight down" if obj.angle > 85 else "ramp %.0f\u00b0" % obj.angle
                text = ("PLUNGE TOO FAST  %s  %.0f mm/min down (plunge feed %.0f), %s\n   %s"
                        % (obj.op, obj.down, obj.vert, how, self._where(obj.op, obj.cmd_index)))
            elif kind == "thin":
                text = ("CHIP TOO THIN  %s  %.4f mm (min %.3g)  %.1f s\n   %s"
                        % (obj.op, obj.value, obj.minimum, obj.seconds,
                           self._where(obj.op, self.records[obj.peak_index].cmd_last)))
            elif kind == "gouge":
                if obj.width < GOUGE_BAND_MM:      # a wall cut too far: how wide, not how deep, matters
                    size = "a band %.2f mm wide, %.2f mm deep" % (obj.width, obj.depth)
                else:
                    size = "%.2f mm deep, %.1f mm\u00b2" % (obj.depth, obj.area)
                text = "GOUGE  %s  %s\n   %s" % (obj.op, size, self._where(obj.op, obj.cmd_index))
            elif kind == "deep" and obj.part == "neck":
                text = ("NECK RUBS  %s  about %.2f mm into the material\n   %s"
                        % (obj.op, obj.depth, self._where(obj.op, obj.cmd_index)))
            elif kind == "deep":
                text = ("TOO DEEP  %s  %.2f mm above the cutting edge\n   %s"
                        % (obj.op, obj.depth, self._where(obj.op, obj.cmd_index)))
            elif kind == "body":
                text = ("%s COLLISION  %s  %.2f mm into the stock\n   %s"
                        % (obj.part.upper(), obj.op, obj.depth, self._where(obj.op, obj.cmd_index)))
            else:
                text = ("RAPID COLLISION  %s  %.2f mm3\n   %s%s"
                        % (obj.op, obj.hit_volume, self._where(obj.op, obj.cmd_index),
                           "  tip in material" if obj.bite_floor else ""))
            item = QtWidgets.QListWidgetItem(text)
            item.setData(QtCore.Qt.UserRole, k)
            if kind == "rapid":
                item.setForeground(orange)
            elif kind == "body":
                item.setForeground(red)
            elif kind == "deep":
                item.setForeground(brown)
            elif kind == "gouge":
                item.setForeground(QtGui.QBrush(QtGui.QColor(GOUGE_COLOR)))
            elif kind == "plunge":
                item.setForeground(purple)
            elif kind == "thin":
                item.setForeground(blue)
            self.list.addItem(item)
        self.list.blockSignals(False)

        if everything:
            over_pieces = sum(v.over_pieces for v in everything)
            secs = sum(r.time_min for x, lim, r in zip(values, limit, self.records) if x > lim) * 60.0
            more = " (worst %d shown)" % MAX_LIST if len(everything) > len(stretches) else ""
            head = ("<b>%s: %d stretches over the limit</b>%s<br>%d pieces, %.1f s"
                    % (label, len(everything), more, over_pieces, secs))
        elif target:
            head = "<b>%s: a target, above it is fine</b>" % label
        else:
            # named: "over the limit" counts the graph that colors the 3D path only
            head = "<b>%s: nothing over the limit</b>" % label
        if self.hits:
            worst = max(r.hit_volume for r, t in self.hits)
            head += ("<br><span style='color:%s'><b>%d rapid collisions</b> (of %d rapid moves, "
                     "worst %.1f mm&sup3;)</span>" % (RAPID_COLOR, len(self.hits),
                                                     self.n_rapids, worst))
        else:
            head += "<br>%d rapid moves, no collisions" % self.n_rapids
        if self.body_hits:
            worst = max(c.depth for c in self.body_hits)
            head += ("<br><span style='color:%s'><b>%d holder / shank collisions</b> (deepest %.2f mm)</span>"
                     % (HOLDER_COLOR, len(self.body_hits), worst))
        else:
            head += "<br>No holder / shank collisions"
        if self.gouges:
            ops = sorted({c.op for c in self.gouges})
            head += ("<br><span style='color:%s'><b>%d gouges</b> (cut into the part at the end of the job) in %s"
                     "</span>" % (GOUGE_COLOR, len(self.gouges), _esc(", ".join(ops))))
        elif self.compared:
            head += "<br>No gouges"
        if self.deep_hits:
            worst = max(c.depth for c in self.deep_hits)
            head += ("<br><span style='color:%s'><b>%d cuts deeper than the cutting edge</b> (worst %.2f mm "
                     "above it)</span>" % (DEEP_COLOR, len(self.deep_hits), worst))
        if self.neck_hits:
            worst = max(c.depth for c in self.neck_hits)
            head += ("<br><span style='color:%s'><b>%d stretches where a thread mill's neck cuts</b> (about "
                     "%.2f mm into the material: the head is not deep enough for the thread)</span>"
                     % (DEEP_COLOR, len(self.neck_hits), worst))
        if self.plunges:
            worst = max(self.plunges, key=lambda c: c.ratio)
            head += ("<br><span style='color:%s'><b>%d plunges too fast</b> (worst %.0f mm/min down, plunge feed "
                     "%.0f)</span>" % (PLUNGE_COLOR, len(self.plunges), worst.down, worst.vert))
        if self.thin:
            head += ("<br><span style='color:%s'><b>%d stretches with a chip too thin</b> (%.1f s; the edge rubs)"
                     "</span>" % (THIN_COLOR, len(self.thin), sum(v.seconds for v in self.thin)))
        if self.skipped:
            # until now only the Report view said so; the graphs and the Time tab simply lacked them
            head += ("<br><b>%d operation%s not simulated:</b> %s" % (
                len(self.skipped), "" if len(self.skipped) == 1 else "s",
                "; ".join(_esc(s) for s in self.skipped)))
        self.header.setText(head)
        self.stack.set_spans([(v.t0, v.t1) for v in everything])

    def next_issue(self, t):
        """The playback's "next issue" button: go to the first issue that starts after time t, in program
        order, of the kinds the filter box shows; select it in the list. False if there is none."""
        which = self.filter_box.currentIndex()
        cands = []
        if which in (0, 1):
            cands += [("viol", v, v.t0) for v in getattr(self, "violations", [])]
        if which in (0, 2):
            cands += [("rapid", r, tt) for r, tt in self.hits]
        if which in (0, 3):
            cands += [("body", c, c.t0) for c in self.body_hits]
        if which in (0, 4):
            cands += [("deep", c, c.t0) for c in self.deep_hits + self.neck_hits]
        if which in (0, 5):
            cands += [("thin", v, v.t0) for v in self.thin]
        if which in (0, 6):
            cands += [("plunge", c, c.t0) for c in self.plunges]
        if which in (0, 7):
            cands += [("gouge", c, c.t0) for c in self.gouges]
        eps = 1e-6
        # an issue we are standing in (the jump puts the playback inside it) counts as passed
        later = [c for c in cands if c[2] > t + eps and not self._inside(c, t)]
        if not later:
            return False
        kind, obj, start = min(later, key=lambda c: c[2])
        self._go(kind, obj, obj.t if kind in ("body", "deep", "plunge", "gouge") else start)
        row = next((k for k, it in enumerate(self.shown) if it[1] is obj), None)
        self.list.blockSignals(True)
        if row is None:
            self.list.clearSelection()
        else:
            self.list.setCurrentRow(row)
            self.list.scrollToItem(self.list.item(row))
        self.list.blockSignals(False)
        return True

    def _inside(self, cand, t):
        kind, obj, start = cand
        end = getattr(obj, "t1", start)
        return start - 1e-6 <= t <= end + 1e-6

    def _entry(self, item):
        return self.shown[item.data(QtCore.Qt.UserRole)]

    def _rgb(self, hex_color):
        c = QtGui.QColor(hex_color)
        return (c.redF(), c.greenF(), c.blueF())

    def _piece_lines(self, i0, i1, colors):
        """The pieces i0..i1 as lines; colors = one (r, g, b) per piece."""
        return [(self.records[i].points, colors[i - i0]) for i in range(i0, i1 + 1)]

    def _mark(self, kind, obj):
        """Mark the issue on the colored path: its stretch outlined, a pin at the worst spot."""
        if self.path_view is None:
            return
        if kind == "viol":
            label, key, limit = self.stack.current()
            values = self.stack.metrics[key]["values"]
            cols = data_builder.colors_array([values[i] for i in range(obj.i0, obj.i1 + 1)],
                                             limit[obj.i0:obj.i1 + 1])
            lines = self._piece_lines(obj.i0, obj.i1, [tuple(c) for c in cols])
            pts = self.records[obj.peak_index].points
            point = pts[len(pts) // 2] if pts else None
            pin = data_builder.OVER_COLOR
        elif kind == "rapid":
            pin = self._rgb(RAPID_COLOR)
            lines = [([obj.p0, obj.p1], pin)]
            point = obj.hit_point
        elif kind == "thin":
            pin = self._rgb(THIN_COLOR)
            lines = self._piece_lines(obj.i0, obj.i1, [pin] * (obj.i1 - obj.i0 + 1))
            pts = self.records[obj.peak_index].points
            point = pts[len(pts) // 2] if pts else None
        else:
            pin = self._rgb({"body": HOLDER_COLOR, "plunge": PLUNGE_COLOR, "gouge": GOUGE_COLOR}.get(kind, DEEP_COLOR))
            lines = self._piece_lines(obj.i0, obj.i1, [pin] * (obj.i1 - obj.i0 + 1))
            point = obj.point
        self.path_view.set_issue(lines, point, pin)

    def clear_mark(self):
        """Moving on (Play, go to start / end): the marked issue goes away, and its row is no longer selected."""
        if self.path_view is not None:
            self.path_view.clear_issue()
        self.list.clearSelection()

    def mark_piece(self, i):
        """The "next over the limit" button went to piece i: mark its stretch on the path and select it
        in the list (without jumping again)."""
        v = next((v for v in getattr(self, "violations", []) if v.i0 <= i <= v.i1), None)
        if v is None:
            return
        self._mark("viol", v)
        row = next((k for k, it in enumerate(self.shown) if it[0] == "viol" and it[1] is v), None)
        self.list.blockSignals(True)
        if row is None:
            self.list.clearSelection()
        else:
            self.list.setCurrentRow(row)
            self.list.scrollToItem(self.list.item(row))
        self.list.blockSignals(False)

    def _go(self, kind, obj, t):
        self._mark(kind, obj)
        if kind in ("viol", "thin"):
            self.playback.show_at(self.peak_time(obj))
        else:
            self.playback.show_at(t)
            p = obj.hit_point if kind == "rapid" else obj.point    # the tool goes to the worst spot
            if p is not None:
                self.playback.marker.set_position(p[0], p[1], p[2])
        if self.gcode is not None:
            if kind == "viol":
                self.gcode.goto(obj.op, self.records[obj.peak_index].cmd_last, "Over the limit: ")
            elif kind == "body":
                self.gcode.goto(obj.op, obj.cmd_index, "%s collision: " % obj.part.capitalize())
            elif kind == "deep":
                self.gcode.goto(obj.op, obj.cmd_index, "Neck rubs: " if obj.part == "neck" else "Too deep: ")
            elif kind == "plunge":
                self.gcode.goto(obj.op, obj.cmd_index, "Plunge too fast: ")
            elif kind == "gouge":
                self.gcode.goto(obj.op, obj.cmd_index, "Gouge: ")
            elif kind == "thin":
                self.gcode.goto(obj.op, self.records[obj.peak_index].cmd_last, "Chip too thin: ")
            else:
                self.gcode.goto(obj.op, obj.cmd_index, "Rapid collision: ")

    def _on_click(self, item):
        self._go(*self._entry(item))

    def _on_double(self, item):
        kind, obj, t = self._entry(item)
        if kind in ("viol", "thin"):
            self.stack.zoom_to(obj.t0, obj.t1)
        elif kind in ("body", "deep", "plunge", "gouge"):
            self.stack.zoom_to(obj.t0, obj.t1)
        else:
            self.stack.zoom_to(t, t)
        self._go(kind, obj, t)

    # ---- state, for Refresh ----
    def get_state(self):
        return {"sort": self.sort_box.currentIndex(), "filter": self.filter_box.currentIndex()}

    def set_state(self, state):
        self.sort_box.setCurrentIndex(int(state.get("sort", 0)))
        self.filter_box.setCurrentIndex(int(state.get("filter", 0)))


def _esc(s):
    """Text for the header's rich text: <, > and & shown as they are."""
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
