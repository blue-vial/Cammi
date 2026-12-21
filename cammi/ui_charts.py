# Cammi - ui_charts.py
# The chart along the path: a smooth line with a colored area under it (the colors bleed into each other
# and fade out toward the bottom), grid lines, a limit line, operation boundaries, a cursor. Left click or drag = jump to that moment. Mouse wheel = zoom.
# Right-drag = move the view. Double-click = show everything.
# Several of these are stacked (ui_graphs.py): each Chart is one graph.

import math
import time

import numpy as np
from PySide import QtCore, QtGui, QtWidgets

from cammi import colors, data_builder

HOLDER_MARK = "#d0203c"     # holder / shank collisions: red bars at the top of the graphs
DEEP_MARK = "#9a6a00"       # cuts deeper than the cutting edge: brown bars
MENU_TOGGLE_S = 0.25        # a press on the menu button this soon after the menu closed was the closing click
PLUNGE_MARK = "#7a3fb0"     # plunges faster than the plunge feed: purple bars
TIME_STEPS_S = (0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30,
                60, 120, 300, 600, 900, 1800, 3600, 7200, 18000, 36000)   # time ruler steps, seconds


def clock(minutes, decimals=0):
    """Minutes as a clock: 7.26 -> '7:16', 75.5 -> '1:15:30'; decimals = digits after the seconds."""
    scale = 10 ** decimals
    units = int(round(max(0.0, minutes) * 60.0 * scale))
    secs, frac = divmod(units, scale)
    h, rest = divmod(secs, 3600)
    m, s = divmod(rest, 60)
    out = "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)
    return out + (".%0*d" % (decimals, frac) if decimals else "")


def time_step(raw_minutes):
    """A round clock step (1, 2, 5, 10, 15, 30 s, 1, 2, 5, 10, 15, 30 min, ...) of at least raw_minutes,
    in minutes, and how many digits after the seconds its labels need."""
    raw_s = raw_minutes * 60.0
    step_s = next((s for s in TIME_STEPS_S if s >= raw_s), TIME_STEPS_S[-1])
    decimals = 2 if step_s < 0.1 else (1 if step_s < 1 else 0)
    return step_s / 60.0, decimals


# Colors of the chart. The background, text and grid follow FreeCAD's theme: LIGHT_THEME or DARK_THEME,
# chosen from the theme's name, else from the colors of the panel the graphs sit in (CHART_THEME = "Auto"),
# or forced ("Light" / "Dark").
# They are checked again when FreeCAD's theme changes (Chart.changeEvent); nothing runs in between.
CHART_THEME = "Auto"
MIN_TOTAL = 1e-3             # minutes: the time axis is at least this long (never 0: moves without a feed take no time)
LIGHT_THEME = {
    "BG": "#dadde0",      # chart background (also the first operation)
    "BAND": "#dfe2e5",    # every other operation (a bit lighter than the one before)
    "TEXT": "#1b1d21",    # titles, numbers
    "SUBTEXT": "#33363d", # ruler numbers, operation names
    "FRAME": "#e5e5e5",   # frame and operation boundaries
    "GRID": "#ffffff",    # grid lines (drawn with GRID_ALPHA, so they are a lighter shade of whatever is behind)
    "GRID_ALPHA": 60,
    "INK": "#000000",     # borders and hover shade of the small buttons
    "GLYPH": "#33363c",   # the symbols on the small buttons (? + ... X)
    "GLYPH_HOVER": "#000000",
}
DARK_THEME = {
    "BG": "#2b2d31",
    "BAND": "#303237",
    "TEXT": "#e6e8eb",
    "SUBTEXT": "#b4b8bf",
    "FRAME": "#3c3f45",
    "GRID": "#ffffff",
    "GRID_ALPHA": 22,
    "INK": "#ffffff",
    "GLYPH": "#c4c8ce",
    "GLYPH_HOVER": "#ffffff",
    "LOW_START": True,    # a palette that starts very dark starts a bit further in (colors.dark_start)
}
THEME_PARAMS = "User parameter:BaseApp/Preferences/MainWindow"   # FreeCAD: the theme's name ("Theme")
_theme = None             # the theme in use (LIGHT_THEME or DARK_THEME), set by _apply_theme
BG = BAND = TEXT = SUBTEXT = FRAME = GRID = INK = GLYPH = GLYPH_HOVER = None
GRID_ALPHA = 60
LOW_START = False
LIMIT = "#c62828"         # limit line and its text
MINIMUM = "#3f7fc0"       # the minimum line (chip thickness: rubbing below it), dotted
MINIMUM_TIP = ("Minimum chip thickness: %.4g mm (from the material)\n"
               "Under this line the cutting edge rubs instead of cutting:\n"
               "heat, faster wear and a poorer surface.\n"
               "Feed faster, or cut wider, to get above it.")
TAG_LEFT = "#e25e3c"      # the limit tag (the box with the number): gradient from this color at the left ...
TAG_RIGHT = "#df8b5f"     # ... to this color at the right (make both the same for a flat color)
TAG_HOVER_LEFT = "#e87e63"    # the same, lighter, while the mouse is over the tag or it is dragged
TAG_HOVER_RIGHT = "#e5a27f"
LINE_WIDTH = 1.8          # the colored line on top of the area (points)
FILL_ALPHA = 0.85         # how solid the area is right under the line (0..1); it fades to 0 at the bottom
FADE_POWER = 0.4          # 1 = even fade, higher = the color is gone sooner
FADE_MIN = 0.15           # a tall bar keeps its full color down to the height of the typical (median) column
                          # in view, and only fades below that, like its neighbours; this is the lowest that
                          # fade height may be, as a part of the plot height (so a flat graph still fades)
FADE_HOLD = 0.5           # how much of that is used: 0 = every column fades over its own height (old look),
                          # 1 = tall bars keep full color down to the median height; in between = in between
BLEED = 2               # how far neighbouring colors run into each other (points)
SMOOTH = 1.2              # how much the outline of the line is rounded (points)
CURSOR = "#4f6fb3"        # the time cursor line and its handle (blue)
CURSOR_HOVER = "#6f92dd"  # ... when the mouse is over it
TIME_LEFT = "#4a68b6"     # the time handle (the blue box with the time): gradient from this color at the left ...
TIME_RIGHT = "#7a94cc"    # ... to this color at the right (make both the same for a flat color)
TIME_HOVER_LEFT = "#6e86c5"   # the same, lighter, while the mouse is over the cursor or it is dragged
TIME_HOVER_RIGHT = "#95a9d6"
ACTIVE = "#7ab8f5"        # the graph that colors the 3D path (like the active item in the model tree)
ACTIVE_HOVER = "#92c6f8"
ACTIVE_TEXT = "#0b1a2a"

HELP_TEXT = ("Click or drag in a graph: jump to that moment\n"
             "Mouse wheel: zoom\n"
             "Shift + wheel, or middle-drag: move the view\n"
             "Right-click: graph menu\n"
             "Click an operation name: zoom to that operation and go to its start\n"
             "Double-click: show everything\n"
             "Drag the dashed limit line (or its red tag): change the limit; double-click it: type a value\n"
             "Chip thickness: the dashed line is a target, not a limit; it is the middle of the colors "
             "(under: blue to purple, above: green to yellow); above it is not an issue\n"
             "Blue dotted line (chip thickness): the minimum; under it the edge rubs instead of cutting\n"
             "Click a graph name: color the 3D path by that graph (it turns blue)\n"
             "Small arrow next to the name: choose what the graph shows\n"
             "Keys (click in the panel first): Space = play/pause, Left/Right = step, Home/End = start/end")


