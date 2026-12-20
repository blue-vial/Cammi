# Cammi - ui_gcode.py
# the G-code tab. It shows the path commands of the job exactly as FreeCAD holds them,
# BEFORE the post processor (so there is no file to open and nothing to match).
#   - Every operation starts with a line like "(Adaptive)". The numbers on the left are the
#     command numbers of that operation, the same "#12" you see in the Issues tab.
#   - While the playback runs, the command the tool is in right now is highlighted (one line).
#   - Click a line (or move with the arrow keys) = the playback jumps to that command.
# The line numbers are NOT the line numbers of the file the post processor writes
# (it adds a header and tool change lines).
# goto(op, command_index) shows one command; the Issues tab uses it for rapid collisions and stretches over the limit.

import bisect
import math

from PySide import QtCore, QtGui, QtWidgets

from cammi import data_builder

HIGHLIGHT_BACK = "#ffe066"
HIGHLIGHT_TEXT = "#000000"


class _Clicks(QtCore.QObject):
    """Tells the page when the user clicked in the text or moved with the arrow keys."""

    KEYS = (QtCore.Qt.Key_Up, QtCore.Qt.Key_Down, QtCore.Qt.Key_PageUp,
            QtCore.Qt.Key_PageDown, QtCore.Qt.Key_Home, QtCore.Qt.Key_End)

    def __init__(self, page):
        super().__init__(page)
        self.page = page

    def eventFilter(self, obj, ev):
        kind = ev.type()
        if kind == QtCore.QEvent.MouseButtonRelease or (
                kind == QtCore.QEvent.KeyRelease and ev.key() in self.KEYS):
            QtCore.QTimer.singleShot(0, self.page._picked)      # after Qt has moved the cursor
        return False


