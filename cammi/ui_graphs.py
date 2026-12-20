# Cammi - ui_graphs.py
# The graph stack: graphs stacked above each other with a shared time axis, zoom and cursor.
#  - Every graph is a "slot": it shows removal rate, engagement, feed rate or chip load. The menu button (three dots, top right)
#    has the other options: set limit, limit = highest.
#  - While the mouse is over a graph, "+" (add a graph under this one) and "X" (close this graph) show at its top right.
#  - The title is a split button: click the name = color the 3D path by this graph (it turns blue),
#    click the small arrow = choose what the graph shows.
#  - The limit is changed by dragging the dashed limit line (or its red tag) inside the graph.
#  - chip thickness, chip load and feed have a limit per tool (limits.py): the line steps at each tool
#    change, dragging it changes the limit of that tool only (yours, this session). Chip thickness also has a
#    minimum line (from the material). With a material, chip thickness is the first graph and colors the path.
#  - The "?" help button sits in the top graph.

from PySide import QtCore, QtGui, QtWidgets

import numpy as np

from cammi import colors, data_builder, forces, limits
from cammi.ui_charts import Chart

DEFAULT_METRICS = ("removal", "chipload")
MATERIAL_METRICS = ("removal", "chipthick")      # with a material: removal rate on top
COLOR_AT_START = "removal"      # removal rate colors the path at start, a quieter first view
NEEDS_MATERIAL = ("power", "torque", "force")     # estimates from the material's kc: nothing without one
NO_MATERIAL_TEXT = "No material: choose one on the tool card (left) to estimate %s."
MAX_GRAPHS = 4
GRAPH_MIN_HEIGHT = 84


def _report_source(source):
    """A limit's source for the Report view, without brackets in brackets: "estimate (Aluminium, 4 mm
    tool)" -> "estimate: Aluminium, 4 mm tool"; "highest" -> what it means."""
    if source == "highest":
        return "no limit set: the highest value of this tool in the job"
    if source.endswith(")") and " (" in source:
        head, rest = source.split(" (", 1)
        return "%s%s %s" % (head, "," if ":" in rest else ":", rest[:-1])
    return source


class _Slot:
    """One graph in the stack."""
    pass


AT_LIMIT = colors.AT_LIMIT
REMEMBERED = "saved for this tool and material"   # the source of a limit you saved


