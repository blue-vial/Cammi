# Cammi - ui_hints.py
# A small strip with mouse icons and short text: what the mouse buttons do at the spot where the
# mouse is (like the footer in Blender). It sits at the right end of the playback row, close to
# FreeCAD's navigation style button. The icons are drawn here, so they follow the theme.
# Look (after OpenTheme / FreeCAD's navigation icons): a slim pill outline, no divider lines, the used
# button filled with the theme's highlight color, a "2" for double-click, modifier keys as key caps.
# Only repaints when the mouse moves to another kind of spot: costs nothing while playing.

from PySide import QtCore, QtGui, QtWidgets

# Each hint: (what to draw, text). What to draw: mouse parts "left", "right", "wheel", "double"
# (double-click), and any other word is a key cap drawn before the mouse (e.g. "Shift").
HINTS = {
    "plot": [(("left",), "Jump"), (("wheel",), "Zoom"), (("Shift", "wheel"), "Pan"),
             (("right",), "Menu"), (("left", "double"), "Show all")],
    "limit": [(("left",), "Drag: change limit"), (("left", "double"), "Type a value")],
    "cursor": [(("left",), "Drag: move in time")],
    "opname": [(("left",), "Zoom to this operation, go to its start")],
    "name": [(("left",), "Color the 3D path")],
    "arrow": [(("left",), "Choose graph")],
}
MOUSE_PARTS = ("left", "right", "wheel", "double")

ICON_W, ICON_H = 10, 14       # mouse icon size (pixels); shape after FreeCAD's TinkerCAD navigation icon
CORNER = 4.5                  # corner radius of the mouse body (pixels)
SPLIT = 0.42                  # the buttons end at this part of the height
OUTLINE_ALPHA = 150           # mouse outline strength (0-255), lower = fainter
LIT_ALPHA = 190               # the used button: white (dark theme) / black (light theme) at this strength
TEXT_ALPHA = 255              # hint text strength (0-255); the text color itself is the graphs' SUBTEXT
GAP_ICON_TEXT = 4             # icon to its text
GAP_HINTS = 12                # between two hints
KEY_PAD = 4                   # key cap: space left and right of its word


