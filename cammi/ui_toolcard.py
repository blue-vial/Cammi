# Cammi - ui_toolcard.py
# The tool card at the top of the data column: the icon of the tool (the same drawing FreeCAD's tool library
# shows, in the theme's colors and without dimension lines), its name, shape, diameter, flutes, number, rpm,
# the tool holder and stickout (FreeCAD builds that know holders), and the operation. It follows the
# playback: it changes when the tool or the operation changes.
# Under it the material of the job: a drop-down with "from the stock" (the preset that stands for
# the FreeCAD material of the job's stock), "None" and every preset (presets.py). The choice is kept per
# document file; the default is "from the stock". Then the chip thickness limit of the tool and where it
# comes from (from the graph stack), the surface speed and feed per revolution, and a note when the rpm is
# outside the material's surface speed range.
# Cost: each icon is drawn once per tool and kept; while playing, a step only compares two values. A switch
# of the graphs between light and dark throws the kept icons away and draws the card once.

from PySide import QtCore, QtGui, QtWidgets
from cammi import log

ICON_H = 52                  # icon height (pixels); FreeCAD's shape drawings are A4 portrait, so the width
ICON_W = 38                  # is about 0.7 of the height
SHAPE_DIR = "Mod/CAM/Tools/Shape"     # fallback: FreeCAD's own shape drawings (inside its resource folder)


def _scaled(widget, w, h):
    """(pixel ratio, w, h in device pixels): sharp icons on 4K screens."""
    try:
        dpr = float(widget.devicePixelRatioF())
    except Exception:
        dpr = 1.0
    return dpr, int(round(w * dpr)), int(round(h * dpr))


def _icon_from_tool(tool, w, h):
    """FreeCAD's own way (CAM, 1.1 and later): tool.Proxy.get_icon(), themed, no dimension lines."""
    icon = tool.Proxy.get_icon()
    if icon is None:
        return None
    try:
        pm = icon.get_qpixmap(QtCore.QSize(w, h), dimensions=False)
    except TypeError:                          # an older icon class without the dimensions switch
        pm = icon.get_qpixmap(QtCore.QSize(w, h))
    return pm if pm is not None and not pm.isNull() else None


def _icon_from_file(shape_id, shape_type, w, h):
    """Fallback: draw the shape's SVG from FreeCAD's folder (with its dimension lines)."""
    import os
    import FreeCAD
    from PySide import QtSvg
    folder = os.path.join(FreeCAD.getResourceDir(), SHAPE_DIR)
    for name in (shape_id, shape_type.lower().replace(" ", "")):
        if not name:
            continue
        path = os.path.join(folder, os.path.splitext(name)[0] + ".svg")
        if os.path.isfile(path):
            renderer = QtSvg.QSvgRenderer(path)
            renderer.setAspectRatioMode(QtCore.Qt.KeepAspectRatio)
            img = QtGui.QImage(w, h, QtGui.QImage.Format_ARGB32_Premultiplied)
            img.fill(QtCore.Qt.transparent)
            p = QtGui.QPainter(img)
            renderer.render(p)
            p.end()
            return QtGui.QPixmap.fromImage(img)
    return None


