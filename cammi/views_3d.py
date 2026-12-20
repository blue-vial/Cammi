# Cammi - views_3d.py
# Everything Cammi draws in the 3D view (not as document objects).

import math
import time
from cammi import log

PATH_WIDTH = 3                 # colored path: line thickness
OVERLAY_NAME = "CammiOverlay"      # name of everything we draw in the 3D view
TRAIL_BEFORE_MM = 8.0          # trail view: path length shown behind the tool
TRAIL_AFTER_MM = 0.0           # trail view: path length shown ahead of the tool
TRAIL_WIDTH = 4                # trail view: line thickness
TRAIL_AHEAD_FADE = 0.55        # trail view: 0 = same colors ahead, 1 = white
ISSUE_WIDTH = 5                # the clicked issue on the colored path: its stretch, this thick ...
ISSUE_HALO = 9                 # ... over a white line this thick (a white outline)
ISSUE_HALO_COLOR = (1.0, 1.0, 1.0)
ISSUE_PIN = 11                 # the pin at its worst spot: a dot this many pixels wide ...
ISSUE_PIN_RING = 15            # ... on a white dot this wide (the same size at any zoom)


def clear_overlays():
    """Remove what an earlier Cammi run left behind in the 3D view (the
    colored path, trail or stock view). Also finds the colored path of the
    first version, which had no name, by its shape."""
    try:
        from pivy import coin
        import FreeCADGui
        sg = FreeCADGui.ActiveDocument.ActiveView.getSceneGraph()
    except Exception:
        return 0
    gone = 0
    for k in range(sg.getNumChildren() - 1, -1, -1):
        try:
            node = sg.getChild(k)
            mine = str(node.getName().getString()).startswith(OVERLAY_NAME)
            if not mine and node.getNumChildren() == 6:       # unnamed colored path
                mine = (node.getChild(0).isOfType(coin.SoPickStyle.getClassTypeId())
                        and node.getChild(5).isOfType(coin.SoLineSet.getClassTypeId()))
            if mine:
                sg.removeChild(k)
                gone += 1
        except Exception:
            pass
    return gone


def _coin_set(fld, arr):
    """Put a numpy array into a Coin3D field (fast way first, slow way if
    that does not work)."""
    n = len(arr)
    fld.setNum(n)
    if n == 0:
        return True
    try:
        fld.setValues(0, n, arr)
        if fld.getNum() == n:
            return True
    except Exception:
        pass
    fld.setNum(n)
    fld.setValues(0, n, arr.tolist())
    return False                        # the slow way had to be used


def _colors_array(values, limit, target=False):
    """The colors of many values at once: data_builder.colors_array (the one colormap of Cammi)."""
    from cammi.data_builder import colors_array
    return colors_array(values, limit, target)


