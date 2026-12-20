# Cammi - ui_feeds.py
# The Feeds tab: what the simulation measured per operation, for this way of working
# (estimate the chip thickness, set the tools' chip loads in FreeCAD from it, then tune each operation).
# Facts first: feeds and speeds advice depends on more than Cammi models (tool bending, chatter, chip
# evacuation, surface finish, acceleration), so the feed suggestion is EXPERIMENTAL and off by default
# (Settings > Feeds; FreeCAD parameter FeedSuggestions). The numbers come from feeds.py; this page draws them in
# the style of the Time tab.
#
# Narrow (the usual width of the tabs side): two lines per operation, like the Issues list
#   1a Stepover 10%                 0.78× target    <- the typical chip against the target
#      chip 0.0194 · peak 0.0323 · 8 W of 120       <- dimmed: typical chip, full-width peak, power / spindle
#      peaks 0.052 (2.1× target) at full width       <- facts that need a look, in color (peaks, under the minimum)
#      feed for the target: 420 → 541               <- experimental, only when switched on, with its checks
# Wide (the tabs side dragged wider): one line per operation, the second line moves into columns.
# Finishing passes (3D Surface, Waterline, Deburr, or a light radial width) say "finish": only the minimum
# counts for them. The running operation is bold; click an operation = go to it.
# Cost: worked out when the tab is shown after a change (material, targets, spindle power: GraphStack.on_graphs;
# the experimental switch); nothing while it is hidden; while playing a repaint only when the playback enters
# another operation.

import bisect

import numpy as np
from PySide import QtCore, QtGui, QtWidgets

from cammi import data_builder, feeds, forces, ui_charts

SETTINGS = "User parameter:BaseApp/Preferences/Mod/Cammi"
SUGGEST_KEY = "FeedSuggestions"     # the experimental feed suggestion, off by default
ROW_GAP = 6              # between operations
LINE_GAP = 1             # between the lines of one operation
GROUP_GAP = 12
COL_GAP = 12
INDENT = 12              # the second line and the notes
NAME_MIN = 150           # wide layout: the operation names get at least this much
LABEL_ALPHA = 165        # the same strengths as the data column and the Time tab
HEADER_ALPHA = 150
HOVER_ALPHA = 28
WARN = "#c07000"         # facts that need a look (peaks far over the target), power over the spindle
THIN = "#3f7fc0"         # under the minimum: the blue of the minimum line and of CHIP TOO THIN
NOTE_COLORS = {"rpm": None, "light": THIN, "power": WARN, "room": None}   # None = dimmed
ARROW = " → "
TIMES = "×"
NO_MATERIAL = ("No chip thickness targets: choose a material on the tool card (left). The targets come from "
               "its table.")
SUGGEST_NOTE = ("Feed suggestions are switched on (experimental): arithmetic, feed × target ÷ typical "
                "chip, with the top feed, rpm and power checked. Not checked: tool bending, chatter, chip "
                "evacuation, surface finish. Settings > Feeds.")


def suggestions_on():
    try:
        import FreeCAD
        return FreeCAD.ParamGet(SETTINGS).GetBool(SUGGEST_KEY, False)
    except Exception:
        return False


def set_suggestions(on):
    try:
        import FreeCAD
        FreeCAD.ParamGet(SETTINGS).SetBool(SUGGEST_KEY, bool(on))
    except Exception:
        pass


def _tw(fm, s):
    try:
        return fm.horizontalAdvance(s)
    except AttributeError:
        return fm.width(s)


def _wrapped(fm, text, width):
    """Height of text wrapped to width."""
    return fm.boundingRect(QtCore.QRect(0, 0, max(1, int(width)), 10000), QtCore.Qt.TextWordWrap, text).height()


def _chip(v):
    """A chip thickness with three digits, trailing zeros kept: 0.0300, 0.00119."""
    return "{:#.3g}".format(v)