def _apply_theme(theme):
    """Make theme (LIGHT_THEME or DARK_THEME) the one in use. Returns True if it changed."""
    global _theme, BG, BAND, TEXT, SUBTEXT, FRAME, GRID, GRID_ALPHA, INK, GLYPH, GLYPH_HOVER, LOW_START
    if theme is _theme:
        return False
    _theme = theme
    BG, BAND, TEXT, SUBTEXT, FRAME = theme["BG"], theme["BAND"], theme["TEXT"], theme["SUBTEXT"], theme["FRAME"]
    GRID, GRID_ALPHA, INK = theme["GRID"], theme["GRID_ALPHA"], theme["INK"]
    GLYPH, GLYPH_HOVER, LOW_START = theme["GLYPH"], theme["GLYPH_HOVER"], theme.get("LOW_START", False)
    return True


_apply_theme(LIGHT_THEME)


def _theme_for(widget):
    """LIGHT_THEME or DARK_THEME for the panel widget sits in. FreeCAD's themes are style sheets; they set
    the colors of the widgets (the palette), so a dark theme has light text on a dark window color."""
    if CHART_THEME == "Light":
        return LIGHT_THEME
    if CHART_THEME == "Dark":
        return DARK_THEME
    # The theme's name first: FreeCAD's own themes ("FreeCAD Dark") use FreeCAD's Qt style, which does not
    # always give the panel a dark palette. A name without "dark" or "light" (OpenSystem, ...) falls
    # through to the palette.
    try:
        import FreeCAD
        name = FreeCAD.ParamGet(THEME_PARAMS).GetString("Theme", "").lower()
    except Exception:
        name = ""
    if "dark" in name:
        return DARK_THEME
    if "light" in name or "classic" in name:
        return LIGHT_THEME
    holder = widget.parentWidget() or widget
    pal = holder.palette()
    window = pal.color(QtGui.QPalette.Window).lightness()
    text = pal.color(QtGui.QPalette.WindowText).lightness()
    if abs(text - window) > 60:
        dark = text > window
    else:
        dark = window < 128
    return DARK_THEME if dark else LIGHT_THEME


_theme_listeners = []      # functions to call after the graphs switched light <-> dark (kept weakly)


def on_chart_theme_change(method):
    """Call method (a bound method) after the graphs switched between their light and dark colors. The
    graphs are the one place that notices a theme switch reliably (also on Apply in the Preferences: Qt
    does not send every widget a style change, and FreeCAD loads a theme's settings without notice)."""
    import weakref
    _theme_listeners.append(weakref.WeakMethod(method))


def _tell_theme_listeners():
    alive = []
    for ref in _theme_listeners:
        fn = ref()
        if fn is None:
            continue
        try:
            fn()
            alive.append(ref)
        except RuntimeError:                  # its widget was closed
            pass
    _theme_listeners[:] = alive


def _repaint_panel(widget):
    """The chart colors changed: repaint every widget of the panel widget sits in (data column, hints,
    tool card, ...: they read these colors when they paint). Once per theme switch."""
    top = widget
    while top.parentWidget() is not None and not isinstance(top, QtWidgets.QDockWidget):
        top = top.parentWidget()
    for w in [top] + top.findChildren(QtWidgets.QWidget):
        w.update()


def _shade(color, amount):
    """color made a bit darker on a light chart, a bit lighter on a dark chart (amount like QColor.darker)."""
    c = QtGui.QColor(color)
    return c.lighter(amount + (amount - 100)) if _theme is DARK_THEME else c.darker(amount)


def _ink(alpha):
    c = QtGui.QColor(INK)
    c.setAlpha(alpha)
    return c


def _tag_brush(rect, left, right):
    """A brush that goes from color left (left edge of rect) to color right (right edge)."""
    rect = QtCore.QRectF(rect)
    g = QtGui.QLinearGradient(rect.topLeft(), rect.topRight())
    g.setColorAt(0.0, QtGui.QColor(left))
    g.setColorAt(1.0, QtGui.QColor(right))
    return QtGui.QBrush(g)


class FlatButton(QtWidgets.QToolButton):
    """A small flat button drawn by hand: grey glyph, lit up with a soft background on hover.
    kind = "arrow" (a small triangle, for a menu) or "help" (a question mark).
    It is drawn here, so Qt adds no extra menu arrow of its own."""

    def __init__(self, kind, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.setFixedSize(20, 20)
        self.setAutoRaise(True)
        self.setAttribute(QtCore.Qt.WA_Hover, True)
        self.setCursor(QtCore.Qt.PointingHandCursor)

    def enterEvent(self, ev):
        self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self.update()
        super().leaveEvent(ev)

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        hover = self.underMouse()
        down = self.isDown()
        framed = self.kind == "minus"                  # (old button, not used any more) always shows its border
        if hover or down or framed:
            alpha = 70 if down else (40 if hover else 0)
            p.setPen(QtGui.QPen(_ink(120 if (hover or down) else 80), 1))
            p.setBrush(_ink(alpha))
            p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 4, 4)
        color = QtGui.QColor(GLYPH_HOVER) if (hover or down) else QtGui.QColor(GLYPH)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        if self.kind == "arrow":
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(color)
            poly = QtGui.QPolygonF([QtCore.QPointF(cx - 4, cy - 2), QtCore.QPointF(cx + 4, cy - 2),
                                    QtCore.QPointF(cx, cy + 3)])
            p.drawPolygon(poly)
        elif self.kind in ("plus", "minus"):
            half = min(self.width(), self.height()) * 0.28
            p.setPen(QtGui.QPen(color, 2))
            p.drawLine(QtCore.QPointF(cx - half, cy), QtCore.QPointF(cx + half, cy))
            if self.kind == "plus":
                p.drawLine(QtCore.QPointF(cx, cy - half), QtCore.QPointF(cx, cy + half))
        elif self.kind == "close":                     # an X
            half = min(self.width(), self.height()) * 0.22
            p.setPen(QtGui.QPen(color, 1.8))
            p.drawLine(QtCore.QPointF(cx - half, cy - half), QtCore.QPointF(cx + half, cy + half))
            p.drawLine(QtCore.QPointF(cx - half, cy + half), QtCore.QPointF(cx + half, cy - half))
        elif self.kind == "dots":                      # three dots: more options
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(color)
            for dx in (-5.0, 0.0, 5.0):
                p.drawEllipse(QtCore.QPointF(cx + dx, cy), 1.6, 1.6)
        else:
            f = QtGui.QFont(self.font())
            f.setBold(True)
            p.setFont(f)
            p.setPen(color)
            p.drawText(self.rect(), QtCore.Qt.AlignCenter, "?")
        p.end()