class PathView:
    """The whole colored toolpath as ONE Coin3D line set with a color per
    vertex. It lives in the 3D view only (not in the document tree), so it
    is quick to build, recolor, show and hide."""

    def __init__(self, records):
        import numpy as np
        from pivy import coin
        import FreeCADGui
        self.np = np
        t0 = time.perf_counter()
        self.slow_fields = 0
        verts, counts, owner = [], [], []
        rec_op, last, k_op = [], None, -1   # the operation number of every record (job order, as the playback)
        for rec in records:
            if rec.op != last or k_op < 0:
                last, k_op = rec.op, k_op + 1
            rec_op.append(k_op)
        for k, rec in enumerate(records):
            pts = rec.points
            if len(pts) < 2:
                continue
            counts.append(len(pts))
            owner.append(k)
            verts.extend((p[0], p[1], p[2]) for p in pts)
        self.n_pieces, self.n_points = len(counts), len(verts)
        self.piece_rec = np.array(owner, dtype=np.int64)
        self.vert_piece = np.repeat(np.arange(len(counts)), counts)
        self.vp = coin.SoVertexProperty()
        self.mat = coin.SoMaterial()
        self.binding = coin.SoMaterialBinding()
        self.binding.value = coin.SoMaterialBinding.PER_VERTEX
        self.lines = coin.SoLineSet()
        self.lines.vertexProperty.setValue(self.vp)
        style = coin.SoDrawStyle()
        style.lineWidth = PATH_WIDTH
        light = coin.SoLightModel()
        light.model = coin.SoLightModel.BASE_COLOR     # plain colors, no shading
        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        self.root = coin.SoSeparator()
        self.root.setName(OVERLAY_NAME)
        for node in (pick, light, style, self.mat, self.binding, self.lines):
            self.root.addChild(node)
        arr_v = np.array(verts, dtype=np.float32).reshape(-1, 3)
        arr_n = np.array(counts, dtype=np.int32)
        self.arr_v, self.arr_n = arr_v, arr_n       # kept: "current operation only" sends a stretch of them
        self.piece_start = np.concatenate([[0], np.cumsum(arr_n)]).astype(np.int64)   # first vertex per piece
        self.piece_op = np.array([rec_op[k] for k in owner], dtype=np.int64)          # operation per piece
        self.cols = None             # the color of every vertex (set_colors)
        self.only_op = None          # None = all operations; k = only operation k (in job order)
        self.ms_prepare = (time.perf_counter() - t0) * 1000.0
        t1 = time.perf_counter()
        for fld, arr in ((self.vp.vertex, arr_v), (self.lines.numVertices, arr_n)):
            if not _coin_set(fld, arr):
                self.slow_fields += 1
        self.ms_send = (time.perf_counter() - t1) * 1000.0
        self.sg = FreeCADGui.ActiveDocument.ActiveView.getSceneGraph()
        self.attached = False

    def set_colors(self, values, limit, target=False):
        """target: the line is a target, not a limit (data_builder.TARGET_METRICS): no magenta above it."""
        t0 = time.perf_counter()
        lim = self.np.asarray(limit, dtype=float)
        if lim.ndim:                                    # a limit per piece (per tool)
            lim = lim[self.piece_rec]
        per_piece = _colors_array(self.np.asarray(values)[self.piece_rec], lim, target)
        self.cols = per_piece[self.vert_piece]
        a, b = self._vertex_range()
        if not _coin_set(self.mat.diffuseColor, self.cols[a:b]):
            self.slow_fields += 1
        self.ms_colors = (time.perf_counter() - t0) * 1000.0

    # ---- "current operation only": the path of one operation, the others hidden ----
    # The operations follow each other in the line set, so one operation is one stretch of it: only that
    # stretch is sent to the 3D view (points, piece lengths and colors; nothing is worked out again).
    def _piece_range(self):
        if self.only_op is None:
            return 0, self.n_pieces
        np = self.np
        a = int(np.searchsorted(self.piece_op, self.only_op, side="left"))
        b = int(np.searchsorted(self.piece_op, self.only_op, side="right"))
        return a, b

    def _vertex_range(self):
        a, b = self._piece_range()
        return int(self.piece_start[a]), int(self.piece_start[b])

    def set_only_op(self, k):
        """Show only operation k (job order), or all operations (None). Does nothing if it is already so:
        the playback calls it after every move, it only does work when the operation changes."""
        if k == self.only_op:
            return
        self.only_op = k
        pa, pb = self._piece_range()
        a, b = int(self.piece_start[pa]), int(self.piece_start[pb])
        # empty first, so the 3D view never sees piece lengths that do not fit the points
        self.lines.numVertices.setNum(0)
        _coin_set(self.vp.vertex, self.arr_v[a:b])
        if self.cols is not None:
            _coin_set(self.mat.diffuseColor, self.cols[a:b])
        _coin_set(self.lines.numVertices, self.arr_n[pa:pb])

    # ---- the clicked issue, marked on the path ----
    # It lives inside the path's own node, so it is shown and hidden with the colored path. It is drawn on
    # top of everything (also through the stock). Nothing is done per frame: it is built once per click.
    def set_issue(self, lines, point, pin_color):
        """lines = [(points, colors)]: colors is one (r, g, b) per point, or one (r, g, b) for the whole
        line; point = (x, y, z) of the worst spot, or None."""
        from pivy import coin
        np = self.np
        self.clear_issue()
        try:
            node = coin.SoAnnotation()
        except Exception:
            node = coin.SoSeparator()
        verts, cols, counts = [], [], []
        for pts, colors in lines:
            if len(pts) < 2:
                continue
            counts.append(len(pts))
            verts.extend((p[0], p[1], p[2]) for p in pts)
            one = len(colors) == 3 and not hasattr(colors[0], "__len__")
            cols.extend([tuple(colors)] * len(pts) if one else [tuple(c) for c in colors])
        if counts:
            arr_v = np.array(verts, dtype=np.float32).reshape(-1, 3)
            arr_n = np.array(counts, dtype=np.int32)
            for width, colors in ((ISSUE_HALO, None), (ISSUE_WIDTH, cols)):
                sep = coin.SoSeparator()
                style = coin.SoDrawStyle()
                style.lineWidth = width
                mat = coin.SoMaterial()
                binding = coin.SoMaterialBinding()
                if colors is None:
                    mat.diffuseColor.setValue(*ISSUE_HALO_COLOR)
                    binding.value = coin.SoMaterialBinding.OVERALL
                else:
                    _coin_set(mat.diffuseColor, np.array(colors, dtype=np.float32).reshape(-1, 3))
                    binding.value = coin.SoMaterialBinding.PER_VERTEX
                vp = coin.SoVertexProperty()
                ls = coin.SoLineSet()
                ls.vertexProperty.setValue(vp)
                _coin_set(vp.vertex, arr_v)
                _coin_set(ls.numVertices, arr_n)
                for n in (style, mat, binding, ls):
                    sep.addChild(n)
                node.addChild(sep)
        if point is not None:
            for size, color in ((ISSUE_PIN_RING, ISSUE_HALO_COLOR), (ISSUE_PIN, pin_color)):
                sep = coin.SoSeparator()
                mat = coin.SoMaterial()
                mat.diffuseColor.setValue(*color)
                binding = coin.SoMaterialBinding()
                binding.value = coin.SoMaterialBinding.OVERALL
                vp = coin.SoVertexProperty()
                vp.vertex.setValue(float(point[0]), float(point[1]), float(point[2]))
                pin = coin.SoMarkerSet()
                pin.vertexProperty.setValue(vp)
                pin.markerIndex = _marker_index(size)
                for n in (mat, binding, pin):
                    sep.addChild(n)
                node.addChild(sep)
        self.issue_node = node
        self.root.addChild(node)

    def clear_issue(self):
        node = getattr(self, "issue_node", None)
        if node is not None:
            try:
                self.root.removeChild(node)
            except Exception:
                pass
            self.issue_node = None

    def attach(self):
        if not self.attached:
            self.sg.addChild(self.root)
            self.attached = True

    def detach(self):
        if self.attached:
            try:
                self.sg.removeChild(self.root)
            except Exception:
                pass
            self.attached = False