class GcodePage(QtWidgets.QWidget):
    def __init__(self, data, playback, parent=None):
        super().__init__(parent)
        self.records = data.records
        self.playback = playback
        self.starts, self.ends, self.total = data_builder.timeline(self.records)
        self.line_of = {}          # (operation, command index) -> line number (0 = first line of the text)
        self.key_of = {}           # line number -> (operation, command index)
        self.moment_index = {}     # operation -> ([last command of each piece], [piece numbers])
        self._shown = None         # the line that is highlighted now
        self._quiet = False        # True while we move the text cursor ourselves
        self.n_commands = 0
        self.current_line = None   # the command that is "now": line number in the text,
        self.current_key = None    #   (operation, command index),
        self.note = ""             #   and a short text such as "Rapid collision: "
        self.on_current = []       # functions called when it changed (the card in the 3D view)

        text_lines = []
        for op, cmds in data.commands.items():
            text_lines.append("(%s)" % op)
            for i, cmd in enumerate(cmds):
                self.line_of[(op, i)] = len(text_lines)
                self.key_of[len(text_lines)] = (op, i)
                text_lines.append("%6d  %s" % (i + 1, data_builder.command_text(cmd)))
            self.n_commands += len(cmds)
        self.lines = text_lines
        for k, r in enumerate(self.records):
            d = self.moment_index.setdefault(r.op, ([], []))
            d[0].append(r.cmd_last)
            d[1].append(k)

        self.head = QtWidgets.QLabel(
            "<b>%d path commands</b> in %d operations.<br>"
            "As FreeCAD holds them, before the post processor: the line numbers are not those "
            "of the file for the machine." % (self.n_commands, len(data.commands)))
        self.head.setWordWrap(True)
        self.edit = QtWidgets.QPlainTextEdit()
        self.edit.setReadOnly(True)
        self.edit.setLineWrapMode(QtWidgets.QPlainTextEdit.NoWrap)
        self.edit.setTextInteractionFlags(           # the arrow keys move the cursor too
            QtCore.Qt.TextSelectableByMouse | QtCore.Qt.TextSelectableByKeyboard)
        try:
            self.edit.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        except Exception:
            self.edit.setFont(QtGui.QFont("Consolas"))
        self.edit.setToolTip("Click a command: the playback jumps there.")
        self.edit.setPlainText("\n".join(text_lines))
        self.foot = QtWidgets.QLabel("")
        self.foot.setWordWrap(True)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addWidget(self.head)
        layout.addWidget(self.edit, 1)
        layout.addWidget(self.foot)

        if self.records:                             # the command the tool is in at the start, for the card
            self._follow(self.playback.index_at(self.playback.t), self.playback.t)

        self._clicks = _Clicks(self)
        self.edit.viewport().installEventFilter(self._clicks)
        self.edit.installEventFilter(self._clicks)

    # ---- the playback moved: remember the command the tool is in, highlight it if the tab is shown ----
    def on_move(self, t):
        self._follow(self.playback.index_at(t), t)

    def showEvent(self, ev):
        super().showEvent(ev)
        self._shown = None
        self._show_current(center=False)

    def _command_at(self, i, t):
        """The path command (number, 0 = first) the tool is in at time t, inside piece number i."""
        r = self.records[i]
        segs = getattr(r, "seg_cmds", None)
        if not segs or len(segs) != len(r.points) - 1:
            return r.cmd_first
        frac = (t - self.starts[i]) / r.time_min if r.time_min > 0 else 0.0
        lens = [math.dist(a, b) for a, b in zip(r.points[:-1], r.points[1:])]
        target = max(0.0, min(1.0, frac)) * sum(lens)
        for cmd, length in zip(segs, lens):
            if target <= length:
                return cmd
            target -= length
        return segs[-1]

    def _follow(self, i, t=None):
        t = self.playback.t if t is None else t
        r = self.records[i]
        cmd = self._command_at(i, t)
        line = self.line_of.get((r.op, cmd))
        if line is not None and line != self.current_line:
            self._set_current(r.op, cmd, line, "", center=False)

    def goto(self, op, command_index, why=""):
        """Show one path command (for example the one of a rapid collision). Returns False if it is not here."""
        line = self.line_of.get((op, command_index))
        if line is None:
            return False
        self._set_current(op, command_index, line, why, center=True)
        return True

    def _set_current(self, op, cmd, line, note, center):
        """The command that is 'now': remember it, show it in the tab, tell the card in the 3D view."""
        self.current_line, self.current_key, self.note = line, (op, cmd), note
        self.foot.setText("%s%s, command #%d." % (note, op, cmd + 1))
        self._shown = None
        if self.isVisible():
            self._show_current(center)
        for callback in self.on_current:
            callback()

    def _show_current(self, center):
        if self.current_line is not None and self.current_line != self._shown:
            self._shown = self.current_line
            self._highlight(self.current_line, self.current_line, center=center)

    def _highlight(self, first, last, center):
        doc = self.edit.document()
        b0, b1 = doc.findBlockByNumber(first), doc.findBlockByNumber(last)
        if not b0.isValid() or not b1.isValid():
            return
        cursor = QtGui.QTextCursor(b0)
        cursor.setPosition(b1.position() + max(0, b1.length() - 1), QtGui.QTextCursor.KeepAnchor)
        fmt = QtGui.QTextCharFormat()
        fmt.setBackground(QtGui.QColor(HIGHLIGHT_BACK))
        fmt.setForeground(QtGui.QColor(HIGHLIGHT_TEXT))
        sel = QtWidgets.QTextEdit.ExtraSelection()
        sel.cursor = cursor
        sel.format = fmt
        self._quiet = True
        try:
            self.edit.setExtraSelections([sel])
            self.edit.setTextCursor(QtGui.QTextCursor(b0))
            if center:
                self.edit.centerCursor()
            else:
                self.edit.ensureCursorVisible()
        finally:
            self._quiet = False

    # ---- the user clicked a line: jump to that moment ----
    def _moment(self, op, command_index):
        """The playback time (minutes) when a path command starts."""
        d = self.moment_index.get(op)
        if not d:
            return None
        k = bisect.bisect_left(d[0], command_index)
        if k >= len(d[1]):
            return self.ends[d[1][-1]]               # after the last cutting piece of the operation
        return self.starts[d[1][k]]

    def _picked(self):
        if self._quiet:
            return
        cursor = self.edit.textCursor()
        if cursor.hasSelection():                    # selecting text to copy it: do not jump
            return
        line = cursor.blockNumber()
        key = self.key_of.get(line)
        if key is None:
            self.foot.setText("This line is not a path command.")
            return
        t = self._moment(*key)
        if t is None:
            self.foot.setText("%s: this operation is not simulated." % key[0])
            return
        self.playback.show_at(t)                     # on_move then finds the command under the tool
        self._set_current(key[0], key[1], line, "", center=False)       # but we show the one that was clicked