class Chart(QtWidgets.QWidget):
    LEFT, RIGHT, TOP, BOTTOM = 58, 10, 12, 24     # TOP: room for the issue strip above the plot

    def __init__(self, starts, ends, values, ops, limit, total, label, minimum=None):
        super().__init__()
        self.limit_time = 0.0        # the time whose limit step the mouse is over / drags
        self._min_tip_shown = False  # the minimum line's tooltip is up
        self._hover_t = 0.0
        self.cursor_t = 0.0
        self.marks = []
        self.holder_marks = []
        self.deep_marks = []
        self.plunge_marks = []
        self.spans = []
        self.on_seek = None          # set by the player
        self.on_view = None          # called with this chart after the user changes the view (zoom/move)
        self.show_time_labels = True # the time numbers under the chart
        self.colors_3d = False       # True: this graph colors the 3D path (the bubble at the title is lit)
        self.on_activate = None      # called when the bubble is clicked (= color the 3D path by this graph)
        self.on_limit = None         # called with (value, final) while the limit line is dragged
        self._limit_moved = False    # the limit line really moved while the button was down (not a click)
        self.on_title_click = None   # called with the global mouse position when the title is clicked
        self._limit_drag = None      # while dragging the limit: the frozen top value of the y axis
        self._ymax = 1.0
        self._hover = None           # what the mouse is over: "name", "arrow" or None
        self._down = None            # "name" / "arrow" while that part of the title is pressed
        self._menu_closed = 0.0      # when the title menu last closed (a click on its button closes it)
        self._cursor_drag = False    # True while the time cursor is being dragged
        self._op_hits = []           # (rectangle, start, end) of the operation names, for clicking
        self._hover_op = None        # the operation name under the mouse (rectangle, start, end)
        self._last_pos = None        # last mouse position inside the chart (None when the mouse is outside)
        self.on_hint = None          # called with a key ("plot", "limit", "name", "arrow") when the hover changes
        self._pan = None
        self.setMinimumHeight(110)
        # small buttons inside the chart, top right, from left to right:  ?  +  ...  X
        # The menu is filled by whoever owns the chart; + and X call on_add / on_close and only show
        # while the mouse is over this graph (and only when adding / closing is possible, set_edit_buttons).
        self.menu_button = FlatButton("dots", self)
        self.menu_button.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self.menu_button.setToolTip("Graph options")
        self.on_add = None           # called when + is clicked (add a graph under this one)
        self.on_close = None         # called when X is clicked (close this graph)
        self._can_add = False
        self._can_close = False
        self.add_button = FlatButton("plus", self)
        self.add_button.setToolTip("Add a graph under this one")
        self.add_button.clicked.connect(lambda _=False: self.on_add and self.on_add())
        self.add_button.hide()
        self.close_button = FlatButton("close", self)
        self.close_button.setToolTip("Close this graph")
        self.close_button.clicked.connect(lambda _=False: self.on_close and self.on_close())
        self.close_button.hide()
        # the "?" help button: only the top graph of a stack shows it (see set_help_visible)
        self.help_button = FlatButton("help", self)
        self.help_button.setToolTip(HELP_TEXT)
        self.help_button.clicked.connect(lambda _=False: self._show_help())
        self.help_button.hide()
        self.setMouseTracking(True)
        self.setFocusPolicy(QtCore.Qt.ClickFocus)      # a click gives the panel the keyboard focus (shortcuts)
        self.set_data(starts, ends, values, ops, limit, total, label, minimum)

    def set_spans(self, spans):
        """(start, end) times of violation stretches: yellow strip."""
        self.spans = list(spans)
        self._cache = None
        self.update()

    def zoom_to(self, t0, t1):
        pad = max((t1 - t0) * 1.0, self.total * 0.01)
        self._set_view(t0 - pad, t1 + pad)

    def set_marks(self, times, holder_times=(), deep_times=(), plunge_times=()):
        """Times (cutting minutes) to mark: rapid collisions (orange), holder collisions (red), too deep
        cuts (brown) and plunges too fast (purple)."""
        self.plunge_marks = list(plunge_times)
        self.marks = list(times)
        self.holder_marks = list(holder_times)
        self.deep_marks = list(deep_times)
        self._cache = None
        self.update()

    empty_text = ""        # set: the chart shows this text in place of the values (no material, ...)
    target = False         # set: the dashed line is a target, not a limit (chip thickness): no magenta above it

    def set_data(self, starts, ends, values, ops, limit, total, label, minimum=None):
        """Show new data (first time, or after a refresh). Keeps the
        zoom if the new data still fits. limit: one number or one per piece (a limit per tool,
        drawn as a line with steps); minimum: None or one per piece (NaN = none there)."""
        old_total = getattr(self, "total", None)
        was_full = old_total is None or self.view == (0.0, old_total)
        self.starts = np.asarray(starts, dtype=float)
        self.ends = np.asarray(ends, dtype=float)
        self.values = np.asarray(values, dtype=float)
        self.ops = list(ops)
        n = len(self.values)
        self.limits = np.array(np.broadcast_to(np.asarray(limit, dtype=float), (n,)), dtype=float)
        self.minimum = None if minimum is None else np.asarray(minimum, dtype=float)
        self._lim_runs = self._runs(self.limits)
        self._min_runs = self._runs(self.minimum) if self.minimum is not None else []
        self.total = total = max(float(total), MIN_TOTAL)
        self.limit = self._limit_at(self.cursor_t)
        self.label = label
        t0, t1 = (0.0, total) if was_full else self.view
        t1 = min(t1, total)
        self.view = (t0, t1) if t1 - t0 > 1e-9 else (0.0, total)
        self.cursor_t = min(self.cursor_t, total)
        self._cache = None
        self._cache_key = None
        self.update()

    # ---- limits per piece
    def _runs(self, arr):
        """[(start time, end time, value)] of the stretches where arr keeps one value (NaN stretches left out)."""
        n = len(arr)
        if n == 0:
            return []
        same = np.isclose(arr[1:], arr[:-1], equal_nan=True)
        cuts = np.r_[0, np.nonzero(~same)[0] + 1, n]
        return [(float(self.starts[a]), float(self.ends[b - 1]), float(arr[a]))
                for a, b in zip(cuts[:-1], cuts[1:]) if not np.isnan(arr[a])]

    def _index_at(self, t):
        n = len(self.limits)
        return min(max(int(np.searchsorted(self.ends, t, side="left")), 0), n - 1) if n else 0

    def _limit_at(self, t):
        return float(self.limits[self._index_at(t)]) if len(self.limits) else 1.0

    def _run_at(self, t):
        for run in self._lim_runs:
            if run[0] - 1e-12 <= t <= run[1] + 1e-12:
                return run
        return (0.0, self.total, self._limit_at(t))

    # ---- helpers
    def _pw(self):
        return max(10, self.width() - self.LEFT - self.RIGHT)

    def _x_of(self, ev):
        pos = ev.position() if hasattr(ev, "position") else ev.pos()
        return pos.x()

    def _time_at(self, x):
        t0, t1 = self.view
        frac = max(0.0, min(1.0, (x - self.LEFT) / float(self._pw())))
        return t0 + frac * (t1 - t0)

    def _set_view(self, t0, t1):
        span = min(self.total, max(t1 - t0, self._min_span()))
        t0 = max(0.0, min(t0, self.total - span))
        self.view = (t0, t0 + span)
        self._cache = None
        self.update()
        if self.on_view:
            self.on_view(self)

    def set_edit_buttons(self, can_add, can_close):
        """Whether + (add a graph) and X (close this graph) may be shown."""
        self._can_add, self._can_close = bool(can_add), bool(can_close)
        self._show_edit_buttons(self.underMouse())

    def _show_edit_buttons(self, on):
        self.add_button.setVisible(on and self._can_add)
        self.close_button.setVisible(on and self._can_close)

    def enterEvent(self, ev):
        self._show_edit_buttons(True)
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self._show_edit_buttons(False)
        self._last_pos = None
        if self._hover is not None:
            self._hover = None
            self._hover_op = None
            self.update()
        self.unsetCursor()
        self._hint("plot")
        super().leaveEvent(ev)

    def resizeEvent(self, ev):
        right = self.width() - self.RIGHT
        self.close_button.move(right - 24, self.TOP + 3)
        self.menu_button.move(right - 46, self.TOP + 3)
        self.add_button.move(right - 68, self.TOP + 3)
        self.help_button.move(right - 90, self.TOP + 3)
        super().resizeEvent(ev)

    def set_help_visible(self, on):
        self.help_button.setVisible(bool(on))

    def _show_help(self):
        QtWidgets.QToolTip.showText(self.help_button.mapToGlobal(QtCore.QPoint(-300, 24)),
                                    HELP_TEXT, self.help_button)

    def _title_rect(self):
        """The title as a split button: the name (click = color the 3D path by this graph) and a small
        arrow part (click = choose what the graph shows)."""
        bold = QtGui.QFont(self.font())
        bold.setBold(True)
        fm = QtGui.QFontMetrics(bold)
        try:
            tw = fm.horizontalAdvance(self.label)
        except AttributeError:
            tw = fm.width(self.label)
        return QtCore.QRect(self.LEFT + 6, self.TOP + 2, tw + 16 + 22, 20)

    def _arrow_rect(self):
        r = self._title_rect()
        return QtCore.QRect(r.right() - 21, r.top(), 22, r.height())

    def _name_rect(self):
        r = self._title_rect()
        return QtCore.QRect(r.left(), r.top(), r.width() - 22, r.height())

    @staticmethod
    def _fmt(v):
        """A number for the axis: no scientific notation for normal values."""
        if v >= 1000:
            return "%d" % round(v)
        if v >= 100:
            return "%.0f" % v
        if v >= 10:
            return "%.1f" % v
        if v >= 1:
            return "%.2f" % v
        return "%.3g" % v

    def _tag_rect(self):
        """The red limit tag in the left margin."""
        ph = self.height() - self.TOP - self.BOTTOM
        ty = max(self.TOP, min(self.TOP + ph - 16, self._limit_y(self.limit_time) - 8))
        return QtCore.QRect(4, ty, self.LEFT - 3, 16)

    def _paint_limit_hover(self, p):
        """Brighter, thicker limit line (the step of one tool) and tag while the mouse is over it or it is
        dragged."""
        a, b, value = self._run_at(self.limit_time)
        ly = self._limit_y(self.limit_time)
        t0, t1 = self.view
        pw = self._pw()
        x0 = self.LEFT + int((max(a, t0) - t0) / (t1 - t0) * pw)
        x1 = self.LEFT + int((min(b, t1) - t0) / (t1 - t0) * pw)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        p.setPen(QtGui.QPen(QtGui.QColor("#ee4b47"), 3))
        p.drawLine(max(self.LEFT, x0), ly, min(self.LEFT + pw, x1), ly)
        rect = self._tag_rect()
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(_tag_brush(rect, TAG_HOVER_LEFT, TAG_HOVER_RIGHT))
        p.drawRect(rect)
        f = QtGui.QFont(self.font())
        f.setPointSize(8)
        p.setFont(f)
        p.setPen(QtGui.QColor("#ffffff"))
        p.drawText(QtCore.QRect(4, rect.top(), self.LEFT - 8, 16), QtCore.Qt.AlignCenter, "%.4g" % value)
        p.setRenderHint(QtGui.QPainter.Antialiasing, False)
        p.setBrush(QtCore.Qt.NoBrush)

    def _refresh_hover(self):
        """The names are redrawn after a zoom or resize: make sure the highlight still sits on a name
        that is really under the mouse."""
        if self._hover != "opname":
            return
        hit = self._op_hit(self._last_pos) if self._last_pos is not None else None
        if hit is None:
            self._hover = None
            self._hover_op = None
            self.unsetCursor()
        else:
            self._hover_op = hit

    def _paint_op_hover(self, p):
        """Light up the operation under the mouse: its name and its stretch of the plot."""
        rect, a_t, b_t = self._hover_op
        t0, t1 = self.view
        span = t1 - t0
        pw = self._pw()
        x0 = self.LEFT + int((max(a_t, t0) - t0) / span * pw)
        x1 = self.LEFT + int((min(b_t, t1) - t0) / span * pw)
        ph = self.height() - self.TOP - self.BOTTOM
        p.fillRect(x0, self.TOP, max(1, x1 - x0), ph, QtGui.QColor(255, 255, 255, 38))
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(255, 255, 255, 110))
        p.drawRoundedRect(rect.adjusted(-2, 0, 2, 0), 3, 3)
        p.setRenderHint(QtGui.QPainter.Antialiasing, False)
        p.setBrush(QtCore.Qt.NoBrush)

    def _cursor_x(self):
        t0, t1 = self.view
        return self.LEFT + int((self.cursor_t - t0) / (t1 - t0) * self._pw())

    def _near_cursor(self, pos):
        """Mouse over the time cursor line (or its handle at the bottom)?"""
        x = self._cursor_x()
        return (self.LEFT <= x <= self.LEFT + self._pw() and abs(pos.x() - x) <= 4
                and self.TOP <= pos.y() <= self.height())

    def _hint(self, key):
        if self.on_hint:
            self.on_hint(key)

    def _limit_y(self, t=None):
        """y of the limit at time t (default: at the cursor)."""
        ph = self.height() - self.TOP - self.BOTTOM
        value = self.limit if t is None else self._limit_at(t)
        return self.TOP + ph - int(value / self._ymax * ph)

    def set_colors_3d(self, on):
        self.colors_3d = bool(on)
        self._cache = None
        self.update()

    def sync_view(self, t0, t1):
        """Take over the view of another chart (no callback, so no endless loop)."""
        self.view = (t0, t1)
        self._cache = None
        self.update()

    def set_axis_visible(self, on):
        """Time numbers under the chart on or off (only the lowest chart of a stack needs them)."""
        self.BOTTOM = 24 if on else 6
        self.show_time_labels = on
        self._cache = None
        self.update()

    def _min_span(self):
        return max(self.total * 0.002, 0.002)

    def set_cursor(self, t):
        self.cursor_t = t
        lim = self._limit_at(t)
        if lim != self.limit:            # another tool's limit: the tag in the margin shows it
            self.limit = lim
            self._cache = None
        t0, t1 = self.view
        if t < t0 or t > t1:             # keep the cursor in view
            span = t1 - t0
            self._set_view(t - span / 2.0, t + span / 2.0)
        self.update()

    # ---- the area under the line: built with numpy in one go, no loop over pieces or pixels ----
    @staticmethod
    def _nice_step(raw):
        """A round step (1, 2 or 5 times a power of ten) that is at least raw."""
        mag = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1.0
        step = mag
        for m in (1, 2, 5, 10):
            step = m * mag
            if step >= raw:
                break
        return step

    @staticmethod
    def _blur(x, sigma):
        """Gaussian blur of a 1D array (sigma in pixels); the ends are extended, not faded."""
        if sigma < 0.5 or len(x) < 3:
            return x
        r = int(3 * sigma) + 1
        k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
        k /= k.sum()
        return np.convolve(np.pad(x, (r, r), mode="edge"), k, mode="valid")

    def _rgb_for(self, values, limit):
        """The colors of data_builder.colors_array (the one colormap of Cammi), as an array (3, n). limit: one
        number or one per value."""
        start = colors.dark_start() if LOW_START else 0.0
        lim = np.asarray(limit, dtype=float)
        top = lim * colors.TARGET_TOP if self.target else lim     # a target: the palette runs to 2 x the target
        if start > 0:                             # dark chart: skip the darkest start of the palette
            values = np.where((values > top) | (lim <= 0), values, start * top + (1.0 - start) * values)
        return data_builder.colors_array(values, limit, self.target).T.astype(np.float64)

    def _area_image(self, pw, ph, dpr, t0, t1, ymax):
        """The line with the colored area under it, as one picture (QImage) the size of the plot.
        Per pixel column: the highest value there. Colors and outline are blurred sideways, so the colors
        run into each other; the area is solid under the line and fades out toward the bottom."""
        n = len(self.values)
        W, H = int(round(pw * dpr)), int(round(ph * dpr))
        if n == 0 or W < 4 or H < 4 or t1 <= t0:
            return None
        # the pieces in view, and for every pixel column the highest piece in it
        a = min(max(int(np.searchsorted(self.ends, t0, side="right")), 0), n - 1)
        b = min(max(int(np.searchsorted(self.starts, t1, side="left")), a + 1), n)
        vals = self.values[a:b]
        edges = t0 + (t1 - t0) * (np.arange(W) / float(W))
        first = np.clip(np.searchsorted(self.ends[a:b], edges, side="right"), 0, len(vals) - 1)
        col = np.maximum.reduceat(vals, first)
        # the height: the highest piece in the column, so a thin peak (a short plunge, or any peak when zoomed
        # out) keeps its height; the outline is only rounded at the feet
        peak = np.maximum(col, np.maximum(np.r_[col[1:], col[-1]], np.r_[col[0], col[:-1]]))
        curve = np.maximum(self._blur(peak, SMOOTH * dpr), peak)
        # the color: what the column cuts most of the time (time-weighted, air left out), not its highest
        # piece. Zoomed out, one column holds many pieces: with the highest one, 30 short magenta corners
        # painted the whole of a mostly green operation magenta. A peak over the
        # limit shows as a magenta tip above the limit line instead (below).
        dur = (self.ends[a:b] - self.starts[a:b]) * (vals > 0)
        den = np.add.reduceat(dur, first)
        avg = np.where(den > 0, np.add.reduceat(vals * dur, first) / np.maximum(den, 1e-12), col)
        avg = np.minimum(avg, col)                 # the sum's rounding must not lift a value on the limit over it
        weight = (avg + 1e-9) ** 2
        lim = self.limits[a:b][first]               # the limit of the tool in each pixel column
        mixed = np.stack([self._blur(c * weight, BLEED * dpr) for c in self._rgb_for(avg, lim)])
        rgb = mixed / np.maximum(self._blur(weight, BLEED * dpr), 1e-12)
        if colors.breaks_at_limit(self.target):    # above the limit: its own over color, not blended
            over = avg > lim
            if over.any():
                rgb[:, over] = self._rgb_for(avg[over], lim[over])
        tip = (peak > lim) & (avg <= lim)          # a column mostly under, with a peak over: a magenta tip

        y = np.clip(H - curve / ymax * H, 0.0, float(H)).astype(np.float32)       # line position per column
        depth = (np.arange(H, dtype=np.float32)[:, None] + 0.5) - y[None, :]      # pixels below the line
        room = np.maximum(H - y, 1.0)                                             # column height in pixels
        # every column fades over the lowest FADE pixels (or over its own height, if it is lower): a tall bar
        # stays saturated where its lower neighbours are, so it shows no pale stripe next to them
        shown = room[curve > 0]
        fade = max(float(np.median(shown)) if len(shown) else float(H), FADE_MIN * H)
        ref = (room - FADE_HOLD * (room - np.minimum(room, fade)))[None, :]
        z = (H - 0.5) - np.arange(H, dtype=np.float32)[:, None]                  # pixels above the bottom
        fill = np.clip(z / ref, 0.0, 1.0) ** FADE_POWER * FILL_ALPHA              # solid at the line, 0 at the bottom
        fill *= np.clip(depth + 0.5, 0.0, 1.0)                                    # soft top edge
        line = np.clip(LINE_WIDTH * dpr / 2.0 + 0.5 - np.abs(depth), 0.0, 1.0)    # the line itself
        alpha = np.maximum(fill, line) * (curve > 0)[None, :]
        arr = np.empty((H, W, 4), dtype=np.uint8)
        if tip.any():
            # the part of a tip above its limit line in the over color of the peak (rows above the limit)
            y_lim = (H - lim / ymax * H)[None, :]
            above = (np.arange(H, dtype=np.float32)[:, None] + 0.5 < y_lim) & tip[None, :]
            top = self._rgb_for(np.where(tip, peak, lim), lim)
            for k in range(3):
                arr[:, :, k] = np.clip(np.where(above, top[k][None, :], rgb[k][None, :]) * alpha * 255.0 + 0.5,
                                       0, 255)
        else:
            for k in range(3):                                                    # premultiplied colors
                arr[:, :, k] = np.clip(rgb[k][None, :] * alpha * 255.0 + 0.5, 0, 255)
        arr[:, :, 3] = np.clip(alpha * 255.0 + 0.5, 0, 255)
        image = QtGui.QImage(arr.data, W, H, 4 * W, QtGui.QImage.Format_RGBA8888_Premultiplied).copy()
        image.setDevicePixelRatio(dpr)
        return image

    def _paint_grid(self, p, font, left, top, pw, ph, t0, t1, ymax):
        """Thin grid lines: horizontal at round values, vertical at the time ruler's ticks (clipped to the plot)."""
        span = t1 - t0
        line = QtGui.QColor(GRID)
        line.setAlpha(GRID_ALPHA)
        p.setRenderHint(QtGui.QPainter.Antialiasing, False)
        p.setPen(QtGui.QPen(line, 1))
        step = self._nice_step(ymax / 4.0)
        v = step
        while v < ymax * 0.98:
            y = top + ph - int(v / ymax * ph)
            p.drawLine(left, y, left + pw, y)
            v += step
        step, _ = time_step(span / 8.0)
        tick = math.ceil(t0 / step - 1e-9) * step
        while tick <= t1 + 1e-9:
            x = left + int((tick - t0) / span * pw)
            p.drawLine(x, top, x, top + ph)
            tick += step
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)

    # ---- the static part (grid, area, limit, labels), redrawn on zoom/resize
    def _build(self, w, h, dpr):
        pix = QtGui.QPixmap(int(w * dpr), int(h * dpr))
        pix.setDevicePixelRatio(dpr)
        pix.fill(QtGui.QColor(BG))
        p = QtGui.QPainter(pix)
        try:
            self._draw_static(p, w, h, dpr)
        finally:
            p.end()                       # also after an error: Qt must not lose a picture that is still painted on
        return pix

    def _draw_static(self, p, w, h, dpr):
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        p.setRenderHint(QtGui.QPainter.TextAntialiasing, True)
        font = QtGui.QFont(self.font())
        font.setPointSize(9)
        small = QtGui.QFont(font)
        small.setPointSize(8)

        left, top = self.LEFT, self.TOP
        pw = max(10, w - self.LEFT - self.RIGHT)
        ph = max(10, h - self.TOP - self.BOTTOM)
        t0, t1 = self.view
        span = t1 - t0
        vmax = float(self.values.max()) if len(self.values) else 0.0
        # plunges can be huge; cap the scale at 2.5 x the limit so they
        # do not squash everything else (taller bars are cut off)
        top_lim = float(self.limits.max()) if len(self.limits) else 1.0
        ymax = max(min(vmax, 2.5 * top_lim), top_lim) * 1.08
        if ymax <= 0:
            ymax = 1.0
        if self._limit_drag is not None:
            ymax = self._limit_drag          # frozen while the limit line is dragged
        self._ymax = ymax

        p.setClipRect(left, top, pw, ph)
        # a slightly different background for every other operation
        n_ops = len(self.ops)
        block = 0
        i = 0
        while i < n_ops:
            j = i
            while j + 1 < n_ops and self.ops[j + 1] == self.ops[i]:
                j += 1
            a_t, b_t = self.starts[i], self.ends[j]
            if block % 2 and b_t >= t0 and a_t <= t1:
                xa = left + int((max(a_t, t0) - t0) / span * pw)
                xb = left + int((min(b_t, t1) - t0) / span * pw)
                p.fillRect(xa, top, max(1, xb - xa), ph, QtGui.QColor(BAND))
            block += 1
            i = j + 1
        self._paint_grid(p, font, left, top, pw, ph, t0, t1, ymax)
        image = self._area_image(pw, ph, dpr, t0, t1, ymax)
        if image is not None:
            p.drawImage(QtCore.QPointF(left, top), image)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        p.setClipping(False)

        # operation boundaries and names. A name can be clicked to zoom to that operation.
        p.setFont(small)
        small_fm = QtGui.QFontMetrics(small)
        blocks = []                                   # (name, start time, end time)
        n_ops = len(self.ops)
        i = 0
        while i < n_ops:
            j = i
            while j + 1 < n_ops and self.ops[j + 1] == self.ops[i]:
                j += 1
            blocks.append((str(self.ops[i]), float(self.starts[i]), float(self.ends[j])))
            i = j + 1
        self._op_hits = []
        for name, a_t, b_t in blocks:
            if b_t <= t0 + 1e-9 or a_t >= t1 - 1e-9:       # no real overlap with the view (touching is not enough)
                continue
            if a_t >= t0:                              # boundary line where an operation starts
                xb = left + int((a_t - t0) / span * pw)
                p.setPen(QtGui.QPen(QtGui.QColor(FRAME), 1))
                p.drawLine(xb, top, xb, top + ph)
            x0 = left + int((max(a_t, t0) - t0) / span * pw)
            x1 = left + int((min(b_t, t1) - t0) / span * pw)
            room = x1 - x0 - 8
            if room < 24:                              # too narrow for a name
                continue
            label = small_fm.elidedText(name, QtCore.Qt.ElideRight, room)
            p.setPen(QtGui.QPen(QtGui.QColor(SUBTEXT), 1))
            p.drawText(x0 + 4, top + 38, label)
            try:
                tw = small_fm.horizontalAdvance(label)
            except AttributeError:
                tw = small_fm.width(label)
            self._op_hits.append((QtCore.QRect(x0 + 2, top + 26, tw + 6, 16), a_t, b_t))

        # the issues: short lines in a thin strip ABOVE the plot (inside the plot they grew
        # into a band over the "?" and "..." buttons). One line per pixel column per kind, so a busy stretch
        # zoomed out does not pile lines on top of each other. Stretches over the limit (coloring graph only):
        # magenta, in the middle of the stretch; then plunges (purple), too deep (brown), rapid collisions
        # (orange) and holder collisions (red, drawn last: the most serious on top).
        p.setRenderHint(QtGui.QPainter.Antialiasing, False)
        y0, y1 = 2, top - 3
        mids = [(max(a, t0) + min(b, t1)) / 2.0 for a, b in self.spans if b >= t0 and a <= t1]
        for marks, color in ((mids, colors.MAGENTA), (self.plunge_marks, PLUNGE_MARK), (self.deep_marks, DEEP_MARK),
                             (self.marks, "#e07800"), (self.holder_marks, HOLDER_MARK)):
            xs = {left + int((t - t0) / span * pw) for t in marks if t0 <= t <= t1}
            if not xs:
                continue
            p.setPen(QtGui.QPen(QtGui.QColor(color), 2))
            for x in xs:
                p.drawLine(x, y0, x, y1)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)

        # limit line: one step per tool; the minimum line (dotted) where there is one
        def steps(runs, pen):
            p.setPen(pen)
            prev = None
            for a, b, v in runs:
                if b < t0 or a > t1:
                    prev = None
                    continue
                y = top + ph - int(v / ymax * ph)
                xa = left + int((max(a, t0) - t0) / span * pw)
                xb = left + int((min(b, t1) - t0) / span * pw)
                if prev is not None and abs(prev[0] - a) < 1e-9:
                    p.drawLine(xa, prev[1], xa, y)          # the step at a tool change
                p.drawLine(xa, y, xb, y)
                prev = (b, y)
        pen = QtGui.QPen(QtGui.QColor(LIMIT), 1)
        pen.setStyle(QtCore.Qt.DashLine)
        steps(self._lim_runs, pen)
        if self._min_runs:
            mpen = QtGui.QPen(QtGui.QColor(MINIMUM), 1)
            mpen.setStyle(QtCore.Qt.DotLine)
            steps(self._min_runs, mpen)
            # a small "min" label at the right end of each step that is wide enough to carry it
            p.setFont(small)
            fm = QtGui.QFontMetrics(small)
            p.setPen(QtGui.QColor(MINIMUM))
            for a, b, v in self._min_runs:
                if b < t0 or a > t1:
                    continue
                xa = left + int((max(a, t0) - t0) / span * pw)
                xb = left + int((min(b, t1) - t0) / span * pw)
                text = "min %.3g" % v
                try:
                    tw = fm.horizontalAdvance(text)
                except AttributeError:
                    tw = fm.width(text)
                if xb - xa > tw + 12:
                    y = top + ph - int(v / ymax * ph)
                    ty = max(top + fm.ascent(), y - 3)
                    back = QtGui.QColor(BG)
                    back.setAlpha(200)                      # readable over the colored area
                    p.fillRect(xb - tw - 6, ty - fm.ascent(), tw + 4, fm.height(), back)
                    p.drawText(xb - tw - 4, ty, text)
        ly = top + ph - int(self.limit / ymax * ph)       # the tag shows the limit at the cursor

        # frame, title (inside the chart, top left), axis labels
        p.setPen(QtGui.QPen(QtGui.QColor(FRAME), 1))
        p.drawRect(left, top, pw, ph)
        p.setFont(font)
        p.setPen(QtGui.QPen(QtGui.QColor(TEXT), 1))
        if abs((top + ph) - ly) > 14:
            p.drawText(6, top + ph, "0")
        if abs((top + 8) - ly) > 14:                 # not when the limit tag sits there
            p.drawText(6, top + 12, self._fmt(ymax))
        if self.show_time_labels:
            # time ruler: ticks with clock times (m:ss)
            fm = QtGui.QFontMetrics(font)
            step, decimals = time_step(span / 8.0)
            tick = math.ceil(t0 / step - 1e-9) * step
            p.setPen(QtGui.QPen(QtGui.QColor(SUBTEXT), 1))
            while tick <= t1 + 1e-9:
                x = left + int((tick - t0) / span * pw)
                label = clock(tick, decimals)
                try:
                    tw = fm.horizontalAdvance(label)
                except AttributeError:
                    tw = fm.width(label)
                p.drawLine(x, top + ph, x, top + ph + 4)
                p.drawText(x - tw // 2, h - 6, label)
                tick += step
        # the limit as a red tag in the left margin (like a slider handle with its number)
        small_font = QtGui.QFont(font)
        small_font.setPointSize(max(7, font.pointSize() - 1))
        p.setFont(small_font)
        tag_h = 16
        ty = max(top, min(top + ph - tag_h, ly - tag_h // 2))
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        p.setPen(QtCore.Qt.NoPen)
        tag = QtCore.QRect(4, ty, left - 3, tag_h)
        p.setBrush(_tag_brush(tag, TAG_LEFT, TAG_RIGHT))
        p.drawRect(tag)
        p.setPen(QtGui.QColor("#ffffff"))
        p.drawText(QtCore.QRect(4, ty, left - 8, tag_h), QtCore.Qt.AlignCenter, "%.4g" % self.limit)
        p.setRenderHint(QtGui.QPainter.Antialiasing, False)
        p.setBrush(QtCore.Qt.NoBrush)

    # ---- theme: follow FreeCAD's light or dark theme
    def _check_theme(self):
        """Look at the panel's colors; switch every graph to the light or dark chart colors if needed."""
        try:
            if _apply_theme(_theme_for(self)):
                _repaint_panel(self)
                _tell_theme_listeners()               # the tool card draws its icon and text again
            self.update()
        except RuntimeError:                      # the graph was closed meanwhile
            pass

    def showEvent(self, ev):
        self._check_theme()
        super().showEvent(ev)

    def changeEvent(self, ev):
        """FreeCAD's theme changed (new style sheet or palette): check again once the new colors are set."""
        if ev.type() in (QtCore.QEvent.StyleChange, QtCore.QEvent.PaletteChange):
            QtCore.QTimer.singleShot(0, self._check_theme)
            QtCore.QTimer.singleShot(500, self._check_theme)   # again, in case the theme's name is saved later
        super().changeEvent(ev)

    def paintEvent(self, ev):
        w, h = self.width(), self.height()
        dpr = self.devicePixelRatioF() if hasattr(self, "devicePixelRatioF") else 1.0
        key = (w, h, dpr, id(_theme), colors.version)   # a theme or palette change rebuilds the picture
        if self._cache is None or self._cache_key != key:
            self._cache = self._build(w, h, dpr)
            self._cache_key = key
        p = QtGui.QPainter(self)
        p.drawPixmap(0, 0, self._cache)
        if self.empty_text:
            # nothing to show (an estimate without a material): a line of text instead of an empty chart
            # with a limit that means nothing
            p.fillRect(0, self.TOP, w, h - self.TOP - self.BOTTOM + 1, QtGui.QColor(BG))
            p.setPen(QtGui.QColor(SUBTEXT))
            p.drawText(QtCore.QRect(self.LEFT, self.TOP, self._pw(), h - self.TOP - self.BOTTOM),
                       QtCore.Qt.AlignCenter | QtCore.Qt.TextWordWrap, self.empty_text)
        self._refresh_hover()
        if self._hover == "limit" or self._limit_drag is not None:
            self._paint_limit_hover(p)
        if self._hover == "opname" and self._hover_op is not None:
            self._paint_op_hover(p)
        t0, t1 = self.view
        x = self._cursor_x()
        if self.LEFT <= x <= self.LEFT + self._pw():
            hot = self._hover == "cursor" or self._cursor_drag
            blue = QtGui.QColor(CURSOR_HOVER if hot else CURSOR)
            p.setPen(QtGui.QPen(blue, 3 if hot else 2))
            p.drawLine(x, self.TOP, x, h - self.BOTTOM + 2)
            if self.show_time_labels:
                # a blue handle with the time on the cursor, in the ruler row (lowest graph only)
                txt = clock(self.cursor_t, time_step((t1 - t0) / 8.0)[1])   # as exact as the ruler
                fm = QtGui.QFontMetrics(self.font())
                try:
                    tw = fm.horizontalAdvance(txt)
                except AttributeError:
                    tw = fm.width(txt)
                bw, bh = tw + 14, 17
                bx = max(self.LEFT, min(self.LEFT + self._pw() - bw, x - bw // 2))
                by = h - self.BOTTOM + 1           # the handle starts where the line ends
                p.setRenderHint(QtGui.QPainter.Antialiasing, True)
                p.setPen(QtCore.Qt.NoPen)
                handle = QtCore.QRect(bx, by, bw, bh)
                p.setBrush(_tag_brush(handle, TIME_HOVER_LEFT if hot else TIME_LEFT,
                                      TIME_HOVER_RIGHT if hot else TIME_RIGHT))
                p.drawRect(handle)
                p.setPen(QtGui.QColor("#ffffff"))
                p.drawText(QtCore.QRect(bx, by, bw, bh), QtCore.Qt.AlignCenter, txt)
        self._paint_title(p)
        p.end()

    def _paint_title(self, p):
        """The title split button. Drawn on every paint, so hover, pressed and active states can
        change without rebuilding the graph. Active (colors the 3D path) = blue, like the active item
        in FreeCAD's model tree."""
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        rect, name, arrow = self._title_rect(), self._name_rect(), self._arrow_rect()
        if self.colors_3d:
            base = QtGui.QColor(ACTIVE)
            text = QtGui.QColor(ACTIVE_TEXT)
            edge = QtGui.QColor(0, 0, 0, 70)
            lift = QtGui.QColor(ACTIVE_HOVER)
        else:
            base = _shade(BG, 112)                       # soft background around the title (hides lines behind it)
            text = QtGui.QColor(TEXT)
            edge = _ink(40)
            lift = _shade(BG, 128)
        p.setPen(QtGui.QPen(edge, 1))
        p.setBrush(base)
        p.drawRoundedRect(rect, 4, 4)
        # hover / pressed highlight on the part under the mouse
        for part, box in (("name", name), ("arrow", arrow)):
            if self._hover == part or self._down == part:
                strong = QtGui.QColor(lift)
                if self._down == part:
                    strong = strong.darker(115)
                p.setPen(QtCore.Qt.NoPen)
                p.setBrush(strong)
                p.drawRoundedRect(box.adjusted(1, 1, -1, -1), 4, 4)
        # a thin divider between the two parts
        divider = QtGui.QColor(text)
        divider.setAlpha(70)
        p.setPen(QtGui.QPen(divider, 1))
        p.drawLine(arrow.left(), rect.top() + 4, arrow.left(), rect.bottom() - 4)
        bold = QtGui.QFont(self.font())
        bold.setBold(True)
        p.setFont(bold)
        p.setPen(QtGui.QPen(text, 1))
        p.drawText(name.left() + 8, self.TOP + 16, self.label)
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(text)
        c = arrow.center()
        p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(c.x() - 4, c.y() - 1.5), QtCore.QPointF(c.x() + 4, c.y() - 1.5),
                                       QtCore.QPointF(c.x(), c.y() + 3.5)]))
        p.setRenderHint(QtGui.QPainter.Antialiasing, False)
        p.setBrush(QtCore.Qt.NoBrush)

    # ---- mouse
    def _seek(self, ev):
        if self.on_seek:
            self.on_seek(self._time_at(self._x_of(ev)))

    # The menus open when the mouse button comes UP, not when it goes down (with 3 graphs
    # the menu of a lower graph opens upward, over the mouse; the release then picked the item under it and
    # the menu was gone at once, unless the button was held down).
    def mousePressEvent(self, ev):
        if ev.button() == QtCore.Qt.RightButton:
            self._down = "right"
            return
        if ev.button() == QtCore.Qt.MiddleButton:
            self._pan = (self._x_of(ev), self.view[0])
            return
        pos = ev.pos()
        if self._arrow_rect().contains(pos):
            # a click on the button of the open menu closes it, as in FreeCAD: that click closed the menu
            # a moment ago (Qt passes it on to the button), so it does not open it again
            if time.monotonic() - self._menu_closed < MENU_TOGGLE_S:
                return
            self._down = "arrow"                     # the menu opens on release (mouseReleaseEvent)
            self.update()
        elif self._name_rect().contains(pos):
            self._down = "name"
            self.update()
            if self.on_activate:
                self.on_activate()
            self._down = None
            self.update()
        elif self._op_hit(pos):
            hit = self._op_hit(pos)
            self._hover = None                       # the names move after the zoom: no stale highlight
            self._hover_op = None
            self.unsetCursor()                       # ... and no stale hand cursor
            self._set_view(hit[1], hit[2])           # zoom to that operation
            if self.on_seek:                         # and put the playback at its start (a hair past the
                self.on_seek(hit[1] + 1e-6)          # boundary, so it is the first piece of THIS operation)
        elif self._near_limit_line(pos):
            self.limit_time = self._hover_t          # the tool whose step is dragged
            self._limit_drag = self._ymax            # start dragging the limit line
        else:
            self._cursor_drag = True
            self._seek(ev)

    def _op_hit(self, pos):
        """(rectangle, start, end) of the operation name under the mouse, or None."""
        for hit in self._op_hits:
            if hit[0].contains(pos):
                return hit
        return None

    def _near_min_line(self, pos):
        """The mouse over the minimum line (inside the plot): its value there, else None."""
        if self.minimum is None or not self.LEFT <= pos.x() <= self.LEFT + self._pw():
            return None
        v = float(self.minimum[self._index_at(self._time_at(pos.x()))])
        if v != v:                                       # NaN: no minimum for this tool
            return None
        ph = self.height() - self.TOP - self.BOTTOM
        y = self.TOP + ph - int(v / self._ymax * ph)
        return v if abs(pos.y() - y) <= 4 else None

    def _near_limit_line(self, pos):
        if self.empty_text:
            return False
        if not 2 <= pos.x() <= self.LEFT + self._pw():
            return False
        t = self.cursor_t if pos.x() < self.LEFT else self._time_at(pos.x())   # the tag: the cursor's tool
        if abs(pos.y() - self._limit_y(t)) <= (9 if pos.x() < self.LEFT else 5):
            self._hover_t = t
            return True
        return False

    def mouseMoveEvent(self, ev):
        pos = ev.pos()
        self._last_pos = pos
        if ev.buttons() & QtCore.Qt.MiddleButton and self._pan:
            x0, t0 = self._pan
            t0v, t1v = self.view
            span = t1v - t0v
            dt = -(self._x_of(ev) - x0) / float(self._pw()) * span
            self._set_view(t0 + dt, t0 + dt + span)
        elif self._limit_drag is not None and ev.buttons() & QtCore.Qt.LeftButton:
            self._limit_moved = True
            ph = self.height() - self.TOP - self.BOTTOM
            value = (self.TOP + ph - pos.y()) / float(ph) * self._limit_drag
            value = max(self._limit_drag * 0.01, min(self._limit_drag * 0.995, value))
            if self.on_limit:
                self.on_limit(value, False)
        elif ev.buttons() & QtCore.Qt.LeftButton:
            self._seek(ev)
        else:
            # no button pressed: show what is under the mouse, and what the mouse buttons do here
            hover = None
            if self._near_limit_line(pos):
                self.setCursor(QtCore.Qt.SizeVerCursor)
                hover, key = "limit", "limit"
                if self.limit_time != self._hover_t:
                    self.limit_time = self._hover_t
                    self.update()
            elif self._arrow_rect().contains(pos):
                self.setCursor(QtCore.Qt.PointingHandCursor)
                hover, key = "arrow", "arrow"
            elif self._name_rect().contains(pos):
                self.setCursor(QtCore.Qt.PointingHandCursor)
                hover, key = "name", "name"
            elif self._op_hit(pos):
                self.setCursor(QtCore.Qt.PointingHandCursor)
                hover, key = "opname", "opname"
            elif self._near_cursor(pos):
                self.setCursor(QtCore.Qt.SizeHorCursor)
                hover, key = "cursor", "cursor"
            else:
                self.unsetCursor()
                key = "plot"
            mv = self._near_min_line(pos) if hover is None else None
            if mv is not None:
                QtWidgets.QToolTip.showText(self.mapToGlobal(pos), MINIMUM_TIP % mv, self)
            elif self._min_tip_shown:
                QtWidgets.QToolTip.hideText()
            self._min_tip_shown = mv is not None
            hit = self._op_hit(pos) if hover == "opname" else None
            if hover != self._hover or hit != self._hover_op:
                self._hover = hover
                self._hover_op = hit
                self.update()
            self._hint(key)

    def mouseReleaseEvent(self, ev):
        down, self._down = self._down, None
        if down == "right" and ev.button() == QtCore.Qt.RightButton:
            menu = self.menu_button.menu()          # the same menu as the arrow button
            if menu is not None:
                run = getattr(menu, "exec", None) or menu.exec_
                run(ev.globalPos())
            return
        if down == "arrow":
            self.update()
            if self._arrow_rect().contains(ev.pos()) and self.on_title_click:
                # the menu opens right under the title button, left edges in line (not at the mouse)
                self.on_title_click(self.mapToGlobal(self._title_rect().bottomLeft() + QtCore.QPoint(0, 2)))
                self._menu_closed = time.monotonic()     # the menu runs until it closes (exec)
            return
        self._pan = None
        if self._cursor_drag:
            self._cursor_drag = False
            self.update()
        if self._limit_drag is not None:
            self._limit_drag = None
            self._cache = None
            # only a real drag sets a limit: a click (or the first click of a double-click) changes nothing
            if self.on_limit and self._limit_moved:
                self.on_limit(self._limit_at(self.limit_time), True)
            self._limit_moved = False
            self.update()

    def show_all(self):
        self._set_view(0.0, self.total)

    def mouseDoubleClickEvent(self, ev):
        if ev.button() == QtCore.Qt.LeftButton and self.on_limit and self._near_limit_line(ev.pos()):
            self._limit_drag = None
            self.limit_time = self._hover_t
            self._edit_limit()
            return
        self.show_all()

    def _edit_limit(self):
        """Double-click on the limit line or its tag: a small box over the tag to type the limit (Enter
        sets it, Esc or a click elsewhere leaves it as it was). Replaces "Set limit..." in the menu."""
        box = QtWidgets.QLineEdit(self)
        box.setText("%.4g" % self._limit_at(self.limit_time))
        box.selectAll()
        r = self._tag_rect()
        box.setGeometry(r.left(), r.top() - 3, max(r.width() + 30, 70), r.height() + 6)
        box.setToolTip("Enter: set the limit. Esc: cancel.")
        done = [False]

        def close():
            if not done[0]:
                done[0] = True
                box.hide()
                box.deleteLater()

        def apply():
            text = box.text().strip().replace(",", ".")
            try:
                value = float(text)
            except ValueError:
                value = 0.0
            when = self.limit_time
            close()
            if value > 0 and self.on_limit:
                self.limit_time = when
                self.on_limit(value, True)

        class _Keys(QtCore.QObject):
            def eventFilter(self, obj, ev):
                if ev.type() == QtCore.QEvent.KeyPress and ev.key() == QtCore.Qt.Key_Escape:
                    close()
                    return True
                return False

        keys = _Keys(box)
        box.installEventFilter(keys)
        box.returnPressed.connect(apply)
        box.editingFinished.connect(close)          # focus elsewhere: leave the limit as it was
        box.show()
        box.setFocus()

    def wheelEvent(self, ev):
        steps = ev.angleDelta().y()
        if steps == 0:
            return
        t0, t1 = self.view
        span = t1 - t0
        if ev.modifiers() & QtCore.Qt.ShiftModifier:          # Shift + wheel: move the view
            dt = -(steps / 120.0) * span * 0.1
            self._set_view(t0 + dt, t1 + dt)
            ev.accept()
            return
        factor = 0.8 if steps > 0 else 1.25
        tm = self._time_at(self._x_of(ev))
        frac = (tm - t0) / span if span > 0 else 0.5
        new_span = min(self.total, max(span * factor, self._min_span()))
        self._set_view(tm - frac * new_span, tm - frac * new_span + new_span)
        ev.accept()