TOOL_LENGTH = 15.0     # length of the cylinder used when a tool has no 3D shape, in mm
MARKER_EXTRA = 2.0     # "Cutting part" mode: this much above the cutting edge, in mm
MARKER_MODES = ["Cutting part", "Full tool", "Full tool, see-through",
                "Tool and holder", "Tool and holder, see-through", "Hidden"]
TOOL_COLOR = (0.68, 0.68, 0.70)     # the tool marker: the shank, or the whole tool when it has no cutting length
HOLDER_COLOR = (0.60, 0.62, 0.67)   # the tool holder in the marker: a little blue-grey, next to the shank
# the cutting length (tip up to the tool's cutting edge height) looks gold, like a TiN coating
COATING_COLOR = (0.88, 0.80, 0.52)
COATING_SPECULAR = (1.0, 0.97, 0.85)
COATING_SHININESS = 0.6


CAP_INSET = 0.1      # the capped tool ends this far inside the holder: a cut level with the holder's top
                     # face would lie in the same plane and the two faces would flicker through each other


def _capped(shape, info):
    """The tool cut off at the top of its holder: above that the shank is inside the spindle, out of
    sight. The whole tool when there is no holder to draw (no outline or no stickout)."""
    if not info.get("holder_profile") or info.get("stickout", 0.0) <= 0:
        return shape
    top = info["stickout"] + info.get("holder_height", 0.0) - CAP_INSET
    below, _ = _split_at(shape, top)
    return below if below is not None else shape


def _split_at(shape, h):
    """(below, above): shape cut at height h above the tip. below is None when h is not set or the
    split fails (then the whole tool is one color); above is None when the whole tool is below h."""
    import FreeCAD
    import Part
    bb = shape.BoundBox
    if h <= 0:
        return None, shape
    if bb.ZMax <= h + 1e-6:
        return shape, None
    try:
        r = max(bb.XLength, bb.YLength) / 2.0 + 1.0
        box = Part.makeBox(2 * r, 2 * r, h - bb.ZMin + 1.0,
                           FreeCAD.Vector(bb.Center.x - r, bb.Center.y - r, bb.ZMin - 1.0))
        below, above = shape.common(box), shape.cut(box)
        if below.isNull() or below.Volume <= 0 or above.isNull():
            return None, shape
        return below, above
    except Exception:
        return None, shape


def _holder_shape(info):
    """The tool holder as a solid, its outline spun about Z, its bottom face at the stickout (tip at
    the origin). None when the tool is in no holder, the outline is unreadable or the stickout is not
    set (then there is no telling where the holder is)."""
    import FreeCAD
    import Part
    profile = info.get("holder_profile")
    stickout = info.get("stickout", 0.0)
    if not profile or stickout <= 0:
        return None
    pts = [FreeCAD.Vector(r, 0, z + stickout) for r, z in profile]
    if (pts[-1] - pts[0]).Length > 1e-9:
        pts.append(pts[0])                  # back down the axis
    face = Part.Face(Part.makePolygon(pts))
    return face.revolve(FreeCAD.Vector(0, 0, 0), FreeCAD.Vector(0, 0, 1), 360)


def _marker_shape(info, mode="Cutting part"):
    """Shape of the tool marker, tip at the origin. Mode "Cutting part"
    keeps only the cutting part plus a little shank, the others the whole tool."""
    import FreeCAD
    import Part
    shape = info.get("shape")
    if shape is not None:
        try:
            bb = shape.BoundBox
            sh = shape.copy()
            sh.translate(FreeCAD.Vector(-bb.Center.x, -bb.Center.y, -bb.ZMin))
            if mode.startswith("Cutting part"):
                h = info.get("cutting_height", 0.0)
                keep = (h if h > 0 else 10.0) + MARKER_EXTRA
                if bb.ZLength > keep:
                    try:
                        r = max(bb.XLength, bb.YLength) / 2.0 + 1.0
                        box = Part.makeBox(2 * r, 2 * r, keep + 1.0,
                                           FreeCAD.Vector(-r, -r, -1.0))
                        part = sh.common(box)
                        if not part.isNull() and part.Volume > 0:
                            return part
                    except Exception:
                        pass
            return sh
        except Exception:
            pass
    return Part.makeCylinder(max(info.get("diameter", 3.0), 0.1) / 2.0, TOOL_LENGTH)


