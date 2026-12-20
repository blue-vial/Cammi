# Cammi - ui_time.py
# The Time tab, drawn in the style of the data column (ui_datacol). A clock ring at the top:
#        .--.        ■ Cutting 6:32        <- legend at its right
#      /  7:21 \     ■ Air     0:44
#      \ cycle  /    ■ Rapid   0:05
#        '--'
#   outer ring: the operations clockwise from 12 o'clock in job order, each in its own color
#   inner ring: each operation split into cutting / air / rapid, in the legend's colors
#   a blue clock hand = where the playback is; played time strong, the rest pale
#   click or drag on the ring = go to that moment; hover = the operation (its table row is shaded)
#   the table rows get a dot in their operation's color
#
# Under it the table
#   Operation         Cutting  Air  Rapid  Total     <- dimmed headers (+ DWELL when the job has one,
#                                                       then CHANGE when a tool change time is set)
#   ● DressupTag         4:10 0:22      –   4:33     <- the running operation is bold; 0:00 = dimmed dash
#   Total                6:32 0:44   0:05   7:21
#   Rapids: My mill, 4000 mm/min                      <- notes, small and dimmed
# Click an operation = go to its start and zoom the graphs to it (like picking it in the data column).
# The ring shows cycle time (rapids and dwells included); the playback clock is feed time only, so inside an
# operation the playback time is mapped onto its stretch of the ring in proportion.
# (Tried before the ring: share bars under the rows, and bars on one timeline; the ring reads better.)
# The numbers come from data_builder.cycle_times, worked out once when the job is read. Cost while playing:
# one small repaint per step while the Time tab is visible (the clock hand); nothing while it is hidden.

import bisect
import math

from PySide import QtCore, QtGui, QtWidgets

from cammi import data_builder, ui_charts
from cammi.ui_charts import clock

PARTS = (("cut", "Cutting"), ("air", "Air"), ("rapid", "Rapid"), ("dwell", "Dwell"), ("change", "Tool change"))
RING_PARTS = ("change", "cut", "air", "rapid", "dwell")    # the inner ring: the tool change comes first
COLUMNS = (("cut", "Cutting"), ("air", "Air"), ("rapid", "Rapid"), ("total", "Total"))
DWELL_COLUMN = ("dwell", "Dwell")   # put before Total only when the job has a dwell (G4) somewhere
CHANGE_COLUMN = ("change", "Change")   # put before Total (after Dwell, as in the legend) only when a tool
                                       # change time is set (Settings tab)
PART_STRENGTH = {"cut": 0.80, "air": 0.35}                    # parts: the text color mixed into the background
RAPID_COLOR = "#e07800"                                       # rapid: the orange of the rapid moves
DWELL_COLOR = "#5a9fb0"                                       # dwell: a calm teal-blue, not grey (= air) or
                                                              # orange (= rapid)
CHANGE_COLOR = "#c99a10"                                      # tool change: ochre (the operation colors are
                                                              # toned down, so it stands apart)
OP_COLORS = ("#4f7cac", "#4a9a8c", "#7b6fa8", "#8f9b4e", "#b0707a", "#a8915a")   # operations, in turn: calm
                                                              # tones, no orange (that is rapid)
OP_SATURATION = 0.5     # ... and toned down further to this share of their saturation: the panel already
                         # has much color (graphs, path, stock); the ring should not compete
TITLE_SCALE = 1.3        # the cycle time: this much larger than the interface font
PLAYHEAD = "#3b6fd8"     # the blue of the time cursor in the graphs
FUTURE_ALPHA = 90        # time not yet played: the colors at this strength

RING_D = 128             # the outer diameter
RING_W = 14.5            # the operations ring: thickness (grows inward; the outer edge stays)
RING_HOVER_W = 3         # the hovered operation: this much thicker (outwards)
INNER_GAP = 3            # operations ring to the parts ring
INNER_W = 4              # the parts ring: thickness
GAP_DEG = 1.5            # between operations (degrees)
MIN_DEG = 3.0            # the smallest operation still gets this much, so it stays visible
HAND_OVER = 4            # the clock hand sticks out of the ring this far
LEGEND_GAP = 16          # ring to legend

