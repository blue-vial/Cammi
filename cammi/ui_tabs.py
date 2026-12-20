# Cammi - ui_tabs.py
# the tabs on the right side of the panel: Issues, Time, G-code, View, Settings.
#  - Issues:   violations, rapid / holder collisions, too deep cuts (ui_issues.py)
#  - Time:     the cycle time, per operation (ui_time.py)
#  - G-code:   the path commands of the job, linked with the playback (ui_gcode.py)
#  - View:     what is shown in the 3D view: colored path, trail, rapid moves, stock view, tool display.
#  - Settings: the colors (palette), the legend style, the tool change time
# Playback and graphs stay visible all the time, next to the tabs.

from PySide import QtCore, QtGui, QtWidgets

from cammi.ui_stock import STOCK_COLOR_STRENGTH
from cammi import colors, data_builder, ui_overlay, views_3d
from cammi.views_3d import MARKER_MODES

TABS_WIDTH = 300          # start width; the divider next to the tabs can be dragged
TABS_MIN_WIDTH = 180
VIEW_TAB = 4              # the View tab is the fifth tab (Issues, Time, Feeds, G-code, View, Settings)


def _page(*widgets):
    """A tab page: the given widgets from the top, free space below. The page sits in a scroll area,
    so a tall page (View) does not set the minimum height of the whole Cammi panel: when the panel is
    lower than the page, a scroll bar shows."""
    page = QtWidgets.QWidget()
    layout = QtWidgets.QVBoxLayout(page)
    layout.setContentsMargins(8, 8, 8, 8)
    for w in widgets:
        layout.addWidget(w)
    layout.addStretch(1)
    scroll = QtWidgets.QScrollArea()
    scroll.setWidget(page)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
    scroll.viewport().setAutoFillBackground(False)     # keep the background of the tab page
    page.setAutoFillBackground(False)
    fit_scroll_width(scroll, page)
    return scroll


def fit_scroll_width(scroll, page):
    """The scroll area is never narrower than its page plus the vertical scroll bar: otherwise the page
    is cut off at the right when the tabs side is dragged narrow, and the scroll bar with it."""
    bar = scroll.style().pixelMetric(QtWidgets.QStyle.PM_ScrollBarExtent)
    scroll.setMinimumWidth(max(page.minimumSizeHint().width(), page.minimumWidth()) + bar)


GROUP_GAP = 12            # View tab: space above a group header
HEADER_GAP = 4            # header to its first row
HEADER_ALPHA = 150        # the header text strength, as in the data column
FIELD_TEXT = "8888.8 mm"  # Behind / Ahead: the fields are this wide (plus their arrows)



def _compare_key():
    """The colors of "Compare with part" as a short key (rich text)."""
    from cammi import part_compare as pcm

    def sq(rgb):
        return "<span style='color:#%02x%02x%02x'>&#9632;</span>" % tuple(int(round(v * 255)) for v in rgb)
    return ("%s gouge &nbsp;%s uncut &nbsp;%s within 0.05 mm &nbsp;%s thread &nbsp;%s edge break"
            % (sq(pcm.GOUGE_DARK), sq(pcm.UNCUT_DARK), sq(pcm.COLOR_OK), sq(pcm.COLOR_THREAD), sq(pcm.COLOR_EDGE)))

class _Header(QtWidgets.QWidget):
    """A group header in the style of the data column: the interface font, dimmed (like FreeCAD's own
    column headers). The color is read when painted, so it follows FreeCAD's theme."""

    def __init__(self, text, parent=None):
        super().__init__(parent)
        self.text = text
        self.setFixedHeight(QtGui.QFontMetrics(self._font()).height())

    def _font(self):
        return QtGui.QFont(self.font())

    def paintEvent(self, ev):
        from cammi import ui_charts
        p = QtGui.QPainter(self)
        f = self._font()
        p.setFont(f)
        c = QtGui.QColor(ui_charts.SUBTEXT)
        c.setAlpha(HEADER_ALPHA)
        p.setPen(c)
        p.drawText(0, QtGui.QFontMetrics(f).ascent(), self.text)
        p.end()


