# Cammi - ui_minibar.py
# The mini play bar: a small card at the bottom middle of the 3D view, shown while Cammi is open but its panel
# is hidden (FreeCAD's "Toggle bottom dock panels" button, or the panel's tab behind another tab). Five
# transport buttons, the time, and a thin progress bar (click or drag = go there; ticks = operation starts).
# It drives the same PlaybackControls as the panel, so both always show the same moment.
# Cost: while the panel is visible the bar is hidden and its playback callback returns at once; while it is
# shown, one small widget is repainted per frame.

from PySide import QtCore, QtGui, QtWidgets

from cammi import ui_overlay
from cammi.ui_charts import clock

MARGIN = 14          # distance from the bottom of the 3D view (pixels)
PAD = 8              # inner margin of the card
BTN_W = 28           # width of one transport button
BAR_H = 30           # height of the card
TRACK_W = 220        # width of the progress bar
TRACK_T = 4          # its thickness
BACK_ALPHA = 215     # the card's background strength (0-255)
KINDS = ("start", "prev", "play", "next", "end")
TIPS = {"start": "Go to the start", "prev": "Previous piece of the path", "play": "Play / pause",
        "next": "Next piece of the path", "end": "Go to the end"}


class MiniBar(QtWidgets.QWidget):

    def __init__(self, parent, playback):
        super().__init__(parent)
        self.pb = playback
        self.setAttribute(QtCore.Qt.WA_NoSystemBackground, True)
        self.setMouseTracking(True)
        self._hover = None           # the button kind or "track" under the mouse
        self._drag = False
        self._playing = False
        self.font_ = QtGui.QFont(self.font())
        fm = QtGui.QFontMetrics(self.font_)
        self.time_w = _tw(fm, "%s / %s" % (clock(self.pb.total), clock(self.pb.total)))
        w = PAD + len(KINDS) * BTN_W + PAD + self.time_w + PAD * 2 + TRACK_W + PAD
        self.setFixedSize(w, BAR_H)
        self.pb.on_move.append(self._on_move)
        self.hide()

    # ---- geometry ----
    def _btn_rect(self, k):
        return QtCore.QRectF(PAD + k * BTN_W, 0, BTN_W, BAR_H)

    def _time_x(self):
        return PAD + len(KINDS) * BTN_W + PAD

    def _track_rect(self):
        x = self._time_x() + self.time_w + PAD * 2
        return QtCore.QRectF(x, 0, TRACK_W, BAR_H)          # the whole height is clickable

    def place(self):
        parent = self.parentWidget()
        self.move(int((parent.width() - self.width()) / 2), int(parent.height() - self.height() - MARGIN))
        self.raise_()

    # ---- following the playback ----
    def _on_move(self, t):
        if self.isVisible():
            self._playing = self.pb.timer.isActive()
            self.update()

    def set_shown(self, on):
        if on:
            self._playing = self.pb.timer.isActive()
            self.place()
            self.show()
            self.update()
        else:
            self.hide()

    # ---- drawing ----
    def paintEvent(self, ev):
        c = ui_overlay.colors()
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        back = QtGui.QColor(c["back"])
        back.setAlpha(BACK_ALPHA)
        text = QtGui.QColor(c["text"])
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(back)
        p.drawRoundedRect(QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), BAR_H / 2.0, BAR_H / 2.0)

        for k, kind in enumerate(KINDS):
            r = self._btn_rect(k)
            if self._hover == kind:
                shade = QtGui.QColor(text)
                shade.setAlpha(40)
                p.setBrush(shade)
                p.drawRoundedRect(r.adjusted(1, 4, -1, -4), 4, 4)
            if kind == "play" and self._playing:
                kind = "pause"
            _glyph(p, kind, r.center().x(), r.center().y(), text)

        p.setFont(self.font_)
        fm = QtGui.QFontMetrics(self.font_)
        now, rest = clock(self.pb.t), " / " + clock(self.pb.total)
        y = int(BAR_H / 2 + (fm.ascent() - fm.descent()) / 2)
        x = self._time_x()
        p.setPen(text)
        p.drawText(int(x), y, now)
        dim = QtGui.QColor(text)
        dim.setAlpha(150)
        p.setPen(dim)
        p.drawText(int(x + _tw(fm, now)), y, rest)

        tr = self._track_rect()
        cy = tr.center().y()
        total = self.pb.total if self.pb.total > 0 else 1.0
        track = QtGui.QColor(text)
        track.setAlpha(70 if self._hover == "track" or self._drag else 45)
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QtCore.QRectF(tr.left(), cy - TRACK_T / 2.0, tr.width(), TRACK_T), 2, 2)
        frac = max(0.0, min(1.0, self.pb.t / total))
        p.setBrush(text)
        p.drawRoundedRect(QtCore.QRectF(tr.left(), cy - TRACK_T / 2.0, tr.width() * frac, TRACK_T), 2, 2)
        tick = QtGui.QColor(text)
        tick.setAlpha(120)
        p.setBrush(tick)
        for _name, t0, _t1, _tool in self.pb.op_spans[1:]:        # operation starts (not the first one at 0)
            x = tr.left() + tr.width() * t0 / total
            p.drawRect(QtCore.QRectF(x - 0.5, cy - TRACK_T / 2.0 - 3, 1, TRACK_T + 6))
        p.drawEllipse(QtCore.QPointF(tr.left() + tr.width() * frac, cy), 5, 5)
        p.end()

    # ---- mouse ----
    def _hit(self, pos):
        for k, kind in enumerate(KINDS):
            if self._btn_rect(k).contains(pos):
                return kind
        if self._track_rect().adjusted(-6, 0, 6, 0).contains(pos):
            return "track"
        return None

    def _seek(self, x):
        tr = self._track_rect()
        frac = max(0.0, min(1.0, (x - tr.left()) / tr.width()))
        self.pb.show_at(frac * self.pb.total)

    def mousePressEvent(self, ev):
        if ev.button() != QtCore.Qt.LeftButton:
            return
        pos = QtCore.QPointF(ev.pos())
        hit = self._hit(pos)
        if hit == "track":
            self._drag = True
            self._seek(pos.x())
        elif hit == "start":
            self.pb.show_at(0.0)
        elif hit == "end":
            self.pb.show_at(self.pb.total)
        elif hit == "prev":
            self.pb._on_prev()
        elif hit == "next":
            self.pb._on_next()
        elif hit == "play":
            self.pb._on_play()
        self._playing = self.pb.timer.isActive()
        self.update()

    def mouseMoveEvent(self, ev):
        pos = QtCore.QPointF(ev.pos())
        if self._drag:
            self._seek(pos.x())
            return
        hit = self._hit(pos)
        if hit != self._hover:
            self._hover = hit
            self.setCursor(QtCore.Qt.PointingHandCursor if hit else QtCore.Qt.ArrowCursor)
            self.setToolTip(TIPS.get(hit, "Click or drag to go there" if hit == "track" else ""))
            self.update()

    def mouseReleaseEvent(self, ev):
        if self._drag:
            self._drag = False
            for callback in self.pb.on_pause:      # standing still now: let the stock view draw the exact moment
                callback()
            self.update()

    def leaveEvent(self, ev):
        self._hover = None
        self.update()

    def wheelEvent(self, ev):
        ev.accept()                                # do not zoom the 3D view through the card