ROW_GAP = 4              # the 4 px grid of the data column
GROUP_GAP = 12
HEADER_GAP = 4
COL_GAP = 12             # between the value columns
HEADER_SPACE = 8         # a header word may reach into the gap before it, but keeps this much free
SWATCH = 8               # the squares of the legend
DOT = 8                  # the operation's dot in its table row
LABEL_ALPHA = 165        # the same strengths as the data column
HEADER_ALPHA = 150
HOVER_ALPHA = 28


def _tw(fm, s):
    try:
        return fm.horizontalAdvance(s)
    except AttributeError:
        return fm.width(s)


def _mix(fg, bg, strength):
    """A solid color: fg laid over bg at this strength (0..1). Solid, so the legend squares (painted on
    their own) are exactly the color of the bar."""
    return QtGui.QColor.fromRgbF(*(bg_c + (fg_c - bg_c) * strength for fg_c, bg_c in
                                   zip(fg.getRgbF()[:3], bg.getRgbF()[:3])))


def _op_color(k, n):
    """Operation k (of n)'s color: OP_COLORS in turn, desaturated by OP_SATURATION. The ring is closed, so
    the last operation touches the first at 12 o'clock: when it would get the first one's color, it takes
    the next one (different from both its neighbours)."""
    i = k % len(OP_COLORS)
    if n > 1 and k == n - 1 and i == 0:
        i = 1
    c = QtGui.QColor(OP_COLORS[i])
    h, sat, l, a = c.getHslF()
    return QtGui.QColor.fromHslF(max(0.0, h), sat * OP_SATURATION, l, a)


def _faded(color):
    c = QtGui.QColor(color)
    c.setAlpha(FUTURE_ALPHA)
    return c