def _op_ranges(records):
    """[(first, end)] record indices per operation, in job order (as ui_playback._op_spans)."""
    out, start = [], 0
    for i in range(1, len(records) + 1):
        if i == len(records) or records[i].op != records[start].op:
            out.append((start, i))
            start = i
    return out if records else []


def _op_kinds(data):
    """{operation label: FreeCAD's operation type}: data_builder.op_kinds."""
    return data_builder.op_kinds(data.job)


def build(stack, data, suggest=False):
    """Every operation's facts (feeds.facts) and, when suggest, its experimental suggestion (feeds.suggest):
    items with .f, .s (or None), .op, .tc, .source, .index, .feed, .rpm, .shared."""
    records = data.records
    m = stack.metrics["chipthick"]
    raw = m.get("raw")
    chip_all = np.asarray(m["values"] if raw is None else raw, dtype=float)
    lim = np.asarray(m["lim"], dtype=float)
    mins = m.get("mins")
    pm = stack.metrics["power"]
    power_all = np.asarray(pm["values"], dtype=float)
    spindle = float(pm["limit"]) if str(pm.get("source", "")).startswith("spindle") else 0.0
    cut = forces.numbers()
    mc = float(cut[1]) if cut else 0.0
    machine = getattr(data, "machine", None)
    top = 0.0
    if machine is not None and machine.speeds.get("X", 0) > 0 and machine.speeds.get("Y", 0) > 0:
        top = min(machine.speeds["X"], machine.speeds["Y"])
    mat = getattr(data, "material", None)
    vc = mat.preset.get("vc") if mat is not None and mat.preset else None
    kinds = _op_kinds(data)
    engage = np.array([r.engage for r in records], dtype=float)
    ae_all = np.array([r.ae for r in records], dtype=float)
    ap_all = np.array([r.ap for r in records], dtype=float)
    piece_feed = np.array([r.feed for r in records], dtype=float)
    minutes = np.array([r.time_min for r in records], dtype=float)
    out = []
    for k, (a, b) in enumerate(_op_ranges(records)):
        info = records[a].info
        feed = float(info.get("horiz_feed", 0.0) or 0.0)
        rpm = float(info.get("rpm", 0.0) or 0.0)
        D = float(info.get("diameter", 0.0) or 0.0)
        chip = chip_all[a:b]
        mask = (chip > 0) & (engage[a:b] >= 0)              # cutting pieces with a measured chip
        if not mask.any():
            mask = chip > 0                                 # measuring switched off: the chip load
        if feed > 0:                                        # at the tool controller's feed (no ramps at VertFeed)
            at_feed = mask & (np.abs(piece_feed[a:b] - feed) <= feeds.FEED_MATCH * feed)
            if at_feed.any():
                mask = at_feed
        tool = stack.tool_names[stack.tool_ix[a]]
        row = m["tools"][stack.tool_names.index(tool)]
        own = ("chipthick", tool) in stack.overrides
        target = float(lim[a]) if (own or row["source"] != "highest") else 0.0
        minimum = float(mins[a]) if mins is not None and np.isfinite(mins[a]) else 0.0
        f = feeds.facts(chip[mask], minutes[a:b][mask], power_all[a:b][mask], ae_all[a:b][mask],
                        ap_all[a:b][mask], target, minimum, D, kinds.get(records[a].op, ""), spindle)
        s = None
        if suggest:
            lo, _hi = feeds.rpm_range(D, vc, getattr(machine, "min_rpm", 0.0) or 0.0,
                                      getattr(machine, "max_rpm", 0.0) or 0.0)
            s = feeds.suggest(f, feed, rpm, top_feed=top, rpm_low=lo, mc=mc,
                              cutting_height=float(info.get("cutting_height", 0.0) or 0.0))
        item = type("Item", (), {})()
        item.f, item.s, item.op, item.index = f, s, records[a].op, k
        item.tc = info.get("label", "")
        item.source = "yours (this session)" if own else row["source"]
        item.feed, item.rpm = feed, rpm
        item.shared = []
        out.append(item)
    if suggest:
        # FreeCAD keeps the feed on the tool controller: operations sharing one with other wishes
        by_tc = {}
        for it in out:
            by_tc.setdefault(it.tc, []).append(it)
        for group in by_tc.values():
            wish = [it for it in group if it.s is not None and it.s.aim]
            if len(wish) < 2:
                continue
            lo, hi = min(it.s.feed_new for it in wish), max(it.s.feed_new for it in wish)
            if hi > lo * (1.0 + feeds.OK_BAND):
                for it in wish:
                    it.shared = [o for o in wish if o is not it]
    return out


