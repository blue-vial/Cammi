# Cammi - ui_datacol.py
# The values in the data column (under the tool card), drawn as a small table:
#   Adaptive001 v            < >     <- the operation: bold name (click = list), previous / next
#   (Position)                       <- group header: the interface font, dimmed
#   Feed            550  mm/min      <- label dimmed, value right-aligned (decimal points line up), unit small
#   ...             ____________     <- a thin bar under every metric that has a graph: % of its limit
#   Position
#   (No time here: the graphs' time handle and the Time tab show it, with the full cycle time.)
# Colors come from the graphs' theme (ui_charts: light or dark); the only color is magenta over a limit.
# Only the feed and the metrics shown in a graph are listed, to keep the first view short; a "More values"
# line under them shows the rest. Clicking it again hides them.
# Cost: one repaint per playback step (no widgets are created or resized while playing; the height only
# changes when the graphs change or "More values" is clicked).

from PySide import QtCore, QtGui, QtWidgets

from cammi import colors
from cammi.ui_charts import clock

# the metrics in the order they are listed: (key in data_builder.METRICS, label, unit, decimals)
ROWS = [
    ("feed", "Feed", "mm/min", 0),
    ("chipload", "Chip load", "mm/tooth", 4),
    ("chipthick", "Chip thickness", "mm", 4),
    ("ae", "Radial width", "mm", 3),
    ("ap", "Axial depth", "mm", 2),
    ("engagement", "Engagement", "mm²", 3),
    ("removal", "Removal rate", "mm³/min", 0),
    ("power", "Power", "W", 1),
    ("torque", "Torque", "N·m", 3),
    ("force", "Cutting force", "N", 1),
]
ROW_GAP = 4          # space between rows (pixels); the layout is on a 4 px grid
GROUP_GAP = 12       # space between groups
HEADER_GAP = 4       # header to its first row
BAR_H = 4            # the % of limit bar under a metric row
BAR_GAP = 2          # row text to its bar
TICK_H = 3           # the mark at the end of a limit bar (= the limit) sticks up this far
COL_GAP = 12         # label column to value column
UNIT_GAP = 4         # value to its unit
AXIS_GAP = 6         # position: the axis letter to the room for its value
AXES = "XYZA"         # position: axis letters, in the order of the values (A: a 4th axis, if ever)
LABEL_ALPHA = 165    # labels and units: the text color at this strength (0-255)
HEADER_ALPHA = 150   # group headers
TRACK_ALPHA = 55     # the empty part of a bar
FILL_ALPHA = 150     # the filled part of a bar (when not over the limit)
OP_ROW_H = 20        # the operation header: height (it is clickable)
OP_BTN = 18          # the < and > buttons at its right end (width)
HOVER_ALPHA = 28     # the shade under a part of the header while the mouse is over it


def _tw(fm, text):
    try:
        return fm.horizontalAdvance(text)
    except AttributeError:
        return fm.width(text)