class TimeView(QtWidgets.QWidget):

    def __init__(self, data, playback=None, parent=None):
        super().__init__(parent)
        self.pb = playback
        self.data = data
        self.t = data_builder.cycle_times(data)
        self.current = -1        # the operation the playback is in (index into self.t.ops)
        self._hover = -1         # the operation under the mouse (row or ring)
        self._rows = []          # (top, bottom) of each operation row, for the mouse
        self._starts = [s[1] for s in playback.op_spans] if playback is not None else []
        # each operation's feed time span in the playback (where it starts in cycle time: _layout)
        spans = playback.op_spans if playback is not None else []
        self._fs = [(sp[1], sp[2]) for sp in spans] if len(spans) == len(self.t.ops) else None
        self._layout()
        self._center = None      # the ring's center (set when drawn), for the mouse
        self._drag = False
        self.setMouseTracking(True)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        if playback is not None:
            playback.on_move.append(self._on_move)
            self._on_move(playback.t)
        self._fit()

    def _layout(self):
        """Where each operation starts in cycle time, the ring angles and the columns (after self.t changed)."""
        self._cs, c = [], 0.0
        for o in self.t.ops:
            self._cs.append(c)
            c += o.total
        self._angles = self._ring_angles()
        extra = (DWELL_COLUMN,) * (self.t.dwell > 0) + (CHANGE_COLUMN,) * (self.t.change > 0)
        self.columns = COLUMNS[:-1] + extra + COLUMNS[-1:]

    def set_change_seconds(self, seconds):
        """The tool change time was changed in the Settings tab: work the times out again (a few ms)."""
        self.t = data_builder.cycle_times(self.data, seconds)
        self._layout()
        self._fit()
        self.update()

    # ---- fonts and size ----
    def _fonts(self):
        base = QtGui.QFont(self.font())
        small = QtGui.QFont(base)
        small.setPointSizeF(max(6.5, base.pointSizeF() - 1.0))
        header = QtGui.QFont(base)            # headers: the interface font as it is, dimmed (like FreeCAD's own
                                              # column headers; no small spaced capitals)
        bold = QtGui.QFont(base)              # bold: the running operation, the totals
        bold.setBold(True)
        title = QtGui.QFont(bold)
        title.setPointSizeF(base.pointSizeF() * TITLE_SCALE)
        return base, small, header, bold, title

    def _notes(self):
        t = self.t
        notes = []
        if t.rapid_known:
            notes.append("Rapids: " + t.rapid_short)
        elif t.rapids_unknown:
            notes.append("Rapids: no speed found (on the tool controllers or the machine), time unknown")
        if t.tool_changes:
            kind = " (%s)" % t.tool_change_kind if t.tool_change_kind else ""
            timed = ("%g s each" % t.change_seconds if t.change_seconds > 0
                     else "not timed (set a time in Settings)")
            notes.append("%d tool change%s%s, %s" % (t.tool_changes, "" if t.tool_changes == 1 else "s", kind, timed))
        notes.append("Without acceleration")
        return notes

    def _legend_items(self):
        out = []
        for key, label in PARTS:
            v = getattr(self.t, key)
            if key in ("dwell", "change") and v <= 0:
                continue
            out.append((key, label, clock(v) if (key != "rapid" or self.t.rapid_known) else "?"))
        return out

    def _fit(self):
        base, small, header, bold, title = self._fonts()
        fm, sm, hm, tm = (QtGui.QFontMetrics(f) for f in (base, small, header, title))
        n = len(self.t.ops)
        top = RING_D + 2 * HAND_OVER + GROUP_GAP
        row = fm.height() + ROW_GAP
        h = (top + hm.height() + HEADER_GAP                                     # table header
             + n * row                                                          # operations
             + ROW_GAP + fm.height()                                            # total row
             + GROUP_GAP + len(self._notes()) * sm.height())                    # notes
        self.setFixedHeight(h + 2)
        cols = len(self.columns) * (self._col_width(fm, hm) + COL_GAP)
        self.setMinimumWidth(cols + _tw(fm, "Adaptive00") + DOT + 6)

    def _col_width(self, fm, hm):
        """One width for every time column (equally spaced, a tight grid): the widest time. The header words
        may reach into the gap before their column (keeping HEADER_SPACE free), so the columns stay as close as
        the times allow; the first one (CUTTING) may stick out further, into the space after the names."""
        bm = QtGui.QFontMetrics(self._fonts()[3])          # totals are bold: a little wider
        w = 0
        for key, label in self.columns:
            for v in [getattr(o, key) for o in self.t.ops] + [getattr(self.t, key)]:
                w = max(w, _tw(bm, clock(v)))
        for key, label in self.columns[1:]:
            w = max(w, _tw(hm, label) - COL_GAP + HEADER_SPACE)
        return w

    # ---- following the playback ----
    def _on_move(self, t):
        k = max(0, bisect.bisect_right(self._starts, t) - 1) if self._starts else -1
        changed = k != self.current
        self.current = k
        if changed or self.isVisible():   # the clock hand moves: repaint only when seen
            self.update()

    # ---- the ring: cycle time <-> angle (degrees clockwise from 12 o'clock) ----
    def _ring_angles(self):
        """(start, span) per operation: its share of 360 degrees, at least MIN_DEG, with GAP_DEG between."""
        ops, total = self.t.ops, self.t.total
        n = len(ops)
        if n == 0 or total <= 0:
            return []
        gap = GAP_DEG if n > 1 else 0.0
        room = 360.0 - n * gap
        spans = [max(MIN_DEG, room * o.total / total) for o in ops]
        f = room / sum(spans)
        spans = [s * f for s in spans]
        out, a = [], 0.0
        for s in spans:
            out.append((a, s))
            a += s + gap
        return out

    def _angle_at(self, t):
        """Playback (feed) time -> angle on the ring."""
        if self._fs is None or not self._angles:
            return None
        k = max(0, min(len(self._fs) - 1, bisect.bisect_right([a for a, b in self._fs], t) - 1))
        a, b = self._fs[k]
        frac = (t - a) / (b - a) if b > a else 0.0
        start, span = self._angles[k]
        return start + max(0.0, min(1.0, frac)) * span

    def _op_at_angle(self, deg):
        """Angle -> (operation, fraction into it). In a gap: the operation before it, at its end."""
        k = 0
        for i, (start, span) in enumerate(self._angles):
            if deg >= start:
                k = i
        start, span = self._angles[k]
        return k, max(0.0, min(1.0, (deg - start) / span if span > 0 else 0.0))

    def _ring_hit(self, pos):
        """The angle under pos when it is on the ring (or close to it), else None."""
        if self._center is None or not self._angles:
            return None
        dx, dy = pos.x() - self._center.x(), pos.y() - self._center.y()
        r = math.hypot(dx, dy)
        r_out = RING_D / 2.0
        if not (r_out - RING_W - INNER_GAP - INNER_W - 6 <= r <= r_out + HAND_OVER + 4):
            return None
        return math.degrees(math.atan2(dx, -dy)) % 360.0

    # ---- drawing ----
    def paintEvent(self, ev):
        t = self.t
        p = QtGui.QPainter(self)
        base, small, header, bold, title = self._fonts()
        fm, sm, hm, bm, tm = (QtGui.QFontMetrics(f) for f in (base, small, header, bold, title))
        text = QtGui.QColor(ui_charts.TEXT)
        bg = self.palette().window().color()
        dim = QtGui.QColor(ui_charts.SUBTEXT)
        dim.setAlpha(LABEL_ALPHA)
        head = QtGui.QColor(ui_charts.SUBTEXT)
        head.setAlpha(HEADER_ALPHA)
        colors = {"cut": _mix(text, bg, PART_STRENGTH["cut"]), "air": _mix(text, bg, PART_STRENGTH["air"]),
                  "rapid": QtGui.QColor(RAPID_COLOR), "dwell": QtGui.QColor(DWELL_COLOR),
                  "change": QtGui.QColor(CHANGE_COLOR)}
        W = self.width()
        row = fm.height()

        y = self._paint_ring(p, colors, text, dim, title, small, tm, sm)

        # the table: value columns from the right edge, the operation name in the rest
        widths = [self._col_width(fm, hm)] * len(self.columns)
        rights, x = [], W
        for w in reversed(widths):
            rights.insert(0, x)
            x -= w + COL_GAP
        name_x = DOT + 6
        name_w = x - name_x
        p.setFont(header)
        p.setPen(head)
        p.drawText(0, y + hm.ascent(), "Operation")
        for (key, label), r in zip(self.columns, rights):
            word = label
            p.drawText(int(r - _tw(hm, word)), y + hm.ascent(), word)
        y += hm.height() + HEADER_GAP

        def value_cell(r, v, font, metrics, known=True):
            if not known:
                s, pen = "?", dim
            elif clock(v) == "0:00":                 # nothing, or less than half a second
                s, pen = "–", dim
            else:
                s, pen = clock(v), text
            p.setFont(font)
            p.setPen(pen)
            p.drawText(int(r - _tw(metrics, s)), y + metrics.ascent(), s)

        self._rows = []
        for k, o in enumerate(t.ops):
            top = y
            h = row
            if k == self._hover:
                shade = QtGui.QColor(ui_charts.TEXT)
                shade.setAlpha(HOVER_ALPHA)
                p.fillRect(QtCore.QRectF(-2, top - 1, W + 4, h + 2), shade)
            p.setRenderHint(QtGui.QPainter.Antialiasing, True)
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(_op_color(k, len(t.ops)))
            p.drawEllipse(QtCore.QRectF(0, y + (row - DOT) / 2.0, DOT, DOT))
            p.setBrush(QtCore.Qt.NoBrush)
            p.setRenderHint(QtGui.QPainter.Antialiasing, False)
            is_now = k == self.current
            nf, nm = (bold, bm) if is_now else (base, fm)
            p.setFont(nf)
            p.setPen(text)
            p.drawText(name_x, y + nm.ascent(), nm.elidedText(o.op, QtCore.Qt.ElideRight, int(name_w)))
            for (key, _label), r in zip(self.columns, rights):
                f, m = (bold, bm) if key == "total" else (nf, nm)
                value_cell(r, getattr(o, key), f, m, key != "rapid" or t.rapid_known)
            y += row
            self._rows.append((top, y))
            y += ROW_GAP

        # total row
        y += ROW_GAP
        p.setFont(bold)
        p.setPen(text)
        p.drawText(0, y + bm.ascent(), "Total")
        for (key, _label), r in zip(self.columns, rights):
            value_cell(r, getattr(t, key), bold, bm, key != "rapid" or t.rapid_known)
        y += row + GROUP_GAP

        # notes
        p.setFont(small)
        p.setPen(dim)
        for line in self._notes():
            p.drawText(0, y + sm.ascent(), sm.elidedText(line, QtCore.Qt.ElideRight, W))
            y += sm.height()
        p.end()

    def _paint_legend(self, p, x, y, colors, text, dim, small, sm):
        """The parts: a square in the part's color, the name dimmed, the time in the text color."""
        p.setFont(small)
        items = self._legend_items()
        label_w = max(_tw(sm, label) for _, label, _ in items)
        for key, label, value in items:
            p.fillRect(QtCore.QRectF(x, y + (sm.height() - SWATCH) / 2.0, SWATCH, SWATCH), colors[key])
            p.setPen(dim)
            p.drawText(int(x + SWATCH + 4), y + sm.ascent(), label)
            p.setPen(text)
            p.drawText(int(x + SWATCH + 4 + label_w + 4), y + sm.ascent(), value)
            y += sm.height() + ROW_GAP

    def _paint_ring(self, p, colors, text, dim, title, small, tm, sm):
        """The clock ring with the cycle time inside, the legend at its right. Returns the y under it."""
        t = self.t
        r_out = RING_D / 2.0
        c = QtCore.QPointF(HAND_OVER + r_out, HAND_OVER + r_out)
        self._center = c
        play = self._angle_at(self.pb.t) if self.pb is not None else None
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)

        def arc(a0, span, color, r_mid, width):
            """An arc from a0, span degrees clockwise (from 12 o'clock), centered on radius r_mid."""
            if span <= 0:
                return
            pen = QtGui.QPen(color, width)
            pen.setCapStyle(QtCore.Qt.FlatCap)
            p.setPen(pen)
            rect = QtCore.QRectF(c.x() - r_mid, c.y() - r_mid, 2 * r_mid, 2 * r_mid)
            p.drawArc(rect, int(round((90.0 - a0) * 16)), -int(round(span * 16)))

        def played_arc(a0, span, color, r_mid, width):
            """Played part strong, the rest pale (split at the clock hand)."""
            if play is None or play >= a0 + span:
                arc(a0, span, color, r_mid, width)
            elif play <= a0:
                arc(a0, span, _faded(color), r_mid, width)
            else:
                arc(a0, play - a0, color, r_mid, width)
                arc(play, a0 + span - play, _faded(color), r_mid, width)

        r_ops = r_out - RING_W / 2.0
        r_parts = r_out - RING_W - INNER_GAP - INNER_W / 2.0
        for k, (a0, span) in enumerate(self._angles):
            o = t.ops[k]
            color = _op_color(k, len(t.ops))
            if k == self._hover:                          # the hovered operation: thicker, outwards
                played_arc(a0, span, color, r_ops + RING_HOVER_W / 2.0, RING_W + RING_HOVER_W)
            else:
                played_arc(a0, span, color, r_ops, RING_W)
            a = a0
            for key in RING_PARTS:
                s = span * getattr(o, key) / o.total if o.total > 0 else 0.0
                played_arc(a, s, colors[key], r_parts, INNER_W)
                a += s

        # the clock hand: from inside the parts ring to just outside the operations ring
        if play is not None:
            rad = math.radians(play)
            ux, uy = math.sin(rad), -math.cos(rad)
            r0 = r_parts - INNER_W / 2.0 - 3
            r1 = r_out + HAND_OVER
            pen = QtGui.QPen(QtGui.QColor(PLAYHEAD), 2)
            pen.setCapStyle(QtCore.Qt.RoundCap)
            p.setPen(pen)
            p.drawLine(QtCore.QPointF(c.x() + ux * r0, c.y() + uy * r0),
                       QtCore.QPointF(c.x() + ux * r1, c.y() + uy * r1))

        # the cycle time in the middle
        p.setRenderHint(QtGui.QPainter.Antialiasing, False)
        big = clock(t.total)
        block = tm.height() + sm.height()
        ty = c.y() - block / 2.0
        p.setFont(title)
        p.setPen(text)
        p.drawText(int(c.x() - _tw(tm, big) / 2.0), int(ty + tm.ascent()), big)
        p.setFont(small)
        p.setPen(dim)
        p.drawText(int(c.x() - _tw(sm, "cycle time") / 2.0), int(ty + tm.height() + sm.ascent()), "cycle time")

        # the legend at the right of the ring, centered on it
        n = len(self._legend_items())
        lh = n * sm.height() + (n - 1) * ROW_GAP
        self._paint_legend(p, int(2 * HAND_OVER + RING_D + LEGEND_GAP), int(c.y() - lh / 2.0),
                           colors, text, dim, small, sm)
        return int(RING_D + 2 * HAND_OVER + GROUP_GAP)

    # ---- mouse ----
    def _row_at(self, y):
        for k, (top, bottom) in enumerate(self._rows):
            if top - ROW_GAP / 2.0 <= y < bottom + ROW_GAP / 2.0:
                return k
        return -1

    def _seek(self, deg):
        if self.pb is None or self._fs is None:
            return
        k, frac = self._op_at_angle(deg)
        a, b = self._fs[k]
        self.pb.show_at(a + frac * (b - a))

    def _set_hover(self, k, tip):
        if k != self._hover:
            self._hover = k
            self.setCursor(QtCore.Qt.PointingHandCursor if k >= 0 else QtCore.Qt.ArrowCursor)
            self.update()
        self.setToolTip(tip)

    def _op_tip(self, k):
        o = self.t.ops[k]
        tip = "%s  %s\nT%d  %s" % (o.op, clock(o.total), o.tool_number, o.tool)
        if o.dwell > 0:
            tip += "\nDwell %s" % clock(o.dwell)
        if o.change > 0:
            tip += "\nTool change %s (before it starts)" % clock(o.change)
        return tip

    def mouseMoveEvent(self, ev):
        if self._drag:
            deg = self._ring_hit(ev.pos())
            if deg is None and self._center is not None:     # dragging: follow the angle even off the ring
                deg = math.degrees(math.atan2(ev.pos().x() - self._center.x(),
                                              -(ev.pos().y() - self._center.y()))) % 360.0
            if deg is not None:
                self._seek(deg)
            return
        deg = self._ring_hit(ev.pos())
        if deg is not None:
            k, _ = self._op_at_angle(deg)
            self._set_hover(k, self._op_tip(k) + "\nClick or drag: go to that moment")
            return
        k = self._row_at(ev.pos().y())
        self._set_hover(k, self._op_tip(k) + "\nClick: go to this operation" if k >= 0 else "")

    def leaveEvent(self, ev):
        if self._hover != -1:
            self._hover = -1
            self.update()

    def mousePressEvent(self, ev):
        if ev.button() != QtCore.Qt.LeftButton or self.pb is None:
            return
        if self._fs is not None:
            deg = self._ring_hit(ev.pos())
            if deg is not None:
                self._drag = True
                self._seek(deg)
                return
        k = self._row_at(ev.pos().y())
        if k >= 0:
            self.pb.go_to_op(k)

    def mouseReleaseEvent(self, ev):
        if self._drag:
            self._drag = False
            for callback in self.pb.on_pause:          # standing still: the stock view draws the exact moment
                callback()

    def changeEvent(self, ev):
        if ev.type() in (QtCore.QEvent.FontChange, QtCore.QEvent.StyleChange):
            self._fit()
        super().changeEvent(ev)


class TimePage(QtWidgets.QScrollArea):
    """The Time tab: the TimeView at the top, scrolling when the panel is low."""

    def __init__(self, data, playback=None, parent=None):
        super().__init__(parent)
        self.view = TimeView(data, playback)
        page = QtWidgets.QWidget()
        self.page = page
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addWidget(self.view)
        layout.addStretch(1)
        self.setWidget(page)
        self.setWidgetResizable(True)
        self.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.viewport().setAutoFillBackground(False)
        page.setAutoFillBackground(False)
        from cammi import ui_tabs
        ui_tabs.fit_scroll_width(self, page)          # the ring and table never cut off at the right

    def set_change_seconds(self, seconds):
        self.view.set_change_seconds(seconds)
        from cammi import ui_tabs
        ui_tabs.fit_scroll_width(self, self.page)     # a CHANGE column may have come or gone