class MouseHints(QtWidgets.QWidget):

    def __init__(self, parent=None):
        super().__init__(parent)
        self.key = "plot"
        self.setMinimumHeight(ICON_H + 6)
        self.setToolTip("What the mouse buttons do here")
        self._update_width()

    def set_context(self, key):
        if key != self.key and key in HINTS:
            self.key = key
            self.update()

    def changeEvent(self, ev):
        if ev.type() in (QtCore.QEvent.FontChange, QtCore.QEvent.StyleChange):
            self._update_width()
        if ev.type() in (QtCore.QEvent.PaletteChange, QtCore.QEvent.StyleChange):
            self.update()               # the theme changed: the graphs pick light/dark, follow them
        super().changeEvent(ev)

    # ---- sizes ----
    def _font(self):
        f = QtGui.QFont(self.font())
        f.setPointSizeF(max(7.0, f.pointSizeF() - 1))
        return f

    def _small_font(self):
        f = QtGui.QFont(self.font())
        f.setPointSizeF(max(6.0, f.pointSizeF() - 2.5))
        return f

    @staticmethod
    def _tw(fm, text):
        try:
            return fm.horizontalAdvance(text)
        except AttributeError:
            return fm.width(text)

    def _hint_width(self, parts, text, fm, sfm):
        w = 0
        for word in parts:
            if word not in MOUSE_PARTS:
                w += self._tw(sfm, word) + 2 * KEY_PAD + 3
        w += ICON_W
        if "double" in parts:
            w += self._tw(sfm, "2") + 1
        return w + GAP_ICON_TEXT + self._tw(fm, text)

    def _update_width(self):
        """Wide enough for the longest set of hints, so the row does not jump around."""
        fm, sfm = QtGui.QFontMetrics(self._font()), QtGui.QFontMetrics(self._small_font())
        widest = 0
        for items in HINTS.values():
            w = sum(self._hint_width(parts, text, fm, sfm) for parts, text in items)
            widest = max(widest, w + GAP_HINTS * (len(items) - 1))
        self.setFixedWidth(widest + 6)

    # ---- drawing ----
    def _colors(self):
        """The graphs' own colors (ui_charts: light or dark theme, already worked out for FreeCAD's style
        sheet themes, whose palette is not reliable) and the blue of the graph that colors the 3D path."""
        from cammi import ui_charts
        text = QtGui.QColor(ui_charts.SUBTEXT)
        line = QtGui.QColor(ui_charts.GLYPH)
        line.setAlpha(OUTLINE_ALPHA)
        text.setAlpha(TEXT_ALPHA)
        lit = QtGui.QColor(ui_charts.INK)        # greyscale accent: white on dark, black on light ...
        lit.setAlpha(LIT_ALPHA)                  # ... softened, so it does not draw the eye
        return text, line, lit

    def _draw_mouse(self, p, x, y, parts, line, lit):
        """Rounded rectangle body, a short line at the top between the two buttons (like FreeCAD's TinkerCAD
        navigation icon). The used button is filled; the wheel is a small bar over that line."""
        w, h = float(ICON_W), float(ICON_H)
        body = QtCore.QRectF(x + 0.5, y + 0.5, w - 1.0, h - 1.0)
        outline = QtGui.QPainterPath()
        outline.addRoundedRect(body, CORNER, CORNER)
        top = body.top() + body.height() * SPLIT          # where the buttons end
        mid = body.center().x()
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(lit)
        for side in ("left", "right"):
            if side in parts:
                if side == "left":
                    box = QtCore.QRectF(body.left(), body.top(), mid - 0.5 - body.left(), top - body.top())
                else:
                    box = QtCore.QRectF(mid + 0.5, body.top(), body.right() - mid - 0.5, top - body.top())
                clip = QtGui.QPainterPath()
                clip.addRect(box)
                p.drawPath(outline.intersected(clip))
        # outline and the short line between the buttons
        p.setBrush(QtCore.Qt.NoBrush)
        p.setPen(QtGui.QPen(line, 1.0))
        p.drawPath(outline)
        p.drawLine(QtCore.QPointF(mid, body.top()), QtCore.QPointF(mid, top))
        if "wheel" in parts:
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(lit)
            p.drawRoundedRect(QtCore.QRectF(mid - 1.3, body.top() + 1.8, 2.6, top - body.top() - 2.6), 1.3, 1.3)

    def _draw_key(self, p, x, word, sfm, line, text):
        """A key cap with a word on it (Shift, Ctrl). Returns its width."""
        kw = self._tw(sfm, word) + 2 * KEY_PAD
        kh = sfm.height() + 2
        ky = (self.height() - kh) / 2.0
        p.setBrush(QtCore.Qt.NoBrush)
        p.setPen(QtGui.QPen(line, 1.0))
        p.drawRoundedRect(QtCore.QRectF(x + 0.5, ky + 0.5, kw - 1, kh - 1), 3, 3)
        p.setFont(self._small_font())
        p.setPen(text)
        p.drawText(QtCore.QRectF(x, ky, kw, kh), QtCore.Qt.AlignCenter, word)
        return kw

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        font, small = self._font(), self._small_font()
        fm, sfm = QtGui.QFontMetrics(font), QtGui.QFontMetrics(small)
        text, line, lit = self._colors()
        y = (self.height() - ICON_H) // 2
        base = int((self.height() + fm.ascent() - fm.descent()) / 2)    # text baseline, centered
        x = 2.0
        for parts, label in HINTS.get(self.key, []):
            for word in parts:
                if word not in MOUSE_PARTS:
                    x += self._draw_key(p, x, word, sfm, line, text) + 3
            self._draw_mouse(p, x, y, parts, line, lit)
            x += ICON_W
            if "double" in parts:            # a small "2" at the top right of the mouse
                p.setFont(small)
                p.setPen(lit)
                p.drawText(QtCore.QPointF(x + 1, y + sfm.ascent() - 1), "2")
                x += self._tw(sfm, "2") + 1
            x += GAP_ICON_TEXT
            p.setFont(font)
            p.setPen(text)
            p.drawText(QtCore.QPointF(x, base), label)
            x += self._tw(fm, label) + GAP_HINTS
        p.end()
