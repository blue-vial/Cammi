# Cammi - ui_legend.py
# A small color legend: the gradient used for the 3D path and the graphs
# (blue = 0, green, red = limit, magenta = above the limit), plus the "over the limit" count.
# draw_color_bar() is shared: the legend in the panel and the card in the 3D view (ui_overlay.py)
# both use it, so they always look the same and a new palette only has to be changed in one place.

from PySide import QtGui, QtWidgets

from cammi.data_builder import color_for


def _text_width(fm, text):
    try:
        return fm.horizontalAdvance(text)
    except AttributeError:
        return fm.width(text)


def draw_color_bar(p, x, y, w, h, limit, text_color, edge_color):
    """Draw the color bar (0..limit over 80% of the width, then the 'over' block) with its
    labels under it. Uses the font that is set on the painter.
    Returns the baseline (y) of the labels, so the caller can continue below."""
    smooth = p.testRenderHint(QtGui.QPainter.Antialiasing)
    p.setRenderHint(QtGui.QPainter.Antialiasing, False)    # smoothing would blend the thin strips with the background
    fm = p.fontMetrics()
    bar_w = int(w * 0.8) - 2
    for i in range(bar_w):
        r, g, b = color_for(i / float(max(1, bar_w - 1)) * limit, limit)
        p.fillRect(x + i, y, 1, h, QtGui.QColor.fromRgbF(r, g, b))
    r, g, b = color_for(limit * 1.5, limit)                # the color above the limit
    p.fillRect(x + bar_w, y, w - bar_w, h, QtGui.QColor.fromRgbF(r, g, b))

    base = y + h + fm.ascent() + 2
    p.setPen(text_color)
    p.drawText(x, base, "0")
    limit_text = "limit %.4g" % limit
    lx = max(x + _text_width(fm, "0") + 8, x + bar_w - _text_width(fm, limit_text))
    p.drawText(lx, base, limit_text)
    ox = max(x + bar_w + 4, x + w - _text_width(fm, "over"))
    p.drawText(ox, base, "over")
    p.setRenderHint(QtGui.QPainter.Antialiasing, smooth)
    return base


class Legend(QtWidgets.QWidget):
    BAR_H = 14

    def __init__(self, parent=None):
        super().__init__(parent)
        self.label = ""
        self.limit = 1.0
        self.over = 0
        self.total = 0
        self.secs = 0.0
        self.setMinimumHeight(86)
        self.setToolTip("Blue = 0, red = the limit, magenta = above the limit")

    def update_info(self, label, limit, over, total, secs):
        self.label, self.limit = label, limit
        self.over, self.total, self.secs = over, total, secs
        self.update()

    def paintEvent(self, ev):
        p = QtGui.QPainter(self)
        w = self.width()
        font = QtGui.QFont(self.font())
        font.setPointSize(8)
        p.setFont(font)
        color = self.palette().color(QtGui.QPalette.WindowText)
        p.setPen(color)
        p.drawText(0, 12, self.label)

        base = draw_color_bar(p, 0, 20, w, self.BAR_H, self.limit, color, color)
        p.setPen(QtGui.QPen(QtGui.QColor("#d00000") if self.over else color, 1))
        p.drawText(0, base + 16, "Over the limit: %d of %d pieces" % (self.over, self.total))
        if self.over:
            p.drawText(0, base + 30, "(%.1f s of cutting)" % self.secs)
        p.end()