class ToolCard(QtWidgets.QWidget):

    def __init__(self, parent=None):
        super().__init__(parent)
        self._info = None                     # the tool info shown now (a dict shared by all pieces of a tool)
        self._op = None
        self._icons = {}                      # id(info) -> QPixmap (or None: no icon for this tool)
        self.icon = QtWidgets.QLabel()
        self.icon.setFixedSize(ICON_W, ICON_H)
        self.icon.setAlignment(QtCore.Qt.AlignCenter)
        self.text = QtWidgets.QLabel()
        self.text.setTextFormat(QtCore.Qt.RichText)
        self.text.setWordWrap(True)
        self.text.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        top.addWidget(self.icon, 0, QtCore.Qt.AlignTop)
        top.addWidget(self.text, 1)
        # the material row (filled by set_material; hidden until then)
        self._data = None
        self.on_material = []                 # called with the new material namespace after a change
        self.extra_lines = None               # info -> [limit line, its source] (set by the panel)
        self.mat_label = QtWidgets.QLabel("Material")
        self.mat_combo = QtWidgets.QComboBox()
        self.mat_combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.mat_combo.setMinimumContentsLength(8)
        self.mat_combo.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self.mat_combo.activated.connect(self._on_material)
        mat_row = QtWidgets.QHBoxLayout()
        mat_row.setContentsMargins(0, 0, 0, 0)
        mat_row.setSpacing(8)
        mat_row.addWidget(self.mat_label)
        mat_row.addWidget(self.mat_combo, 1)
        self.mat_label.hide()
        self.mat_combo.hide()
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 4)
        lay.setSpacing(6)
        lay.addLayout(top)
        lay.addLayout(mat_row)
        from cammi import ui_charts
        ui_charts.on_chart_theme_change(self._redraw_for_theme)   # light <-> dark: draw the card again

    # ---- the material of the job ----
    def set_material(self, data):
        """Fill the material drop-down for this job (once when the panel opens; data.material is kept up
        to date here when you pick another)."""
        self._data = data
        self._fill_materials()
        self.mat_label.show()
        self.mat_combo.show()

    def _fill_materials(self):
        from cammi import presets
        m = self._data.material
        combo = self.mat_combo
        combo.blockSignals(True)
        combo.clear()
        auto = ("%s (from the stock)" % m.stock_preset if m.stock_preset else "None (from the stock)")
        combo.addItem(auto, presets.AUTO)
        combo.addItem("None", presets.NONE)
        for name in presets.names():
            combo.addItem(name, name)
        combo.setCurrentIndex(max(0, combo.findData(m.choice)))
        combo.blockSignals(False)
        self._material_tooltip()

    def _material_tooltip(self):
        from cammi import presets
        m = self._data.material
        lines = ["The material of the job. Its numbers are estimates: they set the chip thickness limit of "
                 "each tool (unless the tool bit has its own chip load for this material).",
                 "Kept for this document file."]
        if m.stock_name:
            lines.append("The stock's material in FreeCAD: %s%s." % (
                m.stock_name, "" if m.stock_preset else " (no Cammi preset for it)"))
        else:
            lines.append("The stock has no material in FreeCAD (set one in the Job's Stock: ShapeMaterial).")
        if m.preset:
            lines.append("Source of the numbers: " + m.preset.get("source", "?"))
        tip = "\n".join(lines)
        self.mat_combo.setToolTip(tip)
        self.mat_label.setToolTip(tip)

    def _on_material(self, index):
        import FreeCAD
        from cammi import presets
        d = self._data
        choice = self.mat_combo.itemData(index)
        if choice == d.material.choice:
            return
        presets.set_choice(d.doc, choice)
        d.material = presets.resolve(d.doc, d.job)
        self._material_tooltip()
        for callback in self.on_material:
            callback(d.material)

    def refresh(self):
        """The material or a limit changed: write the card again."""
        if self._info is not None:
            self._show_text(self._info)

    def _redraw_for_theme(self):
        """The graphs switched light <-> dark: forget the kept icons (they are in the old theme's colors)
        and draw the current tool's card again. The other tools' icons are drawn when they come up.
        Known: in the Preferences the card only shows it after OK, not on Apply (FreeCAD's theme holds on
        to it until then; left as it is)."""
        try:
            self._icons.clear()
            if self._info is not None:
                self._show_icon(self._info)
                self._show_text(self._info)
        except RuntimeError:                  # the panel was closed meanwhile
            pass

    def show_record(self, rec):
        """Called at every playback step: does something only when the tool or the operation changes."""
        info = rec.info
        if info is self._info and rec.op == self._op:
            return
        if info is not self._info:
            self._info = info
            self._show_icon(info)
            self._show_text(info)
        self._op = rec.op

    def _show_icon(self, info):
        key = id(info)
        if key not in self._icons:
            self._icons[key] = self._make_icon(info)
        pm = self._icons[key]
        if pm is None:
            self.icon.clear()
            self.icon.setText("?")
        else:
            self.icon.setPixmap(pm)

    def _make_icon(self, info):
        import FreeCAD
        dpr, w, h = _scaled(self, ICON_W, ICON_H)
        pm = None
        tool = info.get("tool")
        if tool is not None:
            try:
                pm = _icon_from_tool(tool, w, h)
            except Exception as e:
                log.detail("Cammi tool card: no icon from the tool library for '%s' (%s), "
                                             "using the shape drawing.\n" % (info.get("tool_label", "?"), e))
        if pm is None:
            try:
                pm = _icon_from_file(info.get("shape_id", ""), info.get("shape_type", ""), w, h)
            except Exception:
                pm = None
        if pm is not None:
            pm.setDevicePixelRatio(dpr)
        return pm

    def _show_text(self, info):
        """Name in the text color (bold), the details under it dimmed. The operation is the header of
        the table under the card (ui_datacol)."""
        from cammi import ui_charts
        name = info.get("tool_label") or info.get("label", "")
        bits = []
        if info.get("shape_type") and info["shape_type"] != "?":
            bits.append(info["shape_type"])
        if info.get("diameter", 0) > 0:
            bits.append("&Oslash;%g mm" % round(info["diameter"], 3))
        if info.get("flutes", 0) > 0:
            n = int(info["flutes"])
            bits.append("%d flute%s" % (n, "" if n == 1 else "s"))
        line3 = []
        if info.get("tool_number", 0) > 0:
            line3.append("T%d" % info["tool_number"])
        if info.get("rpm", 0) > 0:
            line3.append("%.0f rpm" % info["rpm"])
        from cammi import limits
        material = self._data.material if self._data is not None else None
        speed, warn = limits.surface_speed_line(info, material)
        if speed:
            line3.append(speed)
        lines = [" &middot; ".join(bits), " &middot; ".join(line3)]
        holder = _holder_line(info)
        if holder:
            lines.append(holder)
        tip = ["Tool controller: %s" % info.get("label", "")]
        if info.get("approximate"):
            # the thread form is cut now (V head on its neck), the chip numbers stay per turn
            lines.append("Approximate: chip numbers per turn")
            tip.append("Thread mill: cut with its V head on its neck, so the thread form is in the stock (on the "
                       "0.1 mm grid; the stock view draws it when paused). The chip numbers are worked out "
                       "per turn from the groove and spread evenly along each helix.")
        if info.get("neck_unknown"):
            lines.append("Neck size not in the tool: neck not checked")
            tip.append("The tool bit gives no neck diameter (FreeCAD then puts 3.0 mm, its default, which Cammi "
                       "takes as not given). The head is taken as deep enough and the neck is not checked for "
                       "rubbing. Enter the real NeckDiameter in the tool bit to check it.")
        extra = self.extra_lines(info) if self.extra_lines else []
        if extra:
            lines.append(_esc(extra[0]))
            tip.append("Chip thickness limit: %s" % extra[1])
        dim = QtGui.QColor(ui_charts.SUBTEXT)
        html = ("<div style='line-height:125%%'><span style='color:%s'><b>%s</b></span><br>"
                "<span style='color:%s'>%s</span>" % (ui_charts.TEXT, _esc(name), dim.name(), "<br>".join(lines)))
        if warn:
            html += "<br><span style='color:%s'>%s</span>" % (ui_charts.LIMIT, _esc(warn))
            tip.append(warn)
        self.text.setText(html + "</div>")
        self.setToolTip("\n".join(tip))


def _holder_line(info):
    """'Holder ER11 · stickout 18 mm', 'No holder', or '' when this FreeCAD knows no holders."""
    if not info.get("holder_supported"):
        return ""
    name = info.get("holder_name", "")
    stickout = info.get("stickout", 0.0)
    if not name:
        return "No holder" + (" &middot; stickout %g mm" % round(stickout, 2) if stickout > 0 else "")
    bits = ["Holder " + _esc(name)]
    if info.get("holder_profile") is None:
        bits.append("outline not found")
    bits.append("stickout %g mm" % round(stickout, 2) if stickout > 0 else "stickout not set")
    return " &middot; ".join(bits)


def _esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