class DataColumn(QtWidgets.QWidget):

    def __init__(self, parent=None):
        super().__init__(parent)
        self.op = ""
        self.values = {}          # key -> value at the current moment
        self.limits = {}          # key -> limit, only for metrics shown in a graph (they get a bar)
        self.color_key = None     # the metric that colors the 3D path (its value is bold)
        self.pos = (0.0, 0.0, 0.0)
        self.t = 0.0
        self.total = 0.0
        self.ops = []             # [(name, start, end, tool)] in job order (set_ops)
        self.op_index = 0         # the operation the playback is in
        self.on_pick_op = None    # called with an operation number: go there (zoom + start)
        self._hover = None        # the part under the mouse: "name", "prev", "next" (header) or "more"
        self.show_all = False     # "More values" clicked: every row, not only the feed and those with a graph
        self._shown = None        # the metrics with a graph the height was fitted for
        self._more_rect = QtCore.QRectF()
        self.setMouseTracking(True)
        self.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Fixed)
        self._fit()

    # ---- data ----
    def set_ops(self, ops):
        self.ops = list(ops)
        self.update()

    def _rows(self):
        """The rows to list: all of them after "More values", else the feed and the metrics with a graph."""
        if self.show_all:
            return ROWS
        return [r for r in ROWS if r[0] == "feed" or r[0] in self.limits]

    def _hidden(self):
        return len(ROWS) - len([r for r in ROWS if r[0] == "feed" or r[0] in self.limits])

    def set_moment(self, op, values, limits, color_key, pos, t, total, op_index=0):
        shown = tuple(sorted(limits))
        if shown != self._shown:                 # other graphs: other rows (not on every step)
            self._shown = shown
            self.limits = limits
            self._fit()
        self.op, self.values, self.limits, self.color_key = op, values, limits, color_key
        self.pos, self.t, self.total, self.op_index = pos, t, total, op_index
        self.update()

    # ---- fonts and sizes ----
    def _fonts(self):
        base = QtGui.QFont(self.font())
        small = QtGui.QFont(base)
        small.setPointSizeF(max(6.5, base.pointSizeF() - 1.0))
        header = QtGui.QFont(base)            # headers: the interface font as it is, dimmed (like FreeCAD's own
                                              # column headers; no small spaced capitals)
        bold = QtGui.QFont(base)
        bold.setBold(True)
        return base, small, header, bold

    def _fit(self):
        base, small, header, bold = self._fonts()
        fm, hm = QtGui.QFontMetrics(base), QtGui.QFontMetrics(header)
        row = fm.height()
        h = 0
        h += max(OP_ROW_H, QtGui.QFontMetrics(bold).height()) + HEADER_GAP + len(self._rows()) * (row + BAR_GAP + BAR_H + ROW_GAP)   # cutting group
        if self._hidden():
            h += QtGui.QFontMetrics(small).height() + ROW_GAP                         # "More values" line
        h += GROUP_GAP + hm.height() + HEADER_GAP + row                                 # position
        self.setFixedHeight(h + 2)
        sm, bm = QtGui.QFontMetrics(small), QtGui.QFontMetrics(bold)
        table_w = (max(_tw(fm, label) for _, label, _, _ in ROWS) + COL_GAP + _tw(bm, "00000.0000")
                   + UNIT_GAP + max(_tw(sm, unit) for _, _, unit, _ in ROWS))
        axes = AXES[:len(self.pos)]           # POSITION: every axis column must hold its letter and value
        position_w = len(axes) * (max(_tw(fm, a) for a in axes) + AXIS_GAP + _tw(fm, "−000.000") + COL_GAP)
        self.setMinimumWidth(max(table_w, position_w))

    def changeEvent(self, ev):
        if ev.type() in (QtCore.QEvent.FontChange, QtCore.QEvent.StyleChange):
            self._fit()
        if ev.type() in (QtCore.QEvent.PaletteChange, QtCore.QEvent.StyleChange):
            self.update()
        super().changeEvent(ev)

    # ---- the operation header: "NAME v" (click = list of operations) and < > at the right end ----
    def _header_parts(self):
        """Rectangles of the three clickable parts and the (shortened) name to show."""
        hm = QtGui.QFontMetrics(self._fonts()[3])           # the name: bold, text color, as in the graphs
        W = self.width()
        h = max(OP_ROW_H, hm.height())
        nxt = QtCore.QRectF(W - OP_BTN, 0, OP_BTN, h)
        prv = QtCore.QRectF(W - 2 * OP_BTN - 2, 0, OP_BTN, h)
        room = max(20, int(prv.left()) - 8 - 14)
        name = hm.elidedText(self.op or "Cutting", QtCore.Qt.ElideRight, room)
        name_rect = QtCore.QRectF(0, 0, _tw(hm, name) + 6 + 14, h)
        return name_rect, prv, nxt, name, h

    def _part_at(self, pos):
        if self._hidden() and self._more_rect.contains(QtCore.QPointF(pos)):
            return "more"
        if not self.ops:
            return None
        name_rect, prv, nxt, _, _ = self._header_parts()
        for part, r in (("name", name_rect), ("prev", prv), ("next", nxt)):
            if r.contains(QtCore.QPointF(pos)):
                if part == "prev" and self.op_index <= 0:
                    return None
                if part == "next" and self.op_index >= len(self.ops) - 1:
                    return None
                return part
        return None

    def _draw_op_header(self, p, header, hm, text, head):
        name_rect, prv, nxt, name, h = self._header_parts()
        shade = QtGui.QColor(text)
        shade.setAlpha(HOVER_ALPHA)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        if self._hover in ("name", "prev", "next"):
            r = {"name": name_rect, "prev": prv, "next": nxt}[self._hover]
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(shade)
            p.drawRoundedRect(r.adjusted(-3 if self._hover == "name" else 0, 0, 0, 0), 4, 4)
        bold = self._fonts()[3]
        nm = QtGui.QFontMetrics(bold)
        y_text = (h - nm.height()) / 2.0 + nm.ascent()
        p.setFont(bold)
        p.setPen(text)                       # a name, not a label: full text color (POSITION / TIME stay dim)
        p.drawText(QtCore.QPointF(0, y_text), name)
        if self.ops:
            # small down triangle after the name
            cx, cy = name_rect.right() - 9, h / 2.0
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(text if self._hover == "name" else head)
            p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(cx - 3.5, cy - 1.5), QtCore.QPointF(cx + 3.5, cy - 1.5),
                                           QtCore.QPointF(cx, cy + 2.5)]))
            # < and > as thin chevrons; faint when there is no operation that way
            for r, d, enabled in ((prv, -1, self.op_index > 0),
                                  (nxt, 1, self.op_index < len(self.ops) - 1)):
                c = QtGui.QColor(text if (enabled and self._hover in ("prev", "next") and r ==
                                          {"prev": prv, "next": nxt}[self._hover]) else head)
                if not enabled:
                    c.setAlpha(45)
                pen = QtGui.QPen(c, 1.5)
                pen.setCapStyle(QtCore.Qt.RoundCap)
                pen.setJoinStyle(QtCore.Qt.RoundJoin)
                p.setPen(pen)
                p.setBrush(QtCore.Qt.NoBrush)
                mx, my = r.center().x(), r.center().y()
                p.drawPolyline(QtGui.QPolygonF([QtCore.QPointF(mx - 1.5 * d, my - 4), QtCore.QPointF(mx + 1.5 * d, my),
                                                QtCore.QPointF(mx - 1.5 * d, my + 4)]))
        p.setRenderHint(QtGui.QPainter.Antialiasing, False)
        return h + HEADER_GAP

    def mouseMoveEvent(self, ev):
        part = self._part_at(ev.pos())
        if part != self._hover:
            self._hover = part
            if part:
                self.setCursor(QtCore.Qt.PointingHandCursor)
                self.setToolTip({"name": "Choose an operation: zoom to it and go to its start",
                                 "prev": "Previous operation", "next": "Next operation",
                                 "more": "Show or hide the values that have no graph open"}[part])
            else:
                self.unsetCursor()
                self.setToolTip("")
            self.update()
        super().mouseMoveEvent(ev)

    def leaveEvent(self, ev):
        if self._hover:
            self._hover = None
            self.unsetCursor()
            self.update()
        super().leaveEvent(ev)

    def mousePressEvent(self, ev):
        part = self._part_at(ev.pos()) if ev.button() == QtCore.Qt.LeftButton else None
        if part == "more":
            self.show_all = not self.show_all
            self._fit()
            self.update()
            return
        if part is None or self.on_pick_op is None:
            return super().mousePressEvent(ev)
        if part == "prev":
            self.on_pick_op(self.op_index - 1)
        elif part == "next":
            self.on_pick_op(self.op_index + 1)
        else:
            self._op_menu()

    def _op_menu(self):
        """The list of operations (name, then tool and duration in the right column); the current one ticked."""
        name_rect = self._header_parts()[0]
        menu = QtWidgets.QMenu(self)
        for k, (name, t0, t1, tool) in enumerate(self.ops):
            act = menu.addAction("%s\t%s · %s" % (name, tool, clock(t1 - t0)))
            act.setCheckable(True)
            act.setChecked(k == self.op_index)
            act.triggered.connect(lambda _=False, k=k: self.on_pick_op(k))
        run = getattr(menu, "exec", None) or menu.exec_
        run(self.mapToGlobal(QtCore.QPoint(-3, int(name_rect.bottom()) + 2)))
        self._hover = None
        self.unsetCursor()
        self.update()

    # ---- drawing ----
    def paintEvent(self, ev):
        from cammi import data_builder, ui_charts
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing, False)
        base, small, header, bold = self._fonts()
        fm, sm, hm, bm = (QtGui.QFontMetrics(base), QtGui.QFontMetrics(small),
                          QtGui.QFontMetrics(header), QtGui.QFontMetrics(bold))
        text = QtGui.QColor(ui_charts.TEXT)
        dim = QtGui.QColor(ui_charts.SUBTEXT)
        dim.setAlpha(LABEL_ALPHA)
        head = QtGui.QColor(ui_charts.SUBTEXT)
        head.setAlpha(HEADER_ALPHA)
        track = QtGui.QColor(ui_charts.TEXT)
        track.setAlpha(TRACK_ALPHA)
        fill = QtGui.QColor(ui_charts.TEXT)
        fill.setAlpha(FILL_ALPHA)
        over = QtGui.QColor.fromRgbF(*data_builder.OVER_COLOR)

        W = self.width()
        unit_w = max(_tw(sm, unit) for _, _, unit, _ in ROWS)
        x_unit = W - unit_w                         # units in a column at the right edge
        x_val = x_unit - UNIT_GAP                   # values end here (right-aligned)
        row = fm.height()

        def draw_header(y, word):
            p.setFont(header)
            p.setPen(head)
            p.drawText(0, y + hm.ascent(), word)
            return y + hm.height() + HEADER_GAP

        def draw_bar(y, frac, is_over, x0=0, tick=False):
            """A thin bar from x0 to the right edge. tick: a short mark at the end = 100% (the limit)."""
            span = W - x0
            p.fillRect(QtCore.QRectF(x0, y, span, BAR_H), track)
            if frac > 0:
                p.fillRect(QtCore.QRectF(x0, y, span * min(1.0, frac), BAR_H), over if is_over else fill)
            if tick:
                p.fillRect(QtCore.QRectF(W - 1, y - TICK_H, 1, TICK_H + BAR_H), over if is_over else fill)

        x_bar = x_val - _tw(bm, "00000.0000")       # limit bars: only under the value and unit columns

        y = self._draw_op_header(p, header, hm, text, head)
        for key, label, unit, dec in self._rows():
            v = self.values.get(key, 0.0)
            limit = self.limits.get(key)
            is_over = colors.is_over(v, limit) and not data_builder.is_target(key)   # a target may be passed
            p.setFont(base)
            p.setPen(text if limit is not None else dim)    # a metric with a graph: label in the text color
            p.drawText(0, y + fm.ascent(), label)
            p.setFont(bold if key == self.color_key else base)
            p.setPen(over if is_over else text)
            s = ("%." + str(dec) + "f") % v
            if dec == 0 and 0 < abs(v) < 10:
                s = "%.2f" % v                       # small values would show as 0 or 1
            vm = bm if key == self.color_key else fm
            p.drawText(x_val - _tw(vm, s), y + fm.ascent(), s)
            p.setFont(small)
            p.setPen(dim)
            p.drawText(x_val + UNIT_GAP, y + fm.ascent(), unit)
            y += row + BAR_GAP
            if limit is not None and limit > 0:
                draw_bar(y, v / limit, is_over, x_bar, tick=True)
            y += BAR_H + ROW_GAP

        # "More values (4)" / "Fewer values": shows or hides the rows without a graph
        if self._hidden():
            word = "Fewer values" if self.show_all else "More values (%d)" % self._hidden()
            p.setFont(small)
            w_more = _tw(sm, word) + 14
            self._more_rect = QtCore.QRectF(0, y, w_more, sm.height())
            if self._hover == "more":
                shade = QtGui.QColor(text)
                shade.setAlpha(HOVER_ALPHA)
                p.fillRect(self._more_rect.adjusted(-3, 0, 3, 0), shade)
            p.setPen(text if self._hover == "more" else dim)
            p.drawText(QtCore.QPointF(0, y + sm.ascent()), word)
            p.setRenderHint(QtGui.QPainter.Antialiasing, True)
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(text if self._hover == "more" else dim)
            cx, cy = w_more - 6, y + sm.height() / 2.0
            d = -1 if self.show_all else 1                  # points down: more below; up: fold away
            p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(cx - 3.5, cy - 1.5 * d), QtCore.QPointF(cx + 3.5, cy - 1.5 * d),
                                           QtCore.QPointF(cx, cy + 2.5 * d)]))
            p.setRenderHint(QtGui.QPainter.Antialiasing, False)
            y += sm.height() + ROW_GAP
        else:
            self._more_rect = QtCore.QRectF()

        # position: one equal column per axis (X Y Z now; a 4th axis A would just be one more), the letter
        # (dimmed) at the start of its column, so X lines up with the labels above, and the value right after
        # it, right-aligned in room for the widest value: the letters and the decimal points stay put
        y += GROUP_GAP - ROW_GAP
        y = draw_header(y, "Position")
        axes = AXES[:len(self.pos)]
        col = W / float(max(1, len(axes)))
        letter_w = max(_tw(fm, a) for a in axes)
        widest = _tw(fm, "−000.000")
        p.setFont(base)
        for k, (axis, v) in enumerate(zip(axes, self.pos)):
            x0 = k * col
            p.setPen(dim)
            p.drawText(int(x0), y + fm.ascent(), axis)
            s = ("%.3f" % v).replace("-", "−")
            p.setPen(text)
            p.drawText(int(x0 + letter_w + AXIS_GAP + widest - _tw(fm, s)), y + fm.ascent(), s)
        y += row
        p.end()