class GraphStack(QtWidgets.QWidget):
    def __init__(self, data, path_view, parent=None):
        super().__init__(parent)
        self.records = data.records
        self.path_view = path_view
        self.starts, self.ends, self.total = data_builder.timeline(self.records)
        self.ops = [r.op for r in self.records]
        self.on_change = []     # called after the 3D coloring changed (other graph, other metric, limit)
        self.on_graphs = []     # called when graphs, their metrics or any limit change (light: the data column)
        self.on_seek = None     # called with a time when the user clicks/drags in a graph
        self.on_hint = None     # called with a key ("plot", "limit", "name", "arrow") for the mouse hints
        self._busy = False
        self._cursor_t = 0.0
        self._marks = []        # times of the rapid moves through material (orange bars at the top)
        self._holder_marks = []  # times of the holder / shank collisions (red bars at the top)
        self._deep_marks = []    # times of the cuts deeper than the cutting edge (brown bars)
        self._plunge_marks = []  # times of the plunges too fast (purple bars)

        # the tools (tool controllers) of the pieces, for the limits per tool
        self.data = data
        self.tool_names = list(dict.fromkeys(limits.tool_of(r) for r in self.records))
        index = {t: k for k, t in enumerate(self.tool_names)}
        self.tool_ix = np.array([index[limits.tool_of(r)] for r in self.records], dtype=int)
        self.tool_info = {limits.tool_of(r): r.info for r in reversed(self.records)}
        self.overrides = {}     # (metric, tool) -> your own limit for that tool (this session)

        # everything we know about every metric: its values, highest value and own limit
        self.metrics = {}
        self.metric_order = []
        for label, key in data_builder.METRICS:
            values = [data_builder.value_of(r, key) for r in self.records]
            high = colors.round_up(max(values)) if values else 1.0
            self.metrics[key] = {"label": label, "values": values,
                                 "high": high or 1.0, "limit": high or 1.0,
                                 "per_tool": key in limits.PER_TOOL}
            self.metric_order.append(key)
        self._spindle_limit()
        self._compute_limits()

        self.layout_ = QtWidgets.QVBoxLayout(self)
        self.layout_.setContentsMargins(0, 0, 0, 0)
        self.layout_.setSpacing(2)
        self.slots = []
        for key in (MATERIAL_METRICS if self._has_material() else DEFAULT_METRICS):
            self._add_slot(key)
        self.color_slot = next((s for s in self.slots if s.key == COLOR_AT_START), self.slots[0])
        self._update_slots()
        self._recolor()

    # ---- slots ----
    def _add_slot(self, key, index=None):
        """Make a graph for metric key, at position index in the stack (None = at the bottom)."""
        slot = _Slot()
        slot.key = key
        m = self.metrics[key]
        slot.chart = Chart(self.starts, self.ends, m["values"], self.ops, m["lim"], self.total, m["label"],
                           minimum=m["mins"])
        slot.chart.target = data_builder.is_target(key)     # its line is a target: no magenta above it
        slot.chart.setMinimumHeight(GRAPH_MIN_HEIGHT)
        slot.chart.on_seek = self._seek
        slot.chart.on_view = self._sync_views
        slot.chart.on_activate = lambda s=slot: self._set_color_slot(s)
        slot.chart.on_limit = lambda value, final, s=slot: self._drag_limit(s, value, final, s.chart.limit_time)
        slot.chart.on_title_click = lambda pos, s=slot: self._metric_menu(s, pos)
        slot.chart.on_hint = self._hint
        slot.chart.on_add = lambda s=slot: self._add_graph(s)
        slot.chart.on_close = lambda s=slot: self._remove_slot(s)
        self._build_menu(slot)
        if index is None:
            index = len(self.slots)
        self.layout_.insertWidget(index, slot.chart, 1)
        if self.slots:                                  # a new graph joins the view and cursor of the others
            slot.chart.sync_view(*self.slots[0].chart.view)
            slot.chart.set_cursor(self._cursor_t)
        slot.chart.set_marks(self._marks, self._holder_marks, self._deep_marks, self._plunge_marks)
        self.slots.insert(index, slot)
        return slot

    def _build_menu(self, slot):
        menu = QtWidgets.QMenu(slot.chart)
        slot.act_source = menu.addAction("")          # where the limit of the tool at the cursor comes from
        slot.act_source.setEnabled(False)
        # (a shorter menu. "Set limit..." is now a double-click on the limit line or its tag,
        # "Show everything" a double-click in the graph; "Back to the highest value" only after a change.)
        slot.act_high = menu.addAction("Back to the highest value")
        slot.act_high.triggered.connect(lambda _=False, s=slot: self._back_to_default(s))
        slot.act_back = menu.addAction("Back to the estimate")
        slot.act_back.triggered.connect(lambda _=False, s=slot: self._forget_limit(s))
        slot.act_table = menu.addAction("Use the tool bit's chip load")   # chip thickness: to compare
        slot.act_table.triggered.connect(lambda _=False, s=slot: self._use_table(s))
        # keep your limit for this tool and material (every document, next time too), or forget it
        slot.act_remember = menu.addAction("Save for this tool and material")
        slot.act_remember.triggered.connect(lambda _=False, s=slot: self._remember_limit(s))
        slot.act_reset = menu.addAction("Reset to estimate")
        slot.act_reset.triggered.connect(lambda _=False, s=slot: self._reset_limit(s))
        menu.setToolTipsVisible(True)
        menu.aboutToShow.connect(lambda s=slot: self._refresh_menu(s))
        slot.menu = menu
        slot.chart.menu_button.setMenu(menu)

    def _refresh_menu(self, slot):
        key = slot.key
        m = self.metrics[key]
        if m["per_tool"]:
            tool = self._tool_at(self._cursor_t)
            row = m["tools"][self.tool_names.index(tool)]
            mine = (key, tool) in self.overrides
            src = "yours, this session" if mine else ("saved" if row["remembered"]
                                                     else row["source"].split(" (")[0])
            name = tool[4:] if tool.startswith("TC: ") else tool
            text = "%s: %s%.4g (%s)" % (name, "target " if data_builder.is_target(key) else "",
                                        self._tool_limit(key, tool), src)
            if row["min"] is not None:
                text += ", min %.2g" % row["min"]
            slot.act_source.setText(text)
            slot.act_source.setVisible(True)
            slot.act_high.setVisible(False)
            base = row["source"].split(" (")[0]
            what = {"estimate": "Cammi's estimate", "tool bit": "the tool bit's chip load",
                    "highest": "the highest value", REMEMBERED: "your saved limit"}.get(base, base)
            slot.act_back.setText("Undo: back to %s (%.4g)" % (what, row["limit"]))
            slot.act_back.setToolTip("No estimate for %s: it does not see how wide the cut is. Chip thickness "
                                     "has Cammi's estimate." % m["label"].split(" (")[0].lower()
                                     if base == "highest" else "")
            slot.act_back.setVisible(mine)
            info = self.tool_info[tool]
            mat = getattr(self.data, "material", None)
            mat_name = mat.preset.get("name", "?") if mat is not None and mat.preset else "no material"
            slot.act_remember.setText("Save %.4g for this tool and material" % self._tool_limit(key, tool))
            slot.act_remember.setToolTip("In every document, next time too: %s in %s. The list: Settings > Saved limits"
                                         % (info.get("tool_label") or name, mat_name))
            slot.act_remember.setVisible(mine)
            est_value, est_source = row["estimate"]
            slot.act_reset.setText("Reset to estimate (%.4g)" % est_value)
            if est_source.startswith("estimate (") and est_source.endswith(")"):
                est_source = est_source[len("estimate ("):-1]
            slot.act_reset.setToolTip("Delete your saved %.4g. Cammi's estimate: %s" % (row["limit"], est_source))
            slot.act_reset.setVisible(row["remembered"])
            alt = row.get("alt")
            if alt is not None:
                slot.act_table.setText("Use %s" % alt[1])
            # not when the limit already is the tool bit's chip load
            slot.act_table.setVisible(alt is not None and abs(self._tool_limit(key, tool) - alt[0]) > 1e-9)
        else:
            slot.act_table.setVisible(False)
            changed = abs(float(m["limit"]) - self._default_limit(key)) > 1e-9
            if changed:
                src = "yours, this session"
            elif key == "power":
                src = m.get("source", "")
            else:
                src = "the highest value in the job"           # a job-wide graph without a material limit
            slot.act_source.setText("Limit %.5g: %s" % (float(m["limit"]), src))
            slot.act_source.setVisible(True)
            default = self._default_limit(key)
            slot.act_high.setText(("Undo: back to the spindle's %.0f W" if key == "power"
                                   else "Undo: back to the highest value (%.5g)") % default)
            slot.act_high.setVisible(abs(float(m["limit"]) - default) > 1e-9)
            slot.act_back.setVisible(False)
            slot.act_remember.setVisible(False)
            slot.act_reset.setVisible(False)

    # ---- power: the spindle ----
    def _spindle_limit(self):
        """The power limit: the spindle's power (Settings tab, else the machine the job names)."""
        m = self.metrics["power"]
        watts, how = forces.spindle_power(getattr(self.data, "machine", None))
        if watts > 0:
            m["limit"], m["source"] = watts, "spindle %.0f W at the cutter: %s" % (watts, how)
        else:
            m["limit"], m["source"] = m["high"], "highest (spindle power unknown: Settings tab)"

    def set_spindle_power(self, watts):
        """The Settings tab's spindle power changed (0 = from the machine)."""
        forces.save_setting_watts(watts)
        self._spindle_limit()
        self._fill_limits("power")
        for slot in self.slots:
            if slot.key == "power":
                self._limit_changed(slot, True)
                return
        self._graphs_changed()

    def _estimates_again(self):
        """The material changed: power, torque and force again (they use its Kienzle numbers)."""
        forces.set_material(self.data.material)
        for key in ("power", "torque", "force"):
            m = self.metrics[key]
            m["values"] = [data_builder.value_of(r, key) for r in self.records]
            m["raw"] = None
            m["high"] = (colors.round_up(max(m["values"])) if m["values"] else 0.0) or 1.0
        if not self.metrics["power"].get("source", "").startswith("spindle"):
            self._spindle_limit()

    # ---- limits per tool ----
    def _has_material(self):
        mat = getattr(self.data, "material", None)
        return mat is not None and mat.preset is not None

    def _compute_limits(self):
        """Per metric: the limit (and minimum) of every piece. Per-tool metrics: each tool's limit from
        limits.tool_limits, or yours; the others: one limit for the job."""
        mat = getattr(self.data, "material", None)
        for key, m in self.metrics.items():
            if not m["per_tool"]:
                m["lim"] = np.full(len(self.records), float(m["limit"]))
                m["mins"] = None
                continue
            rows = []
            vals = np.asarray(m["values"], dtype=float)
            for k, tool in enumerate(self.tool_names):
                sel = np.nonzero(self.tool_ix == k)[0]
                recs = [self.records[i] for i in sel]
                lim, mn, src = limits.tool_limits(key, self.tool_info[tool], recs, list(vals[sel]), mat)
                alt = limits.alternative(key, self.tool_info[tool], recs, mat, src)
                estimate = (float(lim), src)
                saved = limits.saved_limit(key, self.tool_info[tool], mat)     # saved by you
                if saved is not None:
                    lim, src = saved, REMEMBERED
                rows.append({"limit": float(lim), "min": mn, "source": src, "alt": alt, "estimate": estimate,
                             "remembered": saved is not None,
                             "high": colors.round_up(float(vals[sel].max())) if len(sel) else 1.0})
            m["tools"] = rows
            self._fill_limits(key)

    def _fill_limits(self, key):
        m = self.metrics[key]
        if not m["per_tool"]:
            m["lim"] = np.full(len(self.records), float(m["limit"]))
        else:
            per = np.array([self._tool_limit(key, t) for t in self.tool_names], dtype=float)
            m["lim"] = per[self.tool_ix] if len(self.records) else np.zeros(0)
            mins = [r["min"] for r in m["tools"]]
            m["mins"] = (np.array([v if v is not None else np.nan for v in mins], dtype=float)[self.tool_ix]
                         if any(v is not None for v in mins) else None)
        self._snap_to_limit(m)

    def _snap_to_limit(self, m):
        """A value a hair over its limit counts as on it (325 mm/min at 12999.78 rpm is a chip of
        0.0250004 against 0.025, and showed magenta): up to AT_LIMIT over, the value is set to the limit, so
        colors, graphs, Issues and the data column all agree. The measured values are kept in m["raw"]."""
        if m.get("raw") is None:
            m["raw"] = np.asarray(m["values"], dtype=float)
        raw, lim = m["raw"], m["lim"]
        if len(raw) != len(lim):
            return
        near = (raw > lim) & (raw <= lim * (1.0 + AT_LIMIT))
        m["values"] = np.where(near, lim, raw).tolist() if near.any() else raw.tolist()

    def _tool_limit(self, key, tool):
        own = self.overrides.get((key, tool))
        if own is not None:
            return own
        return self.metrics[key]["tools"][self.tool_names.index(tool)]["limit"]

    def _tool_at(self, t):
        i = min(max(int(np.searchsorted(self.ends, t, side="left")), 0), len(self.records) - 1)
        return self.tool_names[self.tool_ix[i]]

    def limit_at(self, key, i):
        """The limit of metric key at piece i."""
        return float(self.metrics[key]["lim"][i])

    def limit_now(self, key=None):
        """The limit at the playback cursor (of the coloring graph when key is None)."""
        key = key or self.color_slot.key
        i = min(max(int(np.searchsorted(self.ends, self._cursor_t, side="left")), 0), len(self.records) - 1)
        return self.limit_at(key, i)

    def legend_info(self):
        """(label, limit, highest, target) for the legend bar in the 3D view (target: the line is a target, not
        a limit). A metric with different limits per tool cannot share one scale: the bar is the tool in use, its name in the title ("Chip thickness · T4
        Ballend [mm]"), its own limit and highest value; it changes when the playback reaches another tool."""
        key = self.color_slot.key
        m = self.metrics[key]
        lim = self.limit_now(key)
        target = data_builder.is_target(key)
        if not m["per_tool"] or len(self.tool_names) < 2 or float(np.ptp(m["lim"])) == 0.0:
            return m["label"], lim, m["high"], target
        tool = self._tool_at(self._cursor_t)
        tag = self._short_tag(tool)
        # several tool controllers for the same tool (same T number, other feeds) would read
        # the same "T1 Endmill" with different limits: then the controller's own name
        if sum(1 for t in self.tool_names if self._short_tag(t) == tag) > 1 or not tag:
            tag = tool[4:] if tool.startswith("TC: ") else tool
        label = m["label"]
        if " (" in label and label.endswith(")"):
            name, unit = label[:-1].split(" (", 1)
            label = "%s \u00b7 %s (%s)" % (name, tag, unit)
        else:
            label = "%s \u00b7 %s" % (label, tag)
        high = m["tools"][self.tool_names.index(tool)]["high"]
        return label, lim, max(high, lim), target

    def _short_tag(self, tool):
        """"T4 Ballend" for a tool controller (tool number and shape), "" when neither is known."""
        info = self.tool_info[tool]
        return " ".join(x for x in ("T%d" % info["tool_number"] if info.get("tool_number", 0) > 0 else "",
                                    info.get("shape_type", "") if info.get("shape_type") != "?" else "") if x)

    def tool_lines(self, info):
        """Lines for the tool card: the chip thickness limit of this tool and where it comes from."""
        tool = info.get("label", "")
        if tool not in self.tool_names:
            return []
        m = self.metrics["chipthick"]
        row = m["tools"][self.tool_names.index(tool)]
        if row["source"] == "highest" and ("chipthick", tool) not in self.overrides:
            return []
        src = "yours" if ("chipthick", tool) in self.overrides else row["source"]
        text = "Chip thickness %.3g mm" % self._tool_limit("chipthick", tool)
        if row["min"] is not None:
            text += " (min %.2g)" % row["min"]
        return [text, src]

    def limit_report(self):
        """Report view lines: each tool's chip thickness and chip load limit and where they come from."""
        out = []
        for key in ("chipthick", "chipload"):
            m = self.metrics[key]
            for tool, row in zip(self.tool_names, m["tools"]):
                text = "%s %s for %s: %.3f (%s)" % (m["label"], "target" if data_builder.is_target(key) else "limit",
                                                   tool, self._tool_limit(key, tool), _report_source(row["source"]))
                if row["min"] is not None:
                    text += ", minimum %.3f" % row["min"]
                if row.get("alt") is not None:
                    text += "; %s" % row["alt"][1]
                out.append(text)
        return out

    def set_material(self, material):
        """Another material was picked on the tool card: the estimates again (your own limits stay). With a
        material and no chip thickness graph yet, the first graph shows chip thickness and colors the path."""
        self.data.material = material
        self._estimates_again()
        self._compute_limits()
        if self._has_material() and not any(s.key == "chipthick" for s in self.slots):
            # chip thickness comes in as the second graph (the first one when there is only one)
            target = self.slots[1] if len(self.slots) > 1 else self.slots[0]
            colored = self.color_slot is target
            self._set_metric(target, "chipthick")
            if colored:      # chip thickness took the place of the coloring graph: removal rate colors
                self.color_slot = next((s for s in self.slots if s.key == COLOR_AT_START), self.slots[0])
        if not self._has_material() and self.color_slot.key in NEEDS_MATERIAL:
            # no material: these graphs are empty, the path would be one color
            other = next((s for s in self.slots if s.key not in NEEDS_MATERIAL), None)
            if other is None:
                self._set_metric(self.color_slot, COLOR_AT_START)
            else:
                self.color_slot = other
        for slot in self.slots:
            self._refresh_chart(slot)
        self._graphs_changed()
        self._recolor()

    def _use_table(self, slot):
        tool = self._tool_at(self._cursor_t)
        alt = self.metrics[slot.key]["tools"][self.tool_names.index(tool)].get("alt")
        if alt is not None:
            self._set_limit(slot, alt[0])

    def _default_limit(self, key):
        """The limit a job-wide graph starts with: power the spindle's (Settings / machine), the others the
        highest value."""
        if key == "power":
            watts, how = forces.spindle_power(getattr(self.data, "machine", None))
            if watts > 0:
                return float(watts)
        return float(self.metrics[key]["high"])

    def _back_to_default(self, slot):
        if slot.key == "power":
            self._spindle_limit()
            self._limit_changed(slot, True)
        else:
            self.metrics[slot.key]["limit"] = float(self.metrics[slot.key]["high"])
            self._limit_changed(slot, True)

    def _remember_limit(self, slot):
        """Your limit for the tool at the cursor is saved for this tool bit and material (FreeCAD's
        settings), so it is the limit in every document from now on."""
        key, tool = slot.key, self._tool_at(self._cursor_t)
        value = self._tool_limit(key, tool)
        limits.save_limit(key, self.tool_info[tool], getattr(self.data, "material", None), value)
        row = self.metrics[key]["tools"][self.tool_names.index(tool)]
        row["limit"], row["source"], row["remembered"] = float(value), REMEMBERED, True
        self.overrides.pop((key, tool), None)
        self._limit_changed(slot, True)

    def _reset_limit(self, slot):
        """Delete the saved limit of the tool at the cursor: back to Cammi's estimate."""
        key, tool = slot.key, self._tool_at(self._cursor_t)
        limits.forget_limit(key, self.tool_info[tool], getattr(self.data, "material", None))
        row = self.metrics[key]["tools"][self.tool_names.index(tool)]
        row["limit"], row["source"] = row["estimate"]
        row["remembered"] = False
        self.overrides.pop((key, tool), None)
        self._limit_changed(slot, True)

    def saved_changed(self):
        """A saved limit was added or deleted (also from the Settings list): the limits again, your
        session changes stay."""
        self._compute_limits()
        for slot in self.slots:
            self._refresh_chart(slot)
        self._graphs_changed()
        self._recolor()

    def _forget_limit(self, slot):
        self.overrides.pop((slot.key, self._tool_at(self._cursor_t)), None)
        self._limit_changed(slot, True)

    def _free_metric(self):
        used = {s.key for s in self.slots}
        for key in self.metric_order:
            if key not in used:
                return key
        return None

    def _add_graph(self, after):
        """The + of graph after: a new graph right under it, showing a metric no other graph shows."""
        key = self._free_metric()
        if key is not None and len(self.slots) < MAX_GRAPHS:
            self._add_slot(key, self.slots.index(after) + 1)
            self._update_slots()

    def _remove_slot(self, slot):
        """The X of a graph. If it colored the 3D path, the graph that takes its place colors it now."""
        if len(self.slots) <= 1 or slot not in self.slots:
            return                                  # the last graph stays
        i = self.slots.index(slot)
        self.slots.remove(slot)
        self.layout_.removeWidget(slot.chart)
        slot.chart.setParent(None)
        slot.chart.deleteLater()
        self._update_slots()
        if slot is self.color_slot:
            self._set_color_slot(self.slots[min(i, len(self.slots) - 1)])

    def _update_slots(self):
        """After adding/removing: time numbers only under the lowest graph, help button on the top one,
        + only while there is room for one more graph, X only while there is more than one graph."""
        can_add = len(self.slots) < MAX_GRAPHS and self._free_metric() is not None
        can_close = len(self.slots) > 1
        for i, slot in enumerate(self.slots):
            slot.chart.set_axis_visible(i == len(self.slots) - 1)
            slot.chart.set_help_visible(i == 0)
            slot.chart.set_edit_buttons(can_add, can_close)
        self._graphs_changed()

    # ---- the metric menu (click on a graph's title) ----
    def _metric_menu(self, slot, pos):
        """The menu under the title: only the metrics. The current one is bold and highlighted when the
        menu opens; a metric shown in another graph can be picked too (the two graphs swap)."""
        menu = QtWidgets.QMenu(self)
        menu.setMinimumWidth(slot.chart._title_rect().width())      # as wide as the title button
        current = None
        for key in self.metric_order:
            action = menu.addAction(self.metrics[key]["label"])
            if key == slot.key:
                f = QtGui.QFont(menu.font())
                f.setBold(True)
                action.setFont(f)
                current = action
            action.triggered.connect(lambda _=False, k=key, s=slot: self._set_metric(s, k))
        if current is not None:
            QtCore.QTimer.singleShot(0, lambda: menu.setActiveAction(current))   # highlight once it is open
        run = getattr(menu, "exec", None) or menu.exec_    # PySide6 / PySide2
        run(pos)

    def _set_metric(self, slot, key):
        """Show metric key in this graph. If another graph shows it, that graph gets this graph's old metric."""
        if key == slot.key:
            return
        other = next((s for s in self.slots if s is not slot and s.key == key), None)
        if other is not None:
            other.key = slot.key
            self._refresh_chart(other)
        slot.key = key
        self._refresh_chart(slot)
        self._graphs_changed()
        if slot is self.color_slot or other is self.color_slot:
            self._recolor()

    def _refresh_chart(self, slot):
        m = self.metrics[slot.key]
        slot.chart.target = data_builder.is_target(slot.key)
        slot.chart.set_data(self.starts, self.ends, m["values"], self.ops, m["lim"], self.total, m["label"],
                            minimum=m["mins"])
        empty = slot.key in NEEDS_MATERIAL and not self._has_material()
        slot.chart.empty_text = NO_MATERIAL_TEXT % m["label"].split(",")[0].lower() if empty else ""
        slot.chart.update()

    # ---- state, for Refresh ----
    def get_state(self):
        return {"slots": [sl.key for sl in self.slots],
                "color": self.slots.index(self.color_slot),
                "limits": {k: m["limit"] for k, m in self.metrics.items()},
                "overrides": [[k, t, v] for (k, t), v in self.overrides.items()],
                "view": self.slots[0].chart.view}

    def set_state(self, state):
        for key, limit in state.get("limits", {}).items():
            if key in self.metrics:
                self.metrics[key]["limit"] = float(limit)
        for key, tool, value in state.get("overrides", []):
            if key in self.metrics and tool in self.tool_names:
                self.overrides[(key, tool)] = float(value)
        for key in self.metrics:
            self._fill_limits(key)
        keys = [k for k in state.get("slots", []) if k in self.metrics][:MAX_GRAPHS]
        if keys:
            self.color_slot = self.slots[0]
            while len(self.slots) > len(keys):
                last = self.slots[-1]
                self.slots.remove(last)
                self.layout_.removeWidget(last.chart)
                last.chart.setParent(None)
                last.chart.deleteLater()
            while len(self.slots) < len(keys):
                self._add_slot(keys[len(self.slots)])
            for slot, key in zip(self.slots, keys):
                slot.key = key
                self._refresh_chart(slot)
            self.color_slot = self.slots[min(int(state.get("color", 0)), len(self.slots) - 1)]
            self._update_slots()
        view = state.get("view")
        if view:
            self.slots[0].chart._set_view(float(view[0]), float(view[1]))
        self._recolor()

    # ---- access for the rest of the panel ----
    def current(self):
        """(label, key, limits) of the graph that colors the 3D path; limits: one per piece (numpy)."""
        m = self.metrics[self.color_slot.key]
        return m["label"], self.color_slot.key, m["lim"]

    def set_marks(self, times, holder_times=(), deep_times=(), plunge_times=()):
        """Bars at the top of every graph: rapid moves that run through material (orange), holder /
        shank collisions (red) and cuts deeper than the cutting edge (brown)."""
        self._marks = list(times)
        self._holder_marks = list(holder_times)
        self._deep_marks = list(deep_times)
        self._plunge_marks = list(plunge_times)
        for slot in self.slots:
            slot.chart.set_marks(self._marks, self._holder_marks, self._deep_marks, self._plunge_marks)

    def set_spans(self, spans):
        """Magenta bars for the violation stretches, on the graph that colors the 3D path only."""
        for slot in self.slots:
            slot.chart.set_spans(spans if slot is self.color_slot else [])

    def zoom_to(self, t0, t1):
        """Zoom all graphs to a stretch of time."""
        self.slots[0].chart.zoom_to(t0, t1)

    def show_span(self, t0, t1):
        """Zoom all graphs to exactly t0..t1 (an operation; zoom_to adds room around it)."""
        self.slots[0].chart._set_view(t0, t1)

    def set_cursor(self, t):
        self._cursor_t = t
        for slot in self.slots:
            slot.chart.set_cursor(t)

    # ---- reactions ----
    def _hint(self, key):
        if self.on_hint:
            self.on_hint(key)

    def _seek(self, t):
        if self.on_seek:
            self.on_seek(t)

    def _sync_views(self, source):
        if self._busy:
            return
        self._busy = True
        try:
            for slot in self.slots:
                if slot.chart is not source:
                    slot.chart.sync_view(*source.view)
        finally:
            self._busy = False

    def _set_limit(self, slot, value, t=None):
        """A new limit; for a per-tool metric only for the tool at time t (default: the playback cursor)."""
        key = slot.key
        if self.metrics[key]["per_tool"]:
            self.overrides[(key, self._tool_at(self._cursor_t if t is None else t))] = float(value)
        else:
            self.metrics[key]["limit"] = float(value)
            if "source" in self.metrics[key]:
                self.metrics[key]["source"] = "yours (this session)"
        self._limit_changed(slot, True)

    def _limit_changed(self, slot, final):
        self._fill_limits(slot.key)
        for s in self.slots:
            if s.key == slot.key:
                self._refresh_chart(s)
        self._graphs_changed()
        if final and slot is self.color_slot:
            self._recolor()

    def _drag_limit(self, slot, value, final, t=None):
        """The limit line was dragged (for a per-tool metric: the step of the tool at time t). Redraw the
        graph while dragging; recolor the 3D path at the end."""
        key = slot.key
        if self.metrics[key]["per_tool"]:
            self.overrides[(key, self._tool_at(self._cursor_t if t is None else t))] = float(value)
        else:
            self.metrics[key]["limit"] = float(value)
            if "source" in self.metrics[key]:
                self.metrics[key]["source"] = "yours (this session)"
        self._limit_changed(slot, final)

    def legend_limit(self, value, final):
        """The handle of the legend bar in the 3D view was dragged: same as dragging the limit line of
        the graph that colors the 3D path (per tool: the tool at the playback cursor)."""
        self._drag_limit(self.color_slot, value, final, self._cursor_t)

    def _graphs_changed(self):
        for callback in self.on_graphs:
            callback()

    def _set_color_slot(self, slot):
        self.color_slot = slot
        self._recolor()

    def recolor_all(self):
        """Another palette was chosen (Settings tab): redraw the graphs and recolor the 3D path, the legend bar,
        the stock and the trail. Runs once per change of palette, nothing in between."""
        for slot in self.slots:
            slot.chart.update()          # its kept picture carries the palette version, so it is rebuilt
        self._recolor()

    def _recolor(self):
        m = self.metrics[self.color_slot.key]
        for slot in self.slots:
            slot.chart.set_colors_3d(slot is self.color_slot)
        self.path_view.set_colors(m["values"], m["lim"], target=data_builder.is_target(self.color_slot.key))
        try:
            import FreeCADGui
            FreeCADGui.updateGui()
        except Exception:
            pass
        for callback in self.on_change:
            callback()