class FeedsView(QtWidgets.QWidget):

    def __init__(self, stack, data, playback=None, parent=None):
        super().__init__(parent)
        self.stack, self.data, self.pb = stack, data, playback
        self.items = []
        self.suggest = suggestions_on()
        self.current = -1
        self._hover = -1
        self._rows = []           # (top, bottom) per operation, for the mouse
        self._dirty = True
        self._starts = [s[1] for s in playback.op_spans] if playback is not None else []
        self.setMouseTracking(True)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        stack.on_graphs.append(self.changed)
        if playback is not None:
            playback.on_move.append(self._on_move)
            self._on_move(playback.t)
        self._fit()

    # ---- when to work it out: only when seen ----
    def changed(self):
        """Material, a target or the spindle power changed (GraphStack.on_graphs): again when seen."""
        self._dirty = True
        if self.isVisible():
            self._recompute()

    def set_suggest(self, on):
        """The experimental feed suggestion was switched on or off (Settings tab)."""
        self.suggest = bool(on)
        self.changed()

    def showEvent(self, ev):
        if self._dirty:
            self._recompute()
        super().showEvent(ev)

    def _recompute(self):
        self._dirty = False
        try:
            self.items = build(self.stack, self.data, self.suggest)
        except Exception as e:                       # never break the panel over this tab
            import FreeCAD
            FreeCAD.Console.PrintWarning("Cammi: the Feeds tab could not be worked out (%s)\n" % e)
            self.items = []
        self._fit()
        self.update()

    def _on_move(self, t):
        k = max(0, bisect.bisect_right(self._starts, t) - 1) if self._starts else -1
        if k != self.current:
            self.current = k
            if self.isVisible():
                self.update()

    # ---- fonts, texts ----
    def _fonts(self):
        base = QtGui.QFont(self.font())
        small = QtGui.QFont(base)
        small.setPointSizeF(max(6.5, base.pointSizeF() - 1.0))
        bold = QtGui.QFont(base)
        bold.setBold(True)
        return base, small, bold

    def _has_targets(self):
        return any(it.f.status == "cut" for it in self.items)

    @staticmethod
    def _right_text(it):
        """The fact at the right of an operation's first line."""
        f = it.f
        if f.status == "nocut":
            return "no cutting"
        if f.finishing:
            return "finish"
        if f.status == "notarget":
            return "no target"
        return "on target" if f.on_target else "%.2f%s target" % (f.ratio, TIMES)

    @staticmethod
    def _power_text(f):
        if f.spindle > 0 and f.power > 0:
            return "%.0f W of %.0f" % (f.power, f.spindle)
        return "%.0f W" % f.power if f.power > 0 else ""

    def _detail_text(self, it):
        f = it.f
        bits = ["chip %s" % _chip(f.typical)]
        if f.finishing and f.minimum:
            bits.append("min %s" % _chip(f.minimum))
        elif f.status == "cut":
            bits.append("peak %s" % _chip(f.peak))
        elif f.status == "notarget":
            bits.append("no target for this tool")
        pw = self._power_text(f)
        if pw and not f.finishing:
            bits.append(pw)
        return " · ".join(bits)

    def _notes(self, it):
        """(color, text) lines under an operation: facts that need a look, then the experimental suggestion
        with its checks. color: a color name, None (dimmed) or "text" (the suggestion itself, bold)."""
        f, s = it.f, it.s
        out = []
        if f.under_min:
            out.append((THIN, "under the minimum %s: the edge rubs instead of cutting" % _chip(f.minimum)))
        if f.status == "cut" and not f.finishing and f.peak_ratio > feeds.PEAK_WARN:
            out.append((WARN, "peaks %s (%.1f%s target) at full width: first pass, line turns, entries"
                        % (_chip(f.peak), f.peak_ratio, TIMES)))
        if s is not None and s.aim and abs(s.feed_new - s.feed) > 0.5:
            line = "feed for the %s: %.0f%s%.0f" % (s.aim, s.feed, ARROW, s.feed_new)
            if s.aim == "target" and s.peak_new > 0:
                line += " (peaks then %s)" % _chip(s.peak_new)
            out.append(("text", line))
        if s is not None:
            for kind, note in s.notes:
                out.append((NOTE_COLORS.get(kind), note))
        if it.shared:
            all_feeds = sorted([it.s.feed_new] + [o.s.feed_new for o in it.shared])
            out.append((None, "tool controller shared with %d operation%s (feeds %.0f–%.0f)"
                        % (len(it.shared), "" if len(it.shared) == 1 else "s", all_feeds[0], all_feeds[-1])))
        return out

    def _tip(self, it):
        f, s = it.f, it.s
        lines = [it.op, "Tool controller: %s" % it.tc, "Feed %.0f mm/min at %.0f rpm" % (it.feed, it.rpm)]
        if f.status != "nocut":
            lines.append("Chip thickness: typical (median of the cutting time) %.4g mm, peak %.4g mm"
                         % (f.typical, f.peak))
        if f.target:
            lines.append("Target %.4g mm (%s)%s" % (f.target, it.source,
                                                    ", minimum %.4g" % f.minimum if f.minimum else ""))
        if f.ae > 0 or f.ap > 0:
            lines.append("Typical radial width %.2g mm, axial depth %.2g mm" % (f.ae, f.ap))
        if f.finishing:
            lines.append("Finishing pass (%s): only the minimum counts" % f.why)
        if f.power > 0:
            lines.append("Power (%d%% of the time at or under): %.0f W%s"
                         % (round(feeds.POWER_SHARE * 100), f.power,
                            ", the spindle gives %.0f W at the cutter" % f.spindle if f.spindle > 0 else ""))
        if s is not None and s.aim and abs(s.feed_new - s.feed) > 0.5:
            lines.append("Experimental: feed %.0f mm/min%s, power then %.0f W"
                         % (s.feed_new, " at %.0f rpm" % round(s.rpm_new, -2) if abs(s.rpm_new - s.rpm) > 1 else "",
                            s.power_new))
        if it.shared:
            lines.append("Shares its tool controller with: " + ", ".join(
                "%s (%.0f)" % (o.op, o.s.feed_new) for o in it.shared))
        lines.append("Click: go to this operation")
        return "\n".join(lines)

    # ---- layout ----
    def _cols(self, fm, bm):
        """Widths of the wide layout's value columns: chip, peak, × target, power (+ feed when suggesting)."""
        cols = [max(_tw(fm, "0.0000"), _tw(fm, "Chip")), max(_tw(fm, "0.0000"), _tw(fm, "Peak")),
                max(_tw(fm, "on target"), _tw(fm, TIMES + " target")), max(_tw(fm, "000 W"), _tw(fm, "Power"))]
        if self.suggest:
            cols.append(_tw(bm, "0000" + ARROW + "0000"))
        return cols

    def _wide(self, W):
        base, small, bold = self._fonts()
        fm, bm = QtGui.QFontMetrics(base), QtGui.QFontMetrics(bold)
        cols = self._cols(fm, bm)
        return W >= NAME_MIN + sum(cols) + len(cols) * COL_GAP

    def _top_lines(self):
        if not self.items:
            return []
        if not self._has_targets():
            return [NO_MATERIAL]
        lines = ["Typical chip (median of the cutting time) against the target; peak = full width "
                 "(first pass, line turns, entries)"]
        if self.suggest:
            lines.append(SUGGEST_NOTE)
        return lines

    def _row_height(self, it, wide, W, fm, bm):
        line = fm.height() + LINE_GAP
        h = line
        if not wide and it.f.status != "nocut":
            h += line
        for color, note in self._notes(it):
            h += _wrapped(bm if color == "text" else fm, note, W - INDENT) + LINE_GAP
        return h

    def _height_for(self, W):
        base, small, bold = self._fonts()
        fm, sm, bm = QtGui.QFontMetrics(base), QtGui.QFontMetrics(small), QtGui.QFontMetrics(bold)
        wide = self._wide(W)
        h = sum(_wrapped(sm, line, W) + LINE_GAP for line in self._top_lines()) + GROUP_GAP
        if not self._has_targets():
            return h + 2
        if wide:
            h += fm.height() + LINE_GAP + 4                  # column headers
        for it in self.items:
            h += self._row_height(it, wide, W, fm, bm) + ROW_GAP
        return h + 2

    def _fit(self):
        base, small, bold = self._fonts()
        fm = QtGui.QFontMetrics(base)
        self.setMinimumWidth(_tw(fm, "Adaptive00") + COL_GAP + _tw(fm, "0.00" + TIMES + " target"))
        self.setFixedHeight(self._height_for(max(self.width(), self.minimumWidth())))

    def resizeEvent(self, ev):
        h = self._height_for(ev.size().width())
        if h != self.height():
            self.setFixedHeight(h)
        super().resizeEvent(ev)

    # ---- drawing ----
    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        base, small, bold = self._fonts()
        fm, sm, bm = (QtGui.QFontMetrics(f) for f in (base, small, bold))
        text = QtGui.QColor(ui_charts.TEXT)
        dim = QtGui.QColor(ui_charts.SUBTEXT)
        dim.setAlpha(LABEL_ALPHA)
        head = QtGui.QColor(ui_charts.SUBTEXT)
        head.setAlpha(HEADER_ALPHA)
        W = self.width()
        wide = self._wide(W)
        y = 0
        p.setFont(small)
        p.setPen(dim)
        for line in self._top_lines():
            h = _wrapped(sm, line, W)
            p.drawText(QtCore.QRectF(0, y, W, h), QtCore.Qt.TextWordWrap, line)
            y += h + LINE_GAP
        y += GROUP_GAP
        self._rows = []
        if not self._has_targets():
            p.end()
            return

        cols = self._cols(fm, bm)
        rights, x = [], W
        for w in reversed(cols):
            rights.insert(0, x)
            x -= w + COL_GAP
        if wide:
            p.setFont(base)
            p.setPen(head)
            p.drawText(0, y + fm.ascent(), "Operation")
            words = ["Chip", "Peak", TIMES + " target", "Power"] + (["Feed"] if self.suggest else [])
            for word, r in zip(words, rights):
                p.drawText(int(r - _tw(fm, word)), y + fm.ascent(), word)
            y += fm.height() + LINE_GAP + 4
        line = fm.height() + LINE_GAP

        for k, it in enumerate(self.items):
            f, s = it.f, it.s
            top = y
            h = self._row_height(it, wide, W, fm, bm)
            if k == self._hover:
                shade = QtGui.QColor(ui_charts.TEXT)
                shade.setAlpha(HOVER_ALPHA)
                p.fillRect(QtCore.QRectF(-2, top - 2, W + 4, h + 3), shade)
            nf, nm = (bold, bm) if k == self.current else (base, fm)
            if wide:
                name_room = rights[0] - cols[0] - COL_GAP
            else:
                right_s = self._right_text(it)
                name_room = W - _tw(fm, right_s) - COL_GAP
                p.setFont(base)
                p.setPen(text if f.status == "cut" and not f.finishing and not f.on_target else dim)
                p.drawText(int(W - _tw(fm, right_s)), y + fm.ascent(), right_s)
            p.setFont(nf)
            p.setPen(text)
            p.drawText(0, y + nm.ascent(), nm.elidedText(it.op, QtCore.Qt.ElideRight, int(max(20, name_room))))
            if wide and f.status != "nocut":
                p.setFont(base)
                p.setPen(dim)
                ratio = ("finish" if f.finishing else "on target" if f.on_target else
                         "%.2f%s" % (f.ratio, TIMES) if f.status == "cut" else "")
                cells = [_chip(f.typical), _chip(f.peak), ratio, "%.0f W" % f.power if f.power > 0 else ""]
                for cell, r in zip(cells, rights):
                    p.drawText(int(r - _tw(fm, cell)), y + fm.ascent(), cell)
                if self.suggest:
                    if s is not None and s.aim and abs(s.feed_new - s.feed) > 0.5:
                        cell, font, metrics, pen = "%.0f%s%.0f" % (s.feed, ARROW, s.feed_new), bold, bm, text
                    else:
                        cell, font, metrics, pen = "%.0f" % it.feed, base, fm, dim
                    p.setFont(font)
                    p.setPen(pen)
                    p.drawText(int(rights[-1] - _tw(metrics, cell)), y + metrics.ascent(), cell)
            elif wide:
                p.setFont(base)
                p.setPen(dim)
                p.drawText(int(W - _tw(fm, "no cutting")), y + fm.ascent(), "no cutting")
            y += line
            if not wide and f.status != "nocut":
                p.setFont(base)
                p.setPen(dim)
                p.drawText(INDENT, y + fm.ascent(),
                           fm.elidedText(self._detail_text(it), QtCore.Qt.ElideRight, int(W - INDENT)))
                y += line
            for color, note in self._notes(it):
                is_text = color == "text"
                p.setFont(bold if is_text else base)
                p.setPen(text if is_text else QtGui.QColor(color) if color else dim)
                nh = _wrapped(bm if is_text else fm, note, W - INDENT)
                p.drawText(QtCore.QRectF(INDENT, y, W - INDENT, nh), QtCore.Qt.TextWordWrap, note)
                y += nh + LINE_GAP
            self._rows.append((top, y))
            y += ROW_GAP
        p.end()

    # ---- mouse: hover shades an operation, click goes to it ----
    def _row_at(self, y):
        for k, (top, bottom) in enumerate(self._rows):
            if top - ROW_GAP / 2.0 <= y < bottom + ROW_GAP / 2.0:
                return k
        return -1

    def mouseMoveEvent(self, ev):
        k = self._row_at(ev.pos().y())
        if k != self._hover:
            self._hover = k
            self.setCursor(QtCore.Qt.PointingHandCursor if k >= 0 else QtCore.Qt.ArrowCursor)
            self.update()
        self.setToolTip(self._tip(self.items[k]) if 0 <= k < len(self.items) else "")

    def leaveEvent(self, ev):
        if self._hover != -1:
            self._hover = -1
            self.update()

    def mousePressEvent(self, ev):
        if ev.button() != QtCore.Qt.LeftButton or self.pb is None:
            return
        k = self._row_at(ev.pos().y())
        if 0 <= k < len(self.items):
            self.pb.go_to_op(self.items[k].index)

    def changeEvent(self, ev):
        if ev.type() in (QtCore.QEvent.FontChange, QtCore.QEvent.StyleChange):
            self._fit()
        super().changeEvent(ev)


class FeedsPage(QtWidgets.QScrollArea):
    """The Feeds tab: the FeedsView at the top, scrolling when the panel is low."""

    def __init__(self, stack, data, playback=None, parent=None):
        super().__init__(parent)
        self.view = FeedsView(stack, data, playback)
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
        ui_tabs.fit_scroll_width(self, page)

    def set_suggest(self, on):
        self.view.set_suggest(on)
