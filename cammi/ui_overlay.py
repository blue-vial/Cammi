# Cammi - ui_overlay.py
# The legend of the 3D view: ONE color bar with its title (what colors the path), round numbers next to it
# and a small triangle handle. It is a normal Qt widget on top of the 3D view.
#   - Drag the bar (anywhere on it) to move it. Near the top of the 3D view it docks there and is horizontal;
#     near the left edge (next to the tree) or the right edge (next to the task panel) it docks there and
#     becomes vertical. In between it stays where you drop it.
#   - Move the mouse over the bar: a handle shows at both ends. Drag one to make the bar longer or shorter
#     (the other end stays where it is). The mouse wheel over the bar does the same around its middle.
#   - Drag the triangle to change the limit (the red end of the bar: the same limit as the dashed line in the graph).
#   - Double-click: back to the top middle.
# Position, size and direction are remembered. The card style (Dark / Light / Auto) colors the text, see below.

from PySide import QtCore, QtGui, QtWidgets

from cammi import colors as palettes      # not "colors": that is the card colors function below
from cammi import log
from cammi.data_builder import color_for

# If the card does not show up, change "view" to "quarter" (and restart FreeCAD).
PARENT = "view"
MARGIN = 12          # distance from the edge of the 3D view, in points
BAR_BACK_ALPHA = 0   # a faint backing behind the legend: 0 = none (text straight on the 3D view, like SolidFlow), 255 = solid
EDGE_ZONE = 80       # the mouse this close to the top, left or right edge of the 3D view docks the bar there
MIN_LENGTH = 120     # the shortest the bar can be made, in points
# When the bar is docked at the right edge and FreeCAD's task panel floats over the right side of the 3D view,
# the bar steps to the left of it. How often (ms) it looks where the task panel is, and the panel's Qt class.
COVER_CHECK_MS = 250
TASK_VIEW_CLASS = "Gui::TaskView::TaskView"
OVERLAY_CLASS = "Gui::OverlayTabWidget"   # FreeCAD's panels floating over the 3D view (overlay mode: the tree...)
# The cards have their own colors (they do not follow the Qt theme, which does not match the 3D view).
# Two styles for the legend bar. "Auto" picks the style that
# fits the background color of FreeCAD's 3D view; the View tab can force Dark or Light.
BACK_ALPHA = 205           # how see-through the cards are: 0 = invisible, 255 = solid
DARK = {"back": "#2e2e2e", "text": "#f2f2f2", "over": "#ff7070", "note": "#ff9a3c"}
LIGHT = {"back": "#ffffff", "text": "#202020", "over": "#c00000", "note": "#c05000"}
MODES = ["Auto", "Dark", "Light"]
VIEW_PARAMS = "User parameter:BaseApp/Preferences/View"     # FreeCAD: where the 3D background is stored
SETTINGS = "User parameter:BaseApp/Preferences/Mod/Cammi"      # the same place as the panel width

_card = None
_anchor = None
_on_limit = None
_mode = "Auto"
_colors = DARK
_seen_on_screen = True     # False: the last Auto check could not look at the screen (FreeCAD was not active)
_watch = None              # follows FreeCAD's theme and 3D background while the legend bar is shown (Auto)
THEME_PARAMS = "User parameter:BaseApp/Preferences/MainWindow"   # FreeCAD: where the theme (style sheet) is stored
THEME_RECHECK_MS = 500     # wait this long after a change, so the 3D view has its new background on screen