def _shape_node(shape):
    """A FreeCAD shape as a Coin3D node (triangles, smooth shading). Lives in the 3D view only."""
    import numpy as np
    from pivy import coin
    bb = shape.BoundBox
    tol = max(0.005, max(bb.XLength, bb.YLength) / 400.0)
    verts, tris = shape.tessellate(tol)
    sep = coin.SoSeparator()
    hints = coin.SoShapeHints()
    hints.creaseAngle = 0.6                       # smooth round parts, sharp edges stay sharp
    coords = coin.SoCoordinate3()
    arr_v = np.array([(v.x, v.y, v.z) for v in verts], dtype=np.float32).reshape(-1, 3)
    arr_i = np.array([[a, b, c, -1] for a, b, c in tris], dtype=np.int32).reshape(-1)
    _coin_set(coords.point, arr_v)
    faces = coin.SoIndexedFaceSet()
    _coin_set(faces.coordIndex, arr_i)
    for node in (hints, coords, faces):
        sep.addChild(node)
    return sep


class MarkerView:
    """The tool in the 3D view: the real shape of the tool of the operation that is running,
    placed with its tip on the toolpath. Like PathView it lives in the 3D view only, not in the
    document tree. mode is one of MARKER_MODES (the "Tool display" box in the View tab)."""

    def __init__(self, records, mode=MARKER_MODES[0]):
        from pivy import coin
        import FreeCADGui
        self.mode = mode
        self.info = None
        self.key = None
        self.cache = {}                    # (tool label, mode) -> index of its child in the switch
        self.trans = coin.SoTranslation()
        self.mat = coin.SoMaterial()
        self.mat.diffuseColor.setValue(*TOOL_COLOR)
        self.mat.specularColor.setValue(0.3, 0.3, 0.3)
        self.mat.shininess.setValue(0.3)
        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        self.switch = coin.SoSwitch()
        self.switch.whichChild = -1
        self.root = coin.SoSeparator()
        self.root.setName(OVERLAY_NAME)
        for node in (pick, self.mat, self.trans, self.switch):
            self.root.addChild(node)
        self.sg = FreeCADGui.ActiveDocument.ActiveView.getSceneGraph()
        self.attached = False
        self._apply_transparency()

    def _apply_transparency(self):
        self.mat.transparency.setValue(self._transparency())

    def _transparency(self):
        return 0.7 if "see-through" in self.mode else 0.0

    def set_tool(self, info, force=False):
        """Show the tool of this operation (info = the tool info of a record)."""
        self.info = info
        key = (info.get("label"), self.mode)
        if key == self.key and not force:
            return
        self.key = key
        if self.mode == "Hidden":
            self.switch.whichChild = -1
            return
        if key not in self.cache:
            try:
                shape = _marker_shape(info, self.mode)
                if "holder" in self.mode:
                    shape = _capped(shape, info)
                node = self._tool_node(shape, info)
            except Exception:
                self.switch.whichChild = -1
                return
            if "holder" in self.mode:
                node = self._with_holder(node, info)
            self.switch.addChild(node)
            self.cache[key] = self.switch.getNumChildren() - 1
        self.switch.whichChild = self.cache[key]

    def _material(self, color, specular, shininess):
        from pivy import coin
        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(*color)
        mat.specularColor.setValue(*specular)
        mat.shininess.setValue(shininess)
        mat.transparency.setValue(self._transparency())
        return mat

    def _tool_node(self, shape, info):
        """The tool: its cutting length gold, the rest (shank) in the marker's grey. Built once per tool
        and mode."""
        from pivy import coin
        below, above = _split_at(shape, info.get("cutting_height", 0.0))
        if below is None:
            return _shape_node(shape)
        group = coin.SoSeparator()
        gold = _shape_node(below)
        gold.insertChild(self._material(COATING_COLOR, COATING_SPECULAR, COATING_SHININESS), 0)
        group.addChild(gold)
        if above is not None:
            group.addChild(_shape_node(above))     # in self.mat, the grey of the marker
        return group

    def _with_holder(self, tool_node, info):
        """tool_node with the tool holder added in its own color (built once per tool and mode)."""
        from pivy import coin
        try:
            holder = _holder_shape(info)
            if holder is None:
                return tool_node
            hnode = _shape_node(holder)
        except Exception as e:
            import FreeCAD
            FreeCAD.Console.PrintWarning("Cammi: the tool holder of '%s' could not be drawn (%s)\n"
                                         % (info.get("tool_label", "?"), e))
            return tool_node
        hnode.insertChild(self._material(HOLDER_COLOR, (0.3, 0.3, 0.3), 0.3), 0)
        group = coin.SoSeparator()
        group.addChild(tool_node)
        group.addChild(hnode)
        return group

    def set_mode(self, mode):
        self.mode = mode
        self._apply_transparency()
        if self.info is not None:
            self.set_tool(self.info, force=True)

    def set_position(self, x, y, z):
        self.trans.translation.setValue(float(x), float(y), float(z))

    def attach(self):
        if not self.attached:
            self.sg.addChild(self.root)
            self.attached = True

    def detach(self):
        if self.attached:
            try:
                self.sg.removeChild(self.root)
            except Exception:
                pass
            self.attached = False