def _row(*items, indent=False):
    """Widgets side by side in one row (a number = a fixed gap of that many pixels, 0 = the free space).
    indent: in line with the text of a
    check box above (under its switch)."""
    box = QtWidgets.QWidget()
    lay = QtWidgets.QHBoxLayout(box)
    left = 0
    if indent:
        st = box.style()
        left = (st.pixelMetric(QtWidgets.QStyle.PM_IndicatorWidth)
                + st.pixelMetric(QtWidgets.QStyle.PM_CheckBoxLabelSpacing))
    lay.setContentsMargins(left, 0, 0, 0)
    for it in items:
        if isinstance(it, int):
            if it:
                lay.addSpacing(it)
            else:
                lay.addStretch(1)
        elif isinstance(it, str):
            lay.addWidget(QtWidgets.QLabel(it))
        else:
            lay.addWidget(it)
    return box


def _groups(*groups):
    """The View page: groups of (header, [widgets]) with a header each, in the data column's rhythm."""
    body = QtWidgets.QWidget()
    lay = QtWidgets.QVBoxLayout(body)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    for i, (title, widgets) in enumerate(groups):
        if i:
            lay.addSpacing(GROUP_GAP - lay.spacing())
        lay.addWidget(_Header(title))
        lay.addSpacing(HEADER_GAP - lay.spacing() if HEADER_GAP > lay.spacing() else 0)
        for w in widgets:
            lay.addWidget(w)
    return body


def _note(text):
    label = QtWidgets.QLabel(text)
    label.setWordWrap(True)
    return label


PREVIEW_W, PREVIEW_H = 72, 12   # the color strip next to each palette name (logical pixels)


def _palette_icon(name):
    """A small strip of the palette's colors: 0 to the limit, then a short end for over the limit (as
    colors.preview), a thin dark mark at the limit when the palette has no jump there, a thin outline.
    Drawn once, when the chooser is made."""
    screen = QtWidgets.QApplication.primaryScreen()
    dpr = screen.devicePixelRatio() if screen is not None else 1.0
    w, h = int(round(PREVIEW_W * dpr)), int(round(PREVIEW_H * dpr))
    rgb = colors.preview(name, w)
    img = QtGui.QImage(w, h, QtGui.QImage.Format_ARGB32)
    img.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(img)
    try:
        for x in range(w):
            r, g, b = rgb[x]
            p.fillRect(x, 0, 1, h, QtGui.QColor.fromRgbF(float(r), float(g), float(b)))
        if not colors.jumps_at_limit(name):         # no jump to show the limit (Storm): a thin dark mark
            mark = int(round((w - 1) * colors.PREVIEW_LIMIT))         # the limit (as in colors.preview)
            p.fillRect(mark, 0, max(1, int(round(dpr))), h, QtGui.QColor(0, 0, 0, 170))
        p.setPen(QtGui.QColor(0, 0, 0, 90))
        p.drawRect(0, 0, w - 1, h - 1)
    finally:
        p.end()
    img.setDevicePixelRatio(dpr)
    pix = QtGui.QPixmap.fromImage(img)
    icon = QtGui.QIcon()
    for mode in (QtGui.QIcon.Normal, QtGui.QIcon.Active, QtGui.QIcon.Selected):   # the same strip when the
        icon.addPixmap(pix, mode)                                                 # row is hovered or picked
    return icon