def _tw(fm, s):
    try:
        return fm.horizontalAdvance(s)
    except AttributeError:
        return fm.width(s)


def _glyph(p, kind, cx, cy, color):
    """The transport icons, the same shapes as the panel's buttons (ui_playback.IconButton)."""
    p.setPen(QtCore.Qt.NoPen)
    p.setBrush(color)

    def tri(x, direction, size=5.0):
        p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x, cy),
                                       QtCore.QPointF(x - direction * size * 1.4, cy - size),
                                       QtCore.QPointF(x - direction * size * 1.4, cy + size)]))

    def bar(x):
        p.drawRect(QtCore.QRectF(x, cy - 5, 2, 10))

    if kind == "start":
        bar(cx - 6)
        tri(cx - 1, -1)
    elif kind == "end":
        tri(cx + 1, 1)
        bar(cx + 4)
    elif kind == "prev":
        tri(cx - 7, -1)
        tri(cx, -1)
    elif kind == "next":
        tri(cx, 1)
        tri(cx + 7, 1)
    elif kind == "play":
        tri(cx + 4.5, 1, 6.0)
    elif kind == "pause":
        bar(cx - 4)
        bar(cx + 2)


class _Anchor(QtCore.QObject):
    """Keeps the bar at the bottom middle when the 3D view is resized."""

    def __init__(self, bar):
        super().__init__(bar)
        self.bar = bar

    def eventFilter(self, obj, ev):
        if ev.type() == QtCore.QEvent.Resize and self.bar.isVisible():
            self.bar.place()
        return False


_bar = None


def attach(dock, playback):
    """Show the mini bar whenever the panel (dock) is hidden while Cammi is open. Made once per panel."""
    global _bar
    detach()
    parent, _what = ui_overlay._find_parent()
    if parent is None:
        return
    _bar = MiniBar(parent, playback)
    anchor = _Anchor(_bar)
    parent.installEventFilter(anchor)
    _bar._anchor = anchor

    def on_visibility(visible, bar=_bar):
        if bar is _bar and _bar is not None:
            try:
                bar.set_shown(not visible)
            except RuntimeError:                  # the 3D view was closed
                pass

    dock.visibilityChanged.connect(on_visibility)
    _bar.set_shown(not dock.isVisible())


def detach():
    """Remove the mini bar (the panel is closed or rebuilt)."""
    global _bar
    if _bar is None:
        return
    bar, _bar = _bar, None
    try:
        if bar._on_move in bar.pb.on_move:
            bar.pb.on_move.remove(bar._on_move)
        bar.parentWidget().removeEventFilter(bar._anchor)
    except Exception:
        pass
    try:
        bar.hide()
        bar.setParent(None)
        bar.deleteLater()
    except Exception:
        pass