class StockView:
    """The cut-away stock, drawn straight into FreeCAD's 3D view (Coin3D).
    Coarse while playing (fast), fine when paused (sharp)."""

    # Side walls: one band of quads round
    # the outer edge of the stock, from the cut-away edge of the top surface down to the stock's bottom, in the raw
    # stock grey. About 2 x (nx + ny) points: ~1 % of the surface's; redrawn with the surface.
    WALL_COLOR = (0.55, 0.58, 0.62)
    # where the stock keeps pieces (a thread mill cut), when paused the surface is the top of the lowest
    # piece and the pieces above it (the thread's crests) are drawn as little boxes (sim.layer_quads; ~90 000
    # faces, ~20 ms for a test job with three threads). While playing: the top surface only, as before.

    def __init__(self, sim, values, limit, max_vertices, fine_vertices, strength=1.0, target=False, bottom_z=None):
        import numpy as np
        from pivy import coin
        import FreeCADGui
        self.np, self.coin, self.sim = np, coin, sim
        self.bottom_z = bottom_z
        self.f_play = self._factor(max_vertices)
        self.f_fine = min(self.f_play, self._factor(fine_vertices))
        self.fine = False
        self.strength = strength
        self.set_colors(values, limit, target)

        self.vp = coin.SoVertexProperty()
        self.vp.normalBinding = coin.SoVertexProperty.PER_VERTEX
        self.mat = coin.SoMaterial()
        self.mat.ambientColor.setValue(0.35, 0.35, 0.35)
        self.binding = coin.SoMaterialBinding()
        self.binding.value = coin.SoMaterialBinding.PER_VERTEX
        self.mesh = coin.SoQuadMesh()
        self.mesh.vertexProperty.setValue(self.vp)
        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        self.root = coin.SoSeparator()
        self.root.setName(OVERLAY_NAME)
        self.root.addChild(pick)
        self.root.addChild(coin.SoShapeHints())
        self.root.addChild(self.mat)
        self.root.addChild(self.binding)
        self.root.addChild(self.mesh)
        self.wall = None
        if bottom_z is not None:
            self.wall_vp = coin.SoVertexProperty()
            self.wall_vp.normalBinding = coin.SoVertexProperty.PER_VERTEX
            self.wall = coin.SoQuadMesh()
            self.wall.vertexProperty.setValue(self.wall_vp)
            wall_sep = coin.SoSeparator()
            wall_mat = coin.SoMaterial()
            wall_mat.diffuseColor.setValue(*self.WALL_COLOR)
            wall_mat.ambientColor.setValue(0.35, 0.35, 0.35)
            wall_bind = coin.SoMaterialBinding()
            wall_bind.value = coin.SoMaterialBinding.OVERALL
            wall_sep.addChild(wall_mat)
            wall_sep.addChild(wall_bind)
            wall_sep.addChild(self.wall)
            self.root.addChild(wall_sep)
        self.compare = None      # colors "Compare with part" (set_compare), None = like the path
        self.paused = False      # draw the pieces (set_detail(True))
        self.n_layer_faces = 0
        self.layer_ms = 0.0
        self.layer_vp = coin.SoVertexProperty()
        self.layer_vp.normalBinding = coin.SoVertexProperty.PER_FACE
        self.layer_mat = coin.SoMaterial()
        self.layer_mat.ambientColor.setValue(0.35, 0.35, 0.35)
        layer_bind = coin.SoMaterialBinding()
        layer_bind.value = coin.SoMaterialBinding.PER_FACE
        self.layer_faces = coin.SoFaceSet()
        self.layer_faces.vertexProperty.setValue(self.layer_vp)
        self.layer_switch = coin.SoSwitch()
        self.layer_switch.whichChild = -1
        layer_sep = coin.SoSeparator()
        for node in (self.layer_mat, layer_bind, self.layer_faces):
            layer_sep.addChild(node)
        self.layer_switch.addChild(layer_sep)
        self.root.addChild(self.layer_switch)
        self.sg = FreeCADGui.ActiveDocument.ActiveView.getSceneGraph()
        self.attached = False
        self.fast = True      # try numpy arrays first, lists if that fails
        self.need_full = True
        self.last_rows = 0
        self._build_grid(self.f_play)
        self.update()

    def set_colors(self, values, limit, target=False):
        """One color per piece of path; the last entry is the raw stock. target: see PathView.set_colors.
        (plain red/green/blue numbers 0..1: big whole-number color codes
        overflow in the Windows build of the 3D library)"""
        from cammi.data_builder import color_for
        self.values, self.limit = values, limit
        st = self.strength          # 1 = full color, 0 = grey of equal brightness
        lut = self.np.zeros((len(values) + 1, 3), dtype=self.np.float32)
        lims = self.np.broadcast_to(self.np.asarray(limit, dtype=float), (len(values),))   # one or per piece
        for k, v in enumerate(values):
            r, g, b = color_for(v, float(lims[k]), target)
            grey = 0.299 * r + 0.587 * g + 0.114 * b
            lut[k] = (grey + (r - grey) * st, grey + (g - grey) * st,
                      grey + (b - grey) * st)
        lut[-1] = (0.55, 0.58, 0.62)
        self.lut = lut
        self.need_full = True       # every row gets its color again

    def _factor(self, max_vertices):
        return max(1, int(math.ceil(math.sqrt(
            self.sim.nx * self.sim.ny / float(max_vertices)))))

    def _build_grid(self, f):
        np, sim = self.np, self.sim
        self.f = f
        self.off = f // 2
        xs, ys = sim.xs[self.off::f], sim.ys[self.off::f]
        self.nx, self.ny = len(xs), len(ys)
        X, Y = np.meshgrid(xs, ys)
        n = self.nx * self.ny
        self.verts = np.zeros((n, 3), dtype=np.float32)
        self.verts[:, 0] = X.ravel()
        self.verts[:, 1] = Y.ravel()
        self.normals = np.zeros((n, 3), dtype=np.float32)
        self.normals[:, 2] = 1.0
        self.colors = np.zeros((n, 3), dtype=np.float32)
        self.mesh.verticesPerRow.setValue(self.nx)
        self.mesh.verticesPerColumn.setValue(self.ny)
        self.need_full = True
        self.last_rows = 0
        if self.wall is not None:
            self._build_wall()

    def _build_wall(self):
        """The loop of display points round the edge (bottom row, right column, top row, left column, back to
        the start) and its outward normals; the wall is that loop twice: at the surface, and at the bottom."""
        np, nx, ny = self.np, self.nx, self.ny
        if nx < 2 or ny < 2:
            self.loop = None
            return
        iy = np.concatenate([np.zeros(nx, int), np.arange(1, ny), np.full(nx - 1, ny - 1), np.arange(ny - 2, -1, -1)])
        ix = np.concatenate([np.arange(nx), np.full(ny - 1, nx - 1), np.arange(nx - 2, -1, -1), np.zeros(ny - 1, int)])
        self.loop = iy * nx + ix
        m = len(self.loop)
        nrm = np.zeros((m, 3), dtype=np.float32)
        nrm[:, 0] = np.where(ix == 0, -1.0, 0.0) + np.where(ix == nx - 1, 1.0, 0.0)
        nrm[:, 1] = np.where(iy == 0, -1.0, 0.0) + np.where(iy == ny - 1, 1.0, 0.0)
        nrm /= np.sqrt((nrm * nrm).sum(axis=1, keepdims=True))
        self.wall_normals = np.concatenate([nrm, nrm])
        self.wall_verts = np.zeros((2 * m, 3), dtype=np.float32)
        self.wall_verts[m:, 2] = self.bottom_z
        self.wall.verticesPerRow.setValue(m)
        self.wall.verticesPerColumn.setValue(2)
        self.wall_vp.normal.setNum(2 * m)
        self.wall_vp.normal.setValues(0, 2 * m, self.wall_normals.tolist())
        self.wall_vp.vertex.setNum(2 * m)

    def _update_wall(self):
        if self.wall is None or self.loop is None:
            return
        m = len(self.loop)
        top = self.verts[self.loop]
        self.wall_verts[:m] = top
        self.wall_verts[m:, :2] = top[:, :2]
        try:
            self.wall_vp.vertex.setValues(0, 2 * m, self.wall_verts)
            if self.wall_vp.vertex.getNum() == 2 * m:
                return
        except Exception:
            pass
        self.wall_vp.vertex.setNum(2 * m)
        self.wall_vp.vertex.setValues(0, 2 * m, self.wall_verts.tolist())

    def set_detail(self, fine):
        """Switch between coarse (playing) and fine (paused). Call update() afterwards."""
        want = self.f_fine if fine else self.f_play
        self.fine = bool(fine) and self.f_fine != self.f_play
        if bool(fine) != self.paused:
            self.paused = bool(fine)
            if self.sim.tiles:
                self.need_full = True             # the surface changes where the stock keeps pieces
        if want != self.f:
            self._build_grid(want)

    def mark_full(self):
        self.need_full = True

    def _push(self, s, e, full):
        """Send vertices s..e (a block of whole rows) to the 3D library."""
        import FreeCAD
        n = self.verts.shape[0]
        cnt = e - s
        fields = (self.vp.vertex, self.vp.normal, self.mat.diffuseColor)
        arrays = (self.verts[s:e], self.normals[s:e], self.colors[s:e])
        if full:
            for fld in fields:
                fld.setNum(n)
        if self.fast:
            try:
                for fld, arr in zip(fields, arrays):
                    fld.setValues(s, cnt, arr)
                if all(fld.getNum() == n for fld in fields):
                    return
            except Exception:
                pass
            self.fast = False
            log.detail("Cammi: stock view uses the slower update path.\n")
            for fld in fields:
                fld.setNum(n)
        for fld, arr in zip(fields, arrays):
            fld.setValues(s, cnt, arr.tolist())

    def update(self):
        """Redraw. Only the rows that changed are sent, unless everything
        has to be redrawn (first time, detail switch, jump backwards)."""
        np = self.np
        dirty = self.sim.take_dirty()
        full = self.need_full
        if full:
            i0, i1 = 0, self.ny
        elif dirty is None:
            self.last_rows = 0
            return
        else:
            y0, y1 = dirty
            i_lo = -((self.off - y0) // self.f)       # first display row
            i_hi = (y1 - 1 - self.off) // self.f      # last display row
            if i_lo > i_hi:
                self.last_rows = 0
                return
            i0 = max(0, i_lo - 1)                      # +1 row each side for
            i1 = min(self.ny, i_hi + 2)                # the surface direction
            if i0 >= i1:
                self.last_rows = 0
                return
        nx = self.nx
        layers = self.paused and bool(self.sim.tiles)
        heights = self.sim.floor_heights() if layers else self.sim.h
        grid = heights[self.off::self.f, self.off::self.f]
        a, b = max(0, i0 - 1), min(self.ny, i1 + 1)
        slab = grid[a:b]
        d = self.sim.cell * self.f
        gy, gx = np.gradient(slab, d, d)
        r0, r1 = i0 - a, i1 - a
        s, e = i0 * nx, i1 * nx
        self.verts[s:e, 2] = slab[r0:r1].ravel()
        nr = self.normals[s:e]
        nr[:, 0] = (-gx[r0:r1]).ravel()
        nr[:, 1] = (-gy[r0:r1]).ravel()
        nr[:, 2] = 1.0
        nr /= np.sqrt((nr * nr).sum(axis=1, keepdims=True))
        own = self.sim.owner[self.off::self.f, self.off::self.f][i0:i1]
        if self.compare is not None:
            self.colors[s:e] = self._compare_colors(own, i0, i1)
        else:
            self.colors[s:e] = self.lut[own.ravel()]
        self._push(s, e, full)
        self._update_wall()
        self._update_layers(layers)
        self.need_full = False
        self.last_rows = i1 - i0

    def set_compare(self, compare):
        """Color the stock by how it compares with the part (compare: pc = part_compare.PartCompare,
        thread / edge = flags per record), or like the path (None). Call update() afterwards."""
        self.compare = compare
        self.need_full = True

    def _strengthen(self, cols):
        """The color strength slider: 1 = full color, 0 = grey of equal brightness."""
        grey = cols[:, :1] * 0.299 + cols[:, 1:2] * 0.587 + cols[:, 2:3] * 0.114
        return (grey + (cols - grey) * self.strength).astype(self.np.float32)

    def _compare_colors(self, own, i0, i1):
        from cammi import part_compare as pcm
        cmp = self.compare
        h = self.sim.h[self.off::self.f, self.off::self.f][i0:i1]
        cls, dev = cmp.pc.classify(h, pcm.flags_at(cmp.thread, own), pcm.flags_at(cmp.edge, own),
                                   view=(self.off, self.f, i0, i1))
        return self._strengthen(pcm.colors_of(cls, dev))

    def _update_layers(self, on):
        """The pieces above the lowest one, as little boxes (only when paused)."""
        np = self.np
        if not on:
            if self.n_layer_faces:
                self.layer_switch.whichChild = -1
                self.n_layer_faces = 0
            return
        t0 = time.perf_counter()
        quads, normals, owners = self.sim.layer_quads()
        n = len(quads)
        if n:
            _coin_set(self.layer_vp.vertex, quads.reshape(-1, 3))
            _coin_set(self.layer_vp.normal, normals)
            if self.compare is not None:
                from cammi import part_compare as pcm
                thread = pcm.flags_at(self.compare.thread, owners)
                cols = np.where(thread[:, None], np.float32(pcm.COLOR_THREAD), np.float32(pcm.COLOR_OK))
                _coin_set(self.layer_mat.diffuseColor, self._strengthen(cols.astype(np.float32)))
            else:
                _coin_set(self.layer_mat.diffuseColor, self.lut[owners])
            _coin_set(self.layer_faces.numVertices, np.full(n, 4, dtype=np.int32))
        self.layer_switch.whichChild = 0 if n else -1
        self.n_layer_faces = n
        self.layer_ms = (time.perf_counter() - t0) * 1000.0

    def attach(self):
        if not self.attached:
            self.sg.addChild(self.root)
            self.attached = True

    def detach(self):
        if self.attached:
            try:
                self.sg.removeChild(self.root)
            except Exception:
                pass
            self.attached = False


def _marker_index(size):
    """A filled round marker about this many pixels wide (FreeCAD's markers; Coin's own 9 px one if not there)."""
    try:
        import FreeCADGui
        return FreeCADGui.getMarkerIndex("CIRCLE_FILLED", size)
    except Exception:
        from pivy import coin
        return coin.SoMarkerSet.CIRCLE_FILLED_9_9


class RapidView:
    """The rapid moves in the 3D view, as Coin3D lines (not in the document tree):
    thin red lines (hidden until asked for) and thick orange lines for the rapid collisions
    (rapids that run through material; always visible)."""

    NORMAL_COLOR = (0.85, 0.1, 0.1)
    HIT_COLOR = (1.0, 0.55, 0.0)

    def __init__(self, rapids):
        import numpy as np
        from pivy import coin
        import FreeCADGui
        self.np, self.coin = np, coin
        long_enough = [r for r in rapids
                       if math.dist(r.p0, r.p1) > 1e-9]
        normal = [r for r in long_enough if not r.hit]
        bad = [r for r in long_enough if r.hit]
        self.n_normal, self.n_hit = len(normal), len(bad)
        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        light = coin.SoLightModel()
        light.model = coin.SoLightModel.BASE_COLOR
        self.root = coin.SoSeparator()
        self.root.setName(OVERLAY_NAME)
        self.root.addChild(pick)
        self.root.addChild(light)
        self.switch = coin.SoSwitch()
        self.switch.whichChild = -1                  # the thin lines start hidden
        if normal:
            self.switch.addChild(self._group(normal, self.NORMAL_COLOR, 1))
        self.root.addChild(self.switch)
        if bad:
            self.root.addChild(self._group(bad, self.HIT_COLOR, 5))
        self.sg = FreeCADGui.ActiveDocument.ActiveView.getSceneGraph()
        self.attached = False

    def _group(self, rapids, color, width):
        np, coin = self.np, self.coin
        sep = coin.SoSeparator()
        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(*color)
        style = coin.SoDrawStyle()
        style.lineWidth = width
        vp = coin.SoVertexProperty()
        lines = coin.SoLineSet()
        lines.vertexProperty.setValue(vp)
        verts = np.array([p for r in rapids for p in (r.p0, r.p1)],
                         dtype=np.float32).reshape(-1, 3)
        counts = np.full(len(rapids), 2, dtype=np.int32)
        _coin_set(vp.vertex, verts)
        _coin_set(lines.numVertices, counts)
        for node in (mat, style, lines):
            sep.addChild(node)
        return sep

    def set_normal_visible(self, on):
        self.switch.whichChild = -3 if on else -1    # -3: show all, -1: show none

    def attach(self):
        if not self.attached:
            self.sg.addChild(self.root)
            self.attached = True

    def detach(self):
        if self.attached:
            try:
                self.sg.removeChild(self.root)
            except Exception:
                pass
            self.attached = False


class TrailView:
    """A short stretch of toolpath around the tool, drawn straight into
    FreeCAD's 3D view (Coin3D), on top of everything else."""

    def __init__(self):
        import numpy as np
        from pivy import coin
        import FreeCADGui
        self.np, self.coin = np, coin
        self.vp = coin.SoVertexProperty()
        self.mat = coin.SoMaterial()
        self.binding = coin.SoMaterialBinding()
        self.binding.value = coin.SoMaterialBinding.PER_VERTEX
        self.lines = coin.SoLineSet()
        self.lines.vertexProperty.setValue(self.vp)
        style = coin.SoDrawStyle()
        style.lineWidth = TRAIL_WIDTH
        light = coin.SoLightModel()
        light.model = coin.SoLightModel.BASE_COLOR     # plain colors, no shading
        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        try:
            # an annotation node is always drawn last, on top of everything
            # (stock, tool marker, see-through parts)
            self.root = coin.SoAnnotation()
        except Exception:
            self.root = coin.SoSeparator()
            try:
                depth = coin.SoDepthBuffer()
                depth.test = False
                self.root.addChild(depth)
            except Exception:
                pass
        self.root.setName(OVERLAY_NAME)
        self.root.addChild(pick)
        self.root.addChild(light)
        self.root.addChild(style)
        self.root.addChild(self.mat)
        self.root.addChild(self.binding)
        self.root.addChild(self.lines)
        self.sg = FreeCADGui.ActiveDocument.ActiveView.getSceneGraph()
        self.attached = False

    def _set(self, fld, arr):
        return _coin_set(fld, arr)

    def set_pieces(self, pieces):
        """pieces = [(points, (r, g, b)), ...], one line per piece."""
        np = self.np
        verts, colors, counts = [], [], []
        for points, color in pieces:
            if len(points) < 2:
                continue
            counts.append(len(points))
            for p in points:
                verts.append((p[0], p[1], p[2]))
                colors.append(color)
        self._set(self.vp.vertex, np.array(verts, dtype=np.float32).reshape(-1, 3))
        self._set(self.mat.diffuseColor,
                  np.array(colors, dtype=np.float32).reshape(-1, 3))
        self._set(self.lines.numVertices, np.array(counts, dtype=np.int32))

    def attach(self):
        if not self.attached:
            self.sg.addChild(self.root)
            self.attached = True

    def detach(self):
        if self.attached:
            try:
                self.sg.removeChild(self.root)
            except Exception:
                pass
            self.attached = False


def trail_range(records, i, frac, before_mm, after_mm):
    """First and last piece of the trail. Walks back from piece i until
    before_mm of path is covered, and forward until after_mm is covered.
    Stays inside the same operation."""
    r = records[i]
    j, got = i, r.length * frac
    while j > 0 and got < before_mm and records[j - 1].op == r.op:
        j -= 1
        got += records[j].length
    k, got = i, r.length * (1.0 - frac)
    while k < len(records) - 1 and got < after_mm and records[k + 1].op == r.op:
        k += 1
        got += records[k].length
    return j, k