class _PaletteRows(QtWidgets.QStyledItemDelegate):
    """The rows of the open palette list: the style draws the row (hover, selection), Cammi draws the strip
    at full size and the name after it. FreeCAD's themes force a small icon size in such lists."""
    PAD, GAP = 8, 10

    def paint(self, painter, option, index):
        opt = QtWidgets.QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        opt.text = ""
        opt.icon = QtGui.QIcon()
        opt.features &= ~QtWidgets.QStyleOptionViewItem.HasDecoration
        widget = option.widget
        style = widget.style() if widget is not None else QtWidgets.QApplication.style()
        style.drawControl(QtWidgets.QStyle.CE_ItemViewItem, opt, painter, widget)     # background only
        r = option.rect
        icon = index.data(QtCore.Qt.DecorationRole)
        x = r.left() + self.PAD
        if isinstance(icon, QtGui.QIcon) and not icon.isNull():
            pix = icon.pixmap(PREVIEW_W, PREVIEW_H)
            painter.drawPixmap(x, r.top() + (r.height() - PREVIEW_H) // 2, PREVIEW_W, PREVIEW_H, pix)
        x += PREVIEW_W + self.GAP
        painter.save()
        painter.setFont(opt.font)
        painter.setPen(opt.palette.color(QtGui.QPalette.Text))
        painter.drawText(QtCore.QRect(x, r.top(), r.right() - x, r.height()),
                         int(QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft), text)
        painter.restore()

    def sizeHint(self, option, index):
        base = super().sizeHint(option, index)
        fm = QtGui.QFontMetrics(option.font)
        text_w = fm.horizontalAdvance(str(index.data(QtCore.Qt.DisplayRole) or ""))
        return QtCore.QSize(self.PAD + PREVIEW_W + self.GAP + text_w + 2 * self.PAD,
                            max(base.height(), PREVIEW_H + 12))


SAVED_NAMES = {"chipthick": "chip thickness", "chipload": "chip load", "feed": "feed", "torque": "torque",
               "force": "cutting force"}


class SavedLimits(QtWidgets.QWidget):
    """Settings tab, "Saved limits": every limit saved with "Save for this tool and
    material" in a graph menu, one line each with an x to delete it, and "Delete all". The group header and
    this list hide while nothing is saved: the first view stays as it was. Rebuilt only when a limit is
    saved or deleted (limits.on_saved), nothing while playing."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.header = None                   # the group's header, hidden with the list
        self._lay = QtWidgets.QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(2)
        from cammi import limits
        limits.on_saved.append(self.rebuild)
        self.destroyed.connect(lambda *_: limits.on_saved.remove(self.rebuild)
                               if self.rebuild in limits.on_saved else None)
        self.rebuild()

    def rebuild(self):
        from cammi import limits
        while self._lay.count():
            item = self._lay.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        rows = limits.all_saved()
        for d in rows:
            line = QtWidgets.QWidget()
            h = QtWidgets.QHBoxLayout(line)
            h.setContentsMargins(0, 0, 0, 0)
            text = QtWidgets.QLabel("%s: <b>%.4g</b><br><span style='color:gray'>%s, %s</span>"
                                    % (SAVED_NAMES.get(d["metric"], d["metric"]).capitalize(), d["value"],
                                       d["tool"], d["material"]))
            text.setWordWrap(True)
            text.setToolTip("%s, %g mm, %g flutes, in %s" % (d["tool"], d["diameter"], d["flutes"], d["material"]))
            x = QtWidgets.QToolButton()
            x.setText("\u2715")
            x.setAutoRaise(True)
            x.setToolTip("Delete: this tool goes back to Cammi's estimate")
            x.clicked.connect(lambda _=False, k=d["key"]: limits.delete_saved([k]))
            h.addWidget(text, 1)
            h.addWidget(x, 0, QtCore.Qt.AlignTop)
            self._lay.addWidget(line)
        if len(rows) > 1:
            all_btn = QtWidgets.QPushButton("Delete all")
            all_btn.clicked.connect(self._delete_all)
            self._lay.addWidget(all_btn, 0, QtCore.Qt.AlignLeft)
        self.setVisible(bool(rows))
        if self.header is not None:
            self.header.setVisible(bool(rows))

    def _delete_all(self):
        from cammi import limits
        if QtWidgets.QMessageBox.question(self, "Cammi", "Delete all saved limits? The tools go back to "
                                          "Cammi's estimates.") == QtWidgets.QMessageBox.Yes:
            limits.delete_saved(None)


class SideTabs(QtWidgets.QTabWidget):
    def __init__(self, path_view, issues=None, rapid_view=None, marker_view=None, stock=None,
                 gcode=None, trail=None, time_page=None, feeds_page=None, parent=None):
        super().__init__(parent)
        self.path_view = path_view
        self.stock = stock
        self.marker_view = marker_view
        self.rapid_view = rapid_view
        self.issues = issues
        self.gcode = gcode
        self.trail = trail
        self.feeds_page = feeds_page
        self.setMinimumWidth(TABS_MIN_WIDTH)
        self.tabBar().setElideMode(QtCore.Qt.ElideNone)   # whole tab names; arrows when the side is narrow

        self.show_path = QtWidgets.QCheckBox("Show colored path")
        self.show_path.setChecked(True)
        self.show_path.setToolTip("Show or hide the colored toolpath in the 3D view")
        self.show_path.toggled.connect(self._on_show_path)

        self.only_op = QtWidgets.QCheckBox("Current operation only")
        self.only_op.setToolTip("Show only the path of the operation the playback is in; the other "
                                "operations are hidden. It follows the playback into the next operation. "
                                "Choose an operation with the menu or the < > arrows in the data column. "
                                "The colors do not change: they still follow the limit.")
        self.on_only_op = []          # called with True / False (the panel connects it to the playback)
        self.only_op.toggled.connect(lambda on: [cb(on) for cb in self.on_only_op])

        self.show_rapids = QtWidgets.QCheckBox("Show rapid moves")
        self.show_rapids.setChecked(False)
        self.show_rapids.setToolTip("Thin red lines for all rapid moves. The rapid collisions (rapid moves "
                                    "that would cut material) are always shown, thick and orange.")
        self.show_rapids.toggled.connect(self._on_show_rapids)

        self.show_trail = QtWidgets.QCheckBox("Trail only")
        self.show_trail.setToolTip("Hide the rest of the path: show only a short stretch of toolpath behind "
                                   "and ahead of the tool, "
                                   "in the same operation. FreeCAD's own operation paths and the "
                                   "colored path are hidden meanwhile.")
        self.show_trail.setEnabled(trail is not None)
        self.show_trail.toggled.connect(self._on_show_trail)
        self.trail_before = QtWidgets.QDoubleSpinBox()
        self.trail_after = QtWidgets.QDoubleSpinBox()
        for box, value, tip in ((self.trail_before, views_3d.TRAIL_BEFORE_MM, "Path length shown behind the tool"),
                                (self.trail_after, views_3d.TRAIL_AFTER_MM, "Path length shown ahead of the tool (paler)")):
            box.setDecimals(1)
            box.setRange(0.0, 100000.0)
            box.setSingleStep(1.0)
            box.setSuffix(" mm")
            box.setValue(value)
            box.setToolTip(tip)
            box.setEnabled(False)
            box.valueChanged.connect(self._on_trail_range)
            fm = QtGui.QFontMetrics(box.font())
            box.setFixedWidth(fm.boundingRect(FIELD_TEXT).width() + 32)     # + the arrows
        trail_box = _row("Behind", self.trail_before, 12, "Ahead", self.trail_after, 0, indent=True)
        self.trail_status = _note("")
        self.trail_status.hide()

        self.show_stock = QtWidgets.QCheckBox("Show cut material")
        self.show_stock.setToolTip("The stock as a surface, cut away to the moment of the playback "
                                   "and colored like the path. FreeCAD's own stock, model and "
                                   "operation paths are hidden meanwhile.")
        self.show_stock.setEnabled(stock is not None)
        self.show_stock.toggled.connect(self._on_show_stock)
        self.strength = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.strength.setRange(0, 100)
        self.strength.setValue(int(round(STOCK_COLOR_STRENGTH * 100)))
        self.strength.setToolTip("How colorful the cut stock is. 100% = full color, lower = calmer, "
                                 "so the path stands out. The path colors do not change.")
        self.strength_label = QtWidgets.QLabel("%d%%" % self.strength.value())
        self.strength_label.setMinimumWidth(36)
        self.strength_timer = QtCore.QTimer(self)
        self.strength_timer.setSingleShot(True)
        self.strength_timer.timeout.connect(self._apply_strength)
        self.strength.valueChanged.connect(self._on_strength)
        strength_box = _row("Color strength", self.strength, self.strength_label, indent=True)
        strength_box.layout().setStretch(1, 1)
        self.strength_box = strength_box
        strength_box.setEnabled(False)                  # only with the stock view on
        # the stock's colors: like the path, or compared with the part
        self.stock_colors = QtWidgets.QComboBox()
        self.stock_colors.addItems(["Like the path", "Compare with part"])
        self.stock_colors.setToolTip(
            "Like the path: each spot in the color of the piece of path that cut it last.\n"
            "Compare with part: the stock against the job's model, at the moment of the playback: red = cut into "
            "the part (a gouge), blue = material still on it (both darker the further off, full at 1 mm), "
            "green = within 0.05 mm (next to walls the part is read within 0.02 mm of each 0.1 mm spot, so a wall cut "
            "about 0.03 mm or more too far shows), purple = cut by a thread mill (the model has no thread), amber = a chamfer / "
            "deburr (an edge break the model does not have), grey = outside the part's outline (not compared). "
            "Outside the part's outline nothing is compared, so an outer wall left too thick does not show. "
            "Before the end of the job most of the part is still blue.")
        self.stock_colors.currentIndexChanged.connect(self._on_stock_colors)
        colors_box = _row("Colors", self.stock_colors, indent=True)
        colors_box.layout().setStretch(1, 1)
        self.colors_box = colors_box
        colors_box.setEnabled(False)                    # only with the stock view on
        self.compare_key = _note(_compare_key())
        self.compare_key.hide()
        self.stock_status = _note("")
        self.stock_status.hide()

        self.on_palette = []         # called after another palette was chosen (the graphs recolor everything)
        self.palette = QtWidgets.QComboBox()
        self.palette.setIconSize(QtCore.QSize(PREVIEW_W, PREVIEW_H))
        self._palette_rows = _PaletteRows(self.palette)     # the open list: strips at full size
        self.palette.setItemDelegate(self._palette_rows)
        for pal_name in colors.NAMES:
            self.palette.addItem(_palette_icon(pal_name), pal_name)     # a strip of its colors before the name
        self.palette.setCurrentIndex(colors.NAMES.index(colors.name()))
        self.palette.setToolTip("The colors of the values, from 0 to the limit and above it: in the 3D path, "
                                "the graphs, the legend bar, the trail and the stock. The strip shows 0 to the limit, then "
                                "a short end for above the limit.\n"
                                "Viridis: readable for color-blind people.\n"
                                "Cividis: blue to yellow, made for red-green color blindness.\n"
                                "Turbo: a smooth rainbow.\n"
                                "Viridis, Cividis and Turbo: magenta above the limit, darker the further over.\n"
                                "Storm: keeps changing far past the limit (pink, purple, pale).")
        self.palette.currentIndexChanged.connect(self._on_palette)

        self.tool_mode = QtWidgets.QComboBox()
        self.tool_mode.addItems(MARKER_MODES)
        self.tool_mode.setToolTip("How the tool is shown in the 3D view")
        self.tool_mode.currentIndexChanged.connect(self._on_tool_mode)

        self.card_style = QtWidgets.QComboBox()
        self.card_style.addItems(ui_overlay.MODES)
        self.card_style.setToolTip("Colors of the legend bar in the 3D view. Auto = dark or light, to fit "
                                   "the background color of the 3D view.")
        saved = ui_overlay.load_mode()                          # the style chosen last time
        self.card_style.setCurrentIndex(ui_overlay.MODES.index(saved))
        ui_overlay.start_mode(saved)                            # the box and the cards start in the same style
        self.card_style.currentIndexChanged.connect(self._on_card_style)

        self.time_page = time_page
        self.change_time = QtWidgets.QDoubleSpinBox()
        self.change_time.setRange(0.0, 3600.0)
        self.change_time.setDecimals(0)
        self.change_time.setSingleStep(5.0)
        self.change_time.setSuffix(" s")
        self.change_time.setSpecialValueText("Not timed")       # shown at 0
        self.change_time.setValue(data_builder.tool_change_seconds())
        self.change_time.setToolTip("How long one tool change takes on your machine. It is added to the "
                                    "cycle time for every tool change between operations. 0 = not timed.")
        self.change_time.valueChanged.connect(self._on_change_time)

        # the spindle's power, the limit of the power graph (0 = from the machine the job names)
        from cammi import forces
        self.on_spindle = None                                  # set by the panel: called with the watts
        self.spindle = QtWidgets.QDoubleSpinBox()
        self.spindle.setRange(0.0, 50000.0)
        self.spindle.setDecimals(0)
        self.spindle.setSingleStep(10.0)
        self.spindle.setSuffix(" W")
        self.spindle.setSpecialValueText("From the machine")   # shown at 0
        self.spindle.setValue(forces.setting_watts())
        self.spindle.setToolTip("The rated power of your spindle (the maker's number). The power graph's limit "
                                "is 0.8 of it: the rest is lost as heat and friction before it reaches the "
                                "cutter. 0 = from the job's machine in FreeCAD (its spindle's max power).")
        self.spindle.valueChanged.connect(lambda w: self.on_spindle and self.on_spindle(w))

        from cammi import log
        self.detailed = QtWidgets.QCheckBox("Details in the Report view")
        self.detailed.setChecked(log.detailed())
        self.detailed.setToolTip("Off: Cammi writes one summary line at start. On: also each tool's limits, "
                                 "the numbers per operation and timings (from the next start or Refresh).")
        self.detailed.toggled.connect(log.set_detailed)
        self.saved = SavedLimits()
        from cammi import ui_feeds
        self.feed_suggest = QtWidgets.QCheckBox("Feed suggestions (experimental)")
        self.feed_suggest.setChecked(ui_feeds.suggestions_on())
        self.feed_suggest.setToolTip("On: the Feeds tab also shows the feed for the target chip (arithmetic: "
                                     "feed x target / typical chip, with the top feed, rpm and power checked). "
                                     "Off by default: it leaves out tool bending, chatter, chip evacuation and "
                                     "surface finish.")
        self.feed_suggest.toggled.connect(self._on_feed_suggest)

        if issues is not None:
            self.addTab(issues, "Issues")
        else:
            self.addTab(_page(_note("The violation list will come here.")), "Issues")
        if time_page is not None:
            self.addTab(time_page, "Time")
        else:
            self.addTab(_page(_note("The cycle time will come here.")), "Time")
        if feeds_page is not None:
            self.addTab(feeds_page, "Feeds")
        else:
            self.addTab(_page(_note("The feed suggestions will come here.")), "Feeds")
        if gcode is not None:
            self.addTab(gcode, "G-code")
        else:
            self.addTab(_page(_note("The G-code will come here.")), "G-code")
        palette_box = _row("Colors", self.palette)
        palette_box.layout().setStretch(1, 1)
        palette_box.setToolTip(self.palette.toolTip())
        tool_box = _row("Display", self.tool_mode)
        tool_box.layout().setStretch(1, 1)
        style_box = _row("Legend style", self.card_style)
        style_box.layout().setStretch(1, 1)
        style_box.setToolTip(self.card_style.toolTip())
        self.addTab(_page(_groups(
            ("Path", [self.show_path, _row(self.only_op, indent=True), self.show_trail, trail_box, self.trail_status, self.show_rapids]),
            ("Stock", [self.show_stock, colors_box, self.compare_key, strength_box, self.stock_status]),
            ("Tool", [tool_box]),
)), "View")
        spindle_box = _row("Spindle power", self.spindle)
        spindle_box.layout().setStretch(1, 1)
        spindle_box.setToolTip(self.spindle.toolTip())
        change_box = _row("Tool change", self.change_time)
        change_box.layout().setStretch(1, 1)
        change_box.setToolTip(self.change_time.toolTip())
        self.addTab(_page(_groups(
            ("Colors", [palette_box, _note("Viridis and Cividis are readable for color-blind people. "
                                           "Storm keeps changing far past the limit.")]),
            ("3D view", [style_box, _note("Auto picks dark or light to fit the background of the 3D view. "
                                          "Choose one yourself only when Auto gets it wrong.")]),
            ("Cycle time", [change_box, _note("The time of one tool change, for a machine with an automatic "
                                              "tool changer, or your own average for manual changes.")]),
            ("Machine", [spindle_box, _note("The power graph's limit is 0.8 of the rated power (the rest is "
                                            "lost before the cutter). Power, torque and cutting force are "
                                            "estimates (the Kienzle formula with the material's numbers); "
                                            "small spindles also give less at low rpm.")]),
            ("Feeds", [self.feed_suggest, _note("Arithmetic, not advice: it does not know tool bending, chatter, "
                                                "chip evacuation or surface finish. Check a suggested feed on a "
                                                "test cut first.")]),
            ("Report", [self.detailed, _note("FreeCAD's Report view (View > Panels). From the next start or "
                                             "Refresh.")]),
            ("Saved limits", [self.saved]),
)), "Settings")
        self.saved.header = self.saved.parentWidget().findChildren(_Header)[-1]
        self.saved.rebuild()
        self.setCurrentIndex(VIEW_TAB)
        # the divider stops where the widest page (with its scroll bar) still fits: nothing is cut off
        widest = max(self.widget(i).minimumWidth() for i in range(self.count()))
        self.setMinimumWidth(max(TABS_MIN_WIDTH, widest + 2 * self.style().pixelMetric(
            QtWidgets.QStyle.PM_DefaultFrameWidth) + 4))

    def _on_feed_suggest(self, on):
        from cammi import ui_feeds
        ui_feeds.set_suggestions(on)                            # remembered for the next time
        if self.feeds_page is not None:
            self.feeds_page.set_suggest(on)

    def _on_change_time(self, seconds):
        data_builder.save_tool_change_seconds(seconds)          # remembered for the next time
        if self.time_page is not None:
            self.time_page.set_change_seconds(seconds)

    def _on_palette(self, index):
        if colors.set_palette(colors.NAMES[index]):              # also remembered for the next time
            for callback in self.on_palette:
                callback()

    def _on_card_style(self, index):
        ui_overlay.set_mode(ui_overlay.MODES[index])
        ui_overlay.save_mode(ui_overlay.MODES[index])        # remembered for the next time

    def _on_show_path(self, checked):
        self.only_op.setEnabled(checked)
        self.update_path_visibility()

    def update_path_visibility(self):
        """The colored path is shown when its box is ticked and the trail view is off
        (the trail is the same path, only a short piece of it). The stock view does not hide it."""
        if self.path_view is None:
            return
        trail_on = self.trail is not None and self.trail.on
        if self.show_path.isChecked() and not trail_on:
            self.path_view.attach()
        else:
            self.path_view.detach()

    def _on_show_stock(self, checked):
        if self.stock is None:
            return
        if not self.stock.set_on(checked) and checked:
            self.show_stock.blockSignals(True)
            self.show_stock.setChecked(False)
            self.show_stock.blockSignals(False)
        self.strength_box.setEnabled(self.show_stock.isChecked())
        self.colors_box.setEnabled(self.show_stock.isChecked())
        self.stock_status.setText(self.stock.status)
        self.stock_status.setVisible(bool(self.stock.status))
        self.update_path_visibility()

    def _on_stock_colors(self, index):
        if self.stock is None:
            return
        if not self.stock.set_compare(index == 1) and index == 1:
            self.stock_colors.blockSignals(True)
            self.stock_colors.setCurrentIndex(0)
            self.stock_colors.blockSignals(False)
        self.compare_key.setVisible(self.stock_colors.currentIndex() == 1)
        status = self.stock.compare_status or self.stock.status
        self.stock_status.setText(status)
        self.stock_status.setVisible(bool(status))

    def _on_show_trail(self, checked):
        if self.trail is None:
            return
        if not self.trail.set_on(checked) and checked:
            self.show_trail.blockSignals(True)
            self.show_trail.setChecked(False)
            self.show_trail.blockSignals(False)
        self.trail_before.setEnabled(self.trail.on)
        self.trail_after.setEnabled(self.trail.on)
        self.trail_status.setText(self.trail.status)
        self.trail_status.setVisible(bool(self.trail.status))
        self.update_path_visibility()

    def _on_trail_range(self, _value=0.0):
        if self.trail is not None:
            self.trail.set_range(self.trail_before.value(), self.trail_after.value())

    def _on_strength(self, value):
        self.strength_label.setText("%d%%" % value)
        if self.stock is not None:
            self.stock.strength = value / 100.0
        self.strength_timer.start(60)          # wait until the slider rests a moment

    def _apply_strength(self):
        if self.stock is not None:
            self.stock.on_recolor()

    def _on_tool_mode(self, index):
        if self.marker_view is not None:
            self.marker_view.set_mode(MARKER_MODES[index])

    def _on_show_rapids(self, checked):
        if self.rapid_view is not None:
            self.rapid_view.set_normal_visible(checked)

    # ---- state, for Refresh ----
    def get_state(self):
        state = {"tab": self.currentIndex(), "show_path": self.show_path.isChecked(),
                 "only_op": self.only_op.isChecked(),
                 "show_rapids": self.show_rapids.isChecked(),
                 "tool_mode": self.tool_mode.currentIndex(),
                 "show_stock": self.show_stock.isChecked(),
                 "show_trail": self.show_trail.isChecked(),
                 "card_style": self.card_style.currentIndex(),
                 "trail_before": self.trail_before.value(), "trail_after": self.trail_after.value(),
                 "strength": self.strength.value(), "stock_colors": self.stock_colors.currentIndex()}
        if self.issues is not None:
            state["issues"] = self.issues.get_state()
        return state

    def set_state(self, state):
        self.show_path.setChecked(bool(state.get("show_path", True)))
        self.only_op.setChecked(bool(state.get("only_op", False)))
        self.show_rapids.setChecked(bool(state.get("show_rapids", False)))
        self.tool_mode.setCurrentIndex(int(state.get("tool_mode", 0)))
        self.strength.setValue(int(state.get("strength", self.strength.value())))
        self.strength_timer.stop()
        self.show_stock.setChecked(bool(state.get("show_stock", False)))
        self.stock_colors.setCurrentIndex(int(state.get("stock_colors", 0)))
        self.trail_before.setValue(float(state.get("trail_before", self.trail_before.value())))
        self.trail_after.setValue(float(state.get("trail_after", self.trail_after.value())))
        self.show_trail.setChecked(bool(state.get("show_trail", False)))
        self.card_style.setCurrentIndex(int(state.get("card_style", self.card_style.currentIndex())))
        if self.issues is not None and state.get("issues"):
            self.issues.set_state(state["issues"])
        self.setCurrentIndex(int(state.get("tab", VIEW_TAB)))