def _view_brightness():
    """Brightness (0..255) of what is really on the screen along the bottom edge of the 3D view (the
    middle of four spots), or None if that cannot be read. (A picture of the 3D view itself is not used:
    on some systems it comes out white.) The top is not used: the cards sit there."""
    global _seen_on_screen
    try:
        parent, what = _find_parent()
        if parent is None:
            return None
        # what is on the screen there is FreeCAD only while FreeCAD's window is the active one: with another
        # program in front (a click elsewhere while Cammi starts) its colors were read (white
        # text on a light view). Then the preferences decide, and it looks again once FreeCAD is active.
        if QtWidgets.QApplication.activeWindow() is None or not parent.window().isActiveWindow():
            _seen_on_screen = False
            return None
        w, h = parent.width(), parent.height()
        if w < 80 or h < 80:
            return None
        screen = parent.screen() if hasattr(parent, "screen") else QtGui.QGuiApplication.primaryScreen()
        origin = screen.geometry().topLeft()
        values = []
        for x in (12, w // 4, w // 2, (3 * w) // 4):
            g = parent.mapToGlobal(QtCore.QPoint(x, h - 12))
            pixmap = screen.grabWindow(0, g.x() - origin.x(), g.y() - origin.y(), 1, 1)
            if pixmap.isNull():
                continue
            c = QtGui.QColor(pixmap.toImage().pixel(0, 0))
            values.append(0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue())
        if len(values) < 3 or all(v < 1 for v in values):      # nothing read, or all black: did not work
            return None
        values.sort()
        _seen_on_screen = True
        return values[len(values) // 2]
    except Exception:
        return None


_why = ""          # how Auto chose light or dark, for the Report view

def _background_is_light():
    """True / False: is the 3D view's background light? None if it cannot be found.
    First looks at the picture of the 3D view itself; if that does not work, at the background colors
    in FreeCAD's View preferences (with a gradient: the average)."""
    import FreeCAD
    global _why
    seen = _view_brightness()
    if seen is not None:
        _why = "3D view brightness %.0f of 255" % seen
        return seen > 128
    try:
        group = FreeCAD.ParamGet(VIEW_PARAMS)
        lights, names = [], []
        for name in ("BackgroundColor", "BackgroundColor2", "BackgroundColor3", "BackgroundColor4"):
            value = group.GetUnsigned(name, 1)           # 1 = not stored (no real color is 0x00000001)
            if value == 1:
                continue
            r, g, b = (value >> 24) & 255, (value >> 16) & 255, (value >> 8) & 255
            lights.append(0.299 * r + 0.587 * g + 0.114 * b)
            names.append("%s #%02x%02x%02x" % (name, r, g, b))
        if not lights:
            return None
        _why = "3D background " + ", ".join(names)
        return sum(lights) / len(lights) > 128
    except Exception:
        return None




def load_mode():
    """The card style chosen last time ('Auto' if none)."""
    import FreeCAD
    try:
        mode = FreeCAD.ParamGet(SETTINGS).GetString("CardStyle", "Auto")
    except Exception:
        mode = "Auto"
    return mode if mode in MODES else "Auto"


def save_mode(mode):
    import FreeCAD
    try:
        FreeCAD.ParamGet(SETTINGS).SetString("CardStyle", mode)
    except Exception:
        pass


def start_mode(mode):
    """Only remember the style (the panel starts with its box on Auto); the next show_card() applies it."""
    global _mode
    _mode = mode if mode in MODES else "Auto"


def set_mode(mode):
    """mode: 'Auto', 'Dark' or 'Light'. Redraws the legend bar."""
    global _mode, _colors
    import FreeCAD
    _mode = mode if mode in MODES else "Auto"
    if _mode == "Light":
        _colors = LIGHT
    elif _mode == "Dark":
        _colors = DARK
    else:
        global _why
        _why = "background not found"
        light = _background_is_light()
        _colors = LIGHT if light else DARK
        log.detail("Cammi legend bar: %s (%s).\n" % ("light" if light else "dark", _why))
    if _card is not None:
        _card.update()


def colors():
    """The colors of the cards now: a dict with back, text, over, note."""
    return _colors


class _ThemeWatch(QtCore.QObject):
    """Auto style: look at the 3D background again when FreeCAD's theme or 3D background changes.
    Costs nothing in between: it only wakes up on a change of those preferences, or when the legend bar
    gets a new Qt style or palette (LegendBar.changeEvent).
    While a dialog is open (the Preferences window can cover the 3D view) it waits until it is closed."""

    def __init__(self):
        super().__init__()
        import FreeCAD
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._recheck)
        self._groups = []
        for path in (VIEW_PARAMS, THEME_PARAMS):
            try:
                group = FreeCAD.ParamGet(path)
                group.Attach(self)
                self._groups.append(group)
            except Exception:
                pass
        # FreeCAD's window becomes the active one again: look at the screen, if the last check could not
        app = QtWidgets.QApplication.instance()
        if app is not None and hasattr(app, "applicationStateChanged"):
            app.applicationStateChanged.connect(self._on_state)

    def _on_state(self, state):
        if state == QtCore.Qt.ApplicationActive and not _seen_on_screen:
            self.schedule()

    def OnChange(self, group, name):          # called by FreeCAD when a preference in the group changes
        if name.startswith("Background") or name in ("StyleSheet", "Theme", "OverlayActiveStyleSheet"):
            self.schedule()

    def schedule(self):
        if _mode == "Auto":
            self._timer.start(THEME_RECHECK_MS)

    def _recheck(self):
        if _mode != "Auto" or _card is None:
            return
        if QtWidgets.QApplication.activeModalWidget() is not None:     # a dialog may cover the 3D view
            self._timer.start(THEME_RECHECK_MS)
            return
        set_mode("Auto")

    def stop(self):
        self._timer.stop()
        try:
            QtWidgets.QApplication.instance().applicationStateChanged.disconnect(self._on_state)
        except Exception:
            pass
        for group in self._groups:
            try:
                group.Detach(self)
            except Exception:
                pass
        self._groups = []


def _text_width(fm, text):
    try:
        return fm.horizontalAdvance(text)
    except AttributeError:
        return fm.width(text)


def _nice_step(raw):
    """A round step (1, 2 or 5 times a power of ten) that is at least raw."""
    import math
    mag = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1.0
    step = mag
    for m in (1, 2, 5, 10):
        step = m * mag
        if step >= raw:
            break
    return step


def _number(v):
    return "%d" % round(v) if abs(v) >= 100 else "%.3g" % v


def _title_parts(label):
    """'Removal rate (mm3/min)' -> ('Removal rate', '[mm3/min]')"""
    if " (" in label and label.endswith(")"):
        name, unit = label[:-1].split(" (", 1)
        return name, "[%s]" % unit
    return label, ""


class LegendBar(QtWidgets.QWidget):
    """Title, color bar (0 .. highest value; red at the limit, magenta above it), round numbers next to it."""
    BAR_T = 18             # thickness of the bar, in points
    HANDLE = 14            # room for the limit triangle next to the bar

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(QtCore.Qt.WA_NoSystemBackground, True)
        self.setMouseTracking(True)
        self.label, self.limit, self.top = "", 1.0, 1.0
        self.target = False                   # the line is a target (chip thickness): no magenta above it
        # three fine font sizes (a little smaller than the interface font), hinted so they stay sharp
        self.f_title = self._font(0.95)
        self.f_unit = self._font(0.82)
        self.f_num = self._font(0.80)
        fmt, fmu, fmn = (QtGui.QFontMetrics(f) for f in (self.f_title, self.f_unit, self.f_num))
        self.pad = max(8, fmt.height() // 2)
        self.title_h = fmt.height()
        self.unit_h = fmu.height()
        self.row_h = fmn.height()
        self.num_w = _text_width(fmn, "00000")
        self.title_max = _text_width(fmt, "Removal rate") + 8
        self._bar_key = None                  # the picture of the colors is kept until something changes
        self._bar_img = None
        self.dock, self.vertical = "top", False
        self.fx, self.fy = 0.5, 0.0           # where the middle of the bar is, as a fraction of the 3D view
        self._len = {False: 0, True: 0}       # length of the color bar in points (horizontal, vertical); 0 = not set yet
        self._mode = None                     # while the mouse is down: "move", "min", "max" (an end) or "limit"
        self._hover = False                   # the mouse is over the bar: show the handles at the ends
        self._grab = (0.5, 0.5)
        self._cover = 0                       # points of the right side of the 3D view covered by the task panel
        self._cover_l = 0                     # points of the left side covered by an overlay panel (the tree)
        self._cover_timer = QtCore.QTimer(self)
        self._cover_timer.timeout.connect(self._check_cover)
        self._load()
        self._update_cover_timer()
        self.place()

    @property
    def length(self):
        return self._len[self.vertical]

    @length.setter
    def length(self, value):
        self._len[self.vertical] = int(value)

    def _font(self, k):
        f = QtGui.QFont(self.font())
        if f.pointSizeF() > 0:
            f.setPointSizeF(f.pointSizeF() * k)
        elif f.pixelSize() > 0:
            f.setPixelSize(max(6, int(round(f.pixelSize() * k))))
        try:
            # vertical hinting only: sharp baselines, but natural letter widths (full hinting rounds every
            # letter to whole pixels, which gives uneven gaps at 150% screen scaling)
            f.setHintingPreference(QtGui.QFont.PreferVerticalHinting)
            f.setStyleStrategy(QtGui.QFont.PreferAntialias)
        except Exception:
            pass
        return f

    def _title_h(self):
        """Height of the title: two lines (name, then [unit]) when vertical, one line when horizontal."""
        return self.title_h + self.unit_h if self.vertical else self.title_h

    # ---- remembered between runs
    def _load(self):
        import FreeCAD
        try:
            g = FreeCAD.ParamGet(SETTINGS)
            dock = g.GetString("LegendDock", "top")
            self.dock = dock if dock in ("top", "left", "right", "free") else "top"
            self.vertical = bool(g.GetBool("LegendVertical", False))
            self.fx, self.fy = g.GetFloat("LegendFX", 0.5), g.GetFloat("LegendFY", 0.0)
            self._len = {False: int(g.GetInt("LegendLengthH", 0)), True: int(g.GetInt("LegendLengthV", 0))}
        except Exception:
            pass
        if self.dock in ("left", "right"):
            self.vertical = True
        elif self.dock == "top":
            self.vertical = False

    def _save(self):
        import FreeCAD
        try:
            g = FreeCAD.ParamGet(SETTINGS)
            g.SetString("LegendDock", self.dock)
            g.SetBool("LegendVertical", bool(self.vertical))
            g.SetFloat("LegendFX", float(self.fx))
            g.SetFloat("LegendFY", float(self.fy))
            g.SetInt("LegendLengthH", int(self._len[False]))
            g.SetInt("LegendLengthV", int(self._len[True]))
        except Exception:
            pass

    # ---- geometry
    def _fit_length(self):
        """The bar has to fit inside the 3D view."""
        parent = self.parentWidget()
        room = (parent.height() - 2 * MARGIN - self.pad * 2 - self._title_h() - 24) if self.vertical \
            else (parent.width() - 2 * MARGIN - 2 * self.pad)
        if self.length <= 0:
            self.length = int(max(160, min(420, parent.height() * 0.45))) if self.vertical \
                else int(max(260, min(560, parent.width() * 0.5)))
        self.length = int(max(MIN_LENGTH, min(self.length, room)))

    def _fit_size(self):
        """Size of the whole widget for the direction and length now."""
        self._fit_length()
        if self.vertical:
            self.left_w = self.HANDLE + self.num_w + 4
            w = self.pad + self.left_w + self.BAR_T + 4 + self.num_w + self.pad
            w = max(w, self.title_max + 2 * self.pad)
            h = 2 * self.pad + self._title_h() + 8 + self.length + self.pad
        else:
            w = self.length + 2 * self.pad
            h = 2 * self.pad + self.title_h + self.HANDLE + self.BAR_T + 4 + self.row_h
        self.resize(int(w), int(h))

    def _bar_rect(self):
        if self.vertical:
            return QtCore.QRect(self.pad + self.left_w, self.pad + self._title_h() + 8, self.BAR_T, self.length)
        return QtCore.QRect(self.pad, self.pad + self.title_h + self.HANDLE, self.length, self.BAR_T)

    def _along(self, value):
        """Distance in px from the start of the bar (left end, or bottom end when vertical) to a value."""
        return int(round(max(0.0, min(1.0, value / self.top)) * (self.length - 1)))

    def _point_of(self, value):
        """Where the limit sits on the bar: the middle of the bar's thickness, in widget coordinates."""
        r = self._bar_rect()
        if self.vertical:
            return QtCore.QPoint(r.left(), r.bottom() - self._along(value))
        return QtCore.QPoint(r.left() + self._along(value), r.top())

    def _value_at(self, pos):
        r = self._bar_rect()
        along = (r.bottom() - pos.y()) if self.vertical else (pos.x() - r.left())
        return along / float(max(1, self.length - 1)) * self.top

    def _handle_rect(self):
        p = self._point_of(self.limit)
        if self.vertical:
            return QtCore.QRect(p.x() - self.HANDLE, p.y() - 7, self.HANDLE - 1, 14)
        return QtCore.QRect(p.x() - 7, p.y() - self.HANDLE, 14, self.HANDLE - 1)

    def _grip_rects(self):
        """The two ends of the bar you can drag: (the 0 end, the highest-value end)."""
        r = self._bar_rect()
        n = self.pad + 2                                  # how far the hit area reaches outside the bar
        if self.vertical:
            return (QtCore.QRect(r.left() - 3, r.bottom() - 3, r.width() + 6, n + 3),
                    QtCore.QRect(r.left() - 3, r.top() - n, r.width() + 6, n + 4))
        return (QtCore.QRect(r.left() - n, r.top(), n + 4, r.height() + 3),
                QtCore.QRect(r.right() - 3, r.top(), n + 4, r.height() + 3))

    def place(self):
        """Put the bar where it belongs (docked to an edge, or free); called again when the 3D view is resized."""
        parent = self.parentWidget()
        pw, ph = parent.width(), parent.height()
        self._fit_size()
        w, h = self.width(), self.height()
        x, y = self.fx * pw - w / 2.0, self.fy * ph - h / 2.0
        if self.dock == "top":
            y = MARGIN
        elif self.dock == "left":
            x = MARGIN + self._cover_l
        elif self.dock == "right":
            x = self._right_x()
        self.move(int(max(0, min(pw - w, x))), int(max(0, min(ph - h, y))))
        self.raise_()
        self.update()

    def _right_x(self):
        """x of the bar when it is docked at the right: at the right edge, or left of the task panel."""
        return self.parentWidget().width() - self.width() - MARGIN - self._cover

    def _update_cover_timer(self):
        """The panel check runs only while the bar is docked at the left or right edge (no cost otherwise)."""
        if self.dock in ("left", "right"):
            if not self._cover_timer.isActive():
                self._cover_timer.start(COVER_CHECK_MS)
                self._check_cover()
        else:
            self._cover_timer.stop()
            self._cover = self._cover_l = 0

    def _check_cover(self):
        """Called by the timer: did the task panel (right) or an overlay panel such as the tree (left) appear,
        go away or change width over the 3D view?"""
        if self._mode is not None:            # not while the mouse is dragging the bar
            return
        left, right = side_covers(self.parentWidget())
        if (left, right) != (self._cover_l, self._cover):
            self._cover_l, self._cover = left, right
            if self.dock in ("left", "right"):
                self.place()

    def _keep_inside(self):
        parent = self.parentWidget()
        self.move(int(max(0, min(parent.width() - self.width(), self.x()))),
                  int(max(0, min(parent.height() - self.height(), self.y()))))

    def _remember_center(self):
        parent = self.parentWidget()
        self.fx = (self.x() + self.width() / 2.0) / max(1, parent.width())
        self.fy = (self.y() + self.height() / 2.0) / max(1, parent.height())

    # ---- numbers
    def update_info(self, label, limit, high=None, target=False):
        self.label, self.limit, self.target = label, limit, bool(target)
        # a target sits in the middle of the colors: the bar runs at least to TARGET_TOP x the target
        floor = limit * palettes.TARGET_TOP if self.target else limit
        self.top = max(high if high else limit, floor, 1e-9)
        self.update()

    def set_limit(self, value):
        """While the handle is dragged: only the bar and the handle (the 3D path follows at the end)."""
        self.limit = value
        self.update()

    def _bar_picture(self, dpr):
        """The colors as a picture with exactly one strip per device pixel (kept until something changes)."""
        n, t = int(round(self.length * dpr)), int(round(self.BAR_T * dpr))
        key = (n, t, round(self.limit, 6), round(self.top, 6), self.vertical, dpr, palettes.version, self.target)
        if key != self._bar_key:
            img = QtGui.QImage(t, n, QtGui.QImage.Format_RGB32) if self.vertical \
                else QtGui.QImage(n, t, QtGui.QImage.Format_RGB32)
            q = QtGui.QPainter(img)
            for i in range(n):
                rr, gg, bb = color_for(i / float(max(1, n - 1)) * self.top, self.limit, self.target)
                col = QtGui.QColor.fromRgbF(rr, gg, bb)
                if self.vertical:
                    q.fillRect(0, n - 1 - i, t, 1, col)
                else:
                    q.fillRect(i, 0, 1, t, col)
            q.end()
            img.setDevicePixelRatio(dpr)
            self._bar_key, self._bar_img = key, img
        return self._bar_img

    def changeEvent(self, ev):
        """FreeCAD's theme changed (new style sheet or palette): Auto looks at the 3D background again."""
        if ev.type() in (QtCore.QEvent.StyleChange, QtCore.QEvent.PaletteChange) and _watch is not None:
            _watch.schedule()
        super().changeEvent(ev)

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        c = colors()
        dpr = self.devicePixelRatioF()
        sn = lambda v: round(v * dpr) / dpr                       # a position on the device pixel grid (sharp lines and text)
        px = 1.0 / dpr                                            # one device pixel
        text = QtGui.QColor(c["text"])
        if BAR_BACK_ALPHA:
            back = QtGui.QColor(c["back"])
            back.setAlpha(BAR_BACK_ALPHA)
            p.setRenderHint(QtGui.QPainter.Antialiasing, True)
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(back)
            p.drawRoundedRect(QtCore.QRectF(0, 0, self.width(), self.height()), 6, 6)
        r = self._bar_rect()
        vertical = self.vertical
        fmt, fmu, fmn = (QtGui.QFontMetrics(f) for f in (self.f_title, self.f_unit, self.f_num))

        def label(font, fm, x, y_base, string):
            p.setFont(font)
            p.setPen(text)
            p.drawText(QtCore.QPointF(sn(x), sn(y_base)), string)

        # title: the name, and the unit [in brackets] under it (vertical) or next to it (horizontal)
        name, unit = _title_parts(self.label)
        room = self.width() - 2 * self.pad
        label(self.f_title, fmt, self.pad, self.pad + fmt.ascent(), fmt.elidedText(name, QtCore.Qt.ElideRight, room))
        if vertical:
            label(self.f_unit, fmu, self.pad, self.pad + self.title_h + fmu.ascent(), unit)
        else:
            label(self.f_unit, fmu, self.pad + _text_width(fmt, name) + 6, self.pad + fmt.ascent(), unit)

        # the colors, and a thin sharp outline around them (one device pixel wide)
        p.setRenderHint(QtGui.QPainter.Antialiasing, False)
        img = self._bar_picture(dpr)
        bx, by = sn(r.left()), sn(r.top())
        p.drawImage(QtCore.QPointF(bx, by), img)
        w_log, h_log = img.width() / dpr, img.height() / dpr
        edge = QtGui.QColor(text)
        edge.setAlpha(230)
        pen = QtGui.QPen(edge, px)
        pen.setJoinStyle(QtCore.Qt.MiterJoin)
        p.setPen(pen)
        p.setBrush(QtCore.Qt.NoBrush)
        p.drawRect(QtCore.QRectF(bx - px / 2.0, by - px / 2.0, w_log + px, h_log + px))

        # round numbers with a small tick; a number that would touch the one before is left out
        step = _nice_step(self.top / 5.0)
        last = -10 ** 6
        v = 0.0
        while v <= self.top * 1.0001:
            pt = self._point_of(v)
            string = _number(v)
            tw = _text_width(fmn, string)
            p.setPen(QtGui.QPen(text, px))
            if vertical:
                y = sn(pt.y()) + px / 2.0
                p.drawLine(QtCore.QPointF(sn(r.right() + 1), y), QtCore.QPointF(sn(r.right() + 5), y))
                ty = max(r.top() + fmn.ascent() // 2, min(r.bottom() + fmn.ascent() // 2, pt.y() + fmn.ascent() // 2 - 1))
                if abs(ty - last) >= self.row_h:
                    label(self.f_num, fmn, r.right() + 8, ty, string)
                    last = ty
            else:
                x = sn(pt.x()) + px / 2.0
                p.drawLine(QtCore.QPointF(x, sn(r.bottom() + 1)), QtCore.QPointF(x, sn(r.bottom() + 5)))
                lx = max(r.left(), min(r.right() - tw, pt.x() - tw // 2))
                if lx > last + 6:
                    label(self.f_num, fmn, lx, r.bottom() + 6 + fmn.ascent(), string)
                    last = lx + tw
            v += step

        # the limit: a triangle pointing at the bar, with the number next to it
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        lit = self._mode == "limit"
        hp = self._point_of(self.limit)
        fill = QtGui.QColor(text)
        fill.setAlpha(200 if lit else 0)
        p.setPen(QtGui.QPen(text, 1.4))
        p.setBrush(fill)
        if vertical:
            p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(hp.x() - 12, hp.y() - 6), QtCore.QPointF(hp.x() - 12, hp.y() + 6),
                                           QtCore.QPointF(hp.x() - 1.5, hp.y())]))
        else:
            p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(hp.x() - 6, hp.y() - 12), QtCore.QPointF(hp.x() + 6, hp.y() - 12),
                                           QtCore.QPointF(hp.x(), hp.y() - 1.5)]))
        txt = _number(self.limit)
        tw = _text_width(fmn, txt)
        if vertical:
            label(self.f_num, fmn, max(2, hp.x() - 16 - tw), hp.y() + fmn.ascent() // 2 - 1, txt)
        else:
            lx = hp.x() + 10 if hp.x() + 10 + tw < self.width() - self.pad else hp.x() - 10 - tw
            label(self.f_num, fmn, lx, hp.y() - 3, txt)

        # a handle at both ends while the mouse is over the bar: drag one to make the bar longer or shorter
        if self._hover or self._mode in ("min", "max"):
            cap = QtGui.QColor(text)
            cap.setAlpha(190)
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(cap)
            if vertical:
                p.drawRoundedRect(QtCore.QRectF(r.left() - 3, r.top() - 5, r.width() + 6, 5), 2, 2)
                p.drawRoundedRect(QtCore.QRectF(r.left() - 3, r.bottom(), r.width() + 6, 5), 2, 2)
            else:
                p.drawRoundedRect(QtCore.QRectF(r.left() - 5, r.top() - 3, 5, r.height() + 6), 2, 2)
                p.drawRoundedRect(QtCore.QRectF(r.right(), r.top() - 3, 5, r.height() + 6), 2, 2)
        p.end()

    # ---- the mouse
    @staticmethod
    def _global(ev):
        return ev.globalPosition().toPoint() if hasattr(ev, "globalPosition") else ev.globalPos()

    @staticmethod
    def _local(ev):
        return ev.position().toPoint() if hasattr(ev, "position") else ev.pos()

    def _hit(self, pos):
        lo, hi = self._grip_rects()
        if lo.contains(pos):
            return "min"
        if hi.contains(pos):
            return "max"
        if self._handle_rect().adjusted(-3, -3, 3, 3).contains(pos):
            return "limit"
        return "move"

    def mousePressEvent(self, ev):
        if ev.button() != QtCore.Qt.LeftButton:
            return
        pos = self._local(ev)
        self._mode = self._hit(pos)
        self._cover_l, self._cover = side_covers(self.parentWidget())   # where the free space is now
        self._start = (self._global(ev), self.length, self.pos())
        self._grab = (pos.x() / float(max(1, self.width())), pos.y() / float(max(1, self.height())))
        self.update()

    def mouseMoveEvent(self, ev):
        mode = self._mode
        if mode is None:                                   # no button: show what the mouse would do here
            hit = self._hit(self._local(ev))
            if hit == "move":
                self.setCursor(QtCore.Qt.OpenHandCursor)
            else:
                self.setCursor(QtCore.Qt.SizeVerCursor if self.vertical else QtCore.Qt.SizeHorCursor)
            self.setToolTip({"limit": ("Drag: change the target (above it is fine, not an issue)" if self.target
                                       else "Drag: change the limit (the red end of the bar)"),
                             "min": "Drag: make the bar longer or shorter (the mouse wheel does the same)",
                             "max": "Drag: make the bar longer or shorter (the mouse wheel does the same)",
                             "move": "Drag: move the bar. Near the top it is horizontal, next to the tree "
                                     "or the task panel it is vertical. Double-click: back to the top."}[hit])
            return
        parent = self.parentWidget()
        if mode == "limit":
            value = max(self.top * 0.01, min(self.top, self._value_at(self._local(ev))))
            self.set_limit(value)
            if _on_limit is not None:
                _on_limit(value, False)
        elif mode in ("min", "max"):
            d = self._global(ev) - self._start[0]
            old, start = self._start[1], self._start[2]
            # the end you drag moves, the other end stays: "max" is the right end (or the top end when vertical)
            delta = (-d.y() if mode == "max" else d.y()) if self.vertical else (d.x() if mode == "max" else -d.x())
            self.length = int(old + delta)
            self._fit_size()
            grown = self.length - old
            if mode == "max" and self.vertical:                # the top end moved: the bottom end stays
                self.move(start.x(), int(start.y() - grown))
            elif mode == "min" and not self.vertical:          # the left end moved: the right end stays
                self.move(int(start.x() - grown), start.y())
            else:
                self.move(start)
            if self.dock == "right":
                self.move(self._right_x(), self.y())
            self._keep_inside()
            self.update()
        elif mode == "move":
            self.setCursor(QtCore.Qt.ClosedHandCursor)
            cur = parent.mapFromGlobal(self._global(ev))
            pw, ph = parent.width(), parent.height()
            edges = {"left": cur.x() - self._cover_l, "right": pw - self._cover - cur.x(), "top": cur.y()}
            edge = min(edges, key=edges.get)
            if edges[edge] <= EDGE_ZONE:                   # close to an edge: dock there
                self.dock = edge
                self.vertical = edge != "top"
            else:
                self.dock = "free"
            self._fit_size()
            w, h = self.width(), self.height()
            x, y = cur.x() - self._grab[0] * w, cur.y() - self._grab[1] * h
            if self.dock == "top":
                y = MARGIN
            elif self.dock == "left":
                x = MARGIN + self._cover_l
            elif self.dock == "right":
                x = self._right_x()
            self.move(int(max(0, min(pw - w, x))), int(max(0, min(ph - h, y))))
            self._remember_center()
            self.update()

    def mouseReleaseEvent(self, ev):
        mode, self._mode = self._mode, None
        if mode == "limit":
            if _on_limit is not None:
                _on_limit(self.limit, True)
        elif mode in ("move", "min", "max"):
            self._remember_center()
            self._save()
            self._update_cover_timer()
        self.unsetCursor()
        self.update()

    def enterEvent(self, ev):
        self._hover = True
        self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self._hover = False
        self.update()
        super().leaveEvent(ev)

    def wheelEvent(self, ev):
        """The mouse wheel over the bar makes it longer or shorter around its middle."""
        steps = ev.angleDelta().y() / 120.0
        if steps == 0:
            return
        old = self.length
        self.length = int(round(old * 1.1 ** steps))
        self._fit_size()
        grown = self.length - old
        if self.vertical:
            self.move(self.x(), int(self.y() - grown / 2.0))
        else:
            self.move(int(self.x() - grown / 2.0), self.y())
        if self.dock == "right":
            self.move(self._right_x(), self.y())
        self._keep_inside()
        self._remember_center()
        self._save()
        self.update()
        ev.accept()

    def mouseDoubleClickEvent(self, ev):
        """Back to the top middle."""
        self.dock, self.vertical, self.fx, self.fy = "top", False, 0.5, 0.0
        self._len = {False: 0, True: 0}
        self._save()
        self._update_cover_timer()
        self.place()


class _Anchor(QtCore.QObject):
    """Keeps the legend in the top middle when the 3D view is resized."""

    def eventFilter(self, obj, ev):
        if ev.type() == QtCore.QEvent.Resize and _card is not None:
            _card.place()
        return False


def _find_parent():
    """The widget of the active 3D view. Returns (widget, description)."""
    import FreeCADGui as Gui
    mw = Gui.getMainWindow()
    mdi = mw.findChild(QtWidgets.QMdiArea)
    sub = None
    if mdi is not None:
        # activeSubWindow() is None while FreeCAD's window is not the active one (a click elsewhere while
        # Cammi starts): then the current one, else the first 3D view (the legend was missing)
        sub = mdi.activeSubWindow() or mdi.currentSubWindow()
        if sub is None:
            for w in mdi.subWindowList():
                if w.widget() is not None and "View3D" in w.widget().metaObject().className():
                    sub = w
                    break
    view = sub.widget() if sub is not None else None
    if view is None:
        return None, "no 3D view found"
    if PARENT == "quarter":
        for child in view.findChildren(QtWidgets.QWidget):
            if child.metaObject().className().endswith("QuarterWidget"):
                return child, "QuarterWidget inside the view"
    return view, "the 3D view (%s)" % view.metaObject().className()


_task_views = None      # FreeCAD's task panel widget(s), found once (None = not searched yet)
_overlays = None        # FreeCAD's overlay panels (OVERLAY_CLASS), found once


def _task_cover(view):
    """How many points of the right side of the 3D view the task panel covers (0 = none).
    Only counts while something is open in the task panel (a task dialog), and only when the panel floats
    over the view (overlay mode); a normal panel makes the view smaller."""
    global _task_views
    import FreeCAD
    import FreeCADGui
    try:
        if not FreeCADGui.Control.activeDialog():   # nothing open in the task panel: stay at the edge
            return 0
        if _task_views is None:             # search once: looking through all widgets costs a few ms
            _task_views = [w for w in view.window().findChildren(QtWidgets.QWidget)
                           if w.metaObject().className() == TASK_VIEW_CLASS]
        vr = QtCore.QRect(view.mapToGlobal(QtCore.QPoint(0, 0)), view.size())
        cover = 0
        for w in _task_views:
            if not w.isVisible():
                continue
            r = QtCore.QRect(w.mapToGlobal(QtCore.QPoint(0, 0)), w.size()).intersected(vr)
            if r.width() < 20 or r.height() < 20:
                continue
            if r.center().x() > vr.center().x():            # it covers the right side
                cover = max(cover, vr.right() - r.left() + 1)
        return cover
    except RuntimeError:                    # a remembered panel was deleted: search again next time
        _task_views = None
        return 0
    except Exception:
        return 0


def _left_cover(view):
    """How many points of the left side of the 3D view an overlay panel covers (0 = none): FreeCAD's
    overlay mode, where the tree (and the property view) float over the view instead of beside it."""
    global _overlays
    try:
        if _overlays is None:               # search once: looking through all widgets costs a few ms
            _overlays = [w for w in view.window().findChildren(QtWidgets.QWidget)
                         if w.metaObject().className() == OVERLAY_CLASS]
        vr = QtCore.QRect(view.mapToGlobal(QtCore.QPoint(0, 0)), view.size())
        cover = 0
        for w in _overlays:
            if not w.isVisible():
                continue
            r = QtCore.QRect(w.mapToGlobal(QtCore.QPoint(0, 0)), w.size()).intersected(vr)
            if r.width() < 20 or r.height() < 20:
                continue
            if r.center().x() < vr.center().x():            # it covers the left side
                cover = max(cover, r.right() - vr.left() + 1)
        return cover
    except RuntimeError:                    # a remembered panel was deleted: search again next time
        _overlays = None
        return 0
    except Exception:
        return 0


def side_covers(view):
    """(left, right): how many points of the 3D view are covered at the left (an overlay panel such as the
    tree) and at the right (the task panel). Cards docked at a side keep clear of them."""
    return _left_cover(view), _task_cover(view)


SHOW_RETRIES = 10       # no 3D view found when the panel opens: try again this many times ...
SHOW_RETRY_MS = 300     # ... this far apart
_retries = 0
_wanted = False         # the panel wants a legend bar (False after hide_card: a pending retry does nothing)
_last_info = None       # the legend's last numbers, so a bar placed on a retry shows them at once


def _retries_done():
    global _retries
    _retries = 0


def _retry_show():
    """The timer of a retry: place the bar now, unless the panel was closed meanwhile. show_card() starts with
    hide_card(), which forgets the limit callback: it is kept here."""
    global _on_limit
    if not _wanted or _card is not None:
        return
    callback = _on_limit
    if show_card() is not None:
        _on_limit = callback
        if _last_info is not None:
            _card.update_info(*_last_info)
        _card.place()


def show_card():
    """Put the legend bar in the top middle of the 3D view."""
    global _card, _anchor, _wanted
    import FreeCAD
    hide_card()
    _wanted = True
    set_mode(_mode)                  # Auto looks at the 3D background again
    parent, what = _find_parent()
    if parent is None:
        global _retries
        if _retries < SHOW_RETRIES:              # try again a little later (the window may not be ready yet)
            _retries += 1
            QtCore.QTimer.singleShot(SHOW_RETRY_MS, _retry_show)
        else:
            log.say("Cammi overlay: %s, no legend bar." % what)
        return None
    _retries_done()
    _card = LegendBar(parent)
    _anchor = _Anchor(parent)
    parent.installEventFilter(_anchor)
    _card.show()
    _card.raise_()
    global _watch
    if _watch is None:
        _watch = _ThemeWatch()
    return _card


def update_info(label, limit, over=0, total=0, secs=0.0, high=None, target=False):
    """Show new numbers on the legend (does nothing if there is none). over, total and secs are not shown
    any more (the Issues tab has them); high = the highest value, the right end of the bar; target: the
    line is a target, not a limit (no magenta above it)."""
    global _last_info
    _last_info = (label, limit, high, target)
    if _card is not None:
        _card.update_info(label, limit, high, target)


def set_limit_callback(callback):
    """callback(value, final) is called while the handle is dragged (final=True at the end)."""
    global _on_limit
    _on_limit = callback


def hide_card():
    """Remove the legend bar."""
    global _card, _anchor, _on_limit, _watch, _wanted
    _wanted = False
    if _watch is not None:
        _watch.stop()
        _watch.deleteLater()
        _watch = None
    if _card is not None:
        try:
            _card.parentWidget().removeEventFilter(_anchor)
        except Exception:
            pass
        try:
            _card.hide()
            _card.setParent(None)
            _card.deleteLater()
        except Exception:
            pass
        _card = None
    _anchor = None
    _on_limit = None
