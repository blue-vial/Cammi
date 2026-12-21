# Cammi - data_builder.py
# Reads the CAM job from the FreeCAD document and runs the simulation on every operation.
# No windows and no drawing in here: it only produces the data.

import math
import types

import FreeCAD
import Part

from cammi import colors, drill_cycles

CELL = 0.1          # grid cell size in mm. Smaller = more exact but slower.
MAX_CELLS = 1200000  # simulation grid never gets bigger than this (0.1 mm up to about 110 x 110 mm; the grid
                     # copies for the replay are packed, see cam_sim_core._take_snapshot)


# The tool's numbers and its 3D shape may differ this much (mm) before the Report view mentions it.
PROFILE_NOTE_MM = 0.01


def plural(n, word, many=None):
    """"1 stretch", "2 stretches"."""
    return "%d %s" % (n, word if n == 1 else (many or word + "s"))

def _number(value, default=0.0):
    """Turn a FreeCAD Quantity / int / string into a plain float."""
    try:
        return float(getattr(value, "Value", value))
    except Exception:
        return default


def _commands_of(op):
    """FreeCAD path commands -> (name, params) tuples, feed in mm/min."""
    out = []
    for c in op.Path.Commands:
        params = dict(c.Parameters)
        if "F" in params:
            params["F"] = params["F"] * 60.0     # FreeCAD uses mm/s
        out.append((c.Name, params))
    return out


THREADMILL_NECK_DEFAULT = 3.0     # mm: FreeCAD's ThreadMill shape's NeckDiameter, put in when a tool bit has none

UNSUPPORTED_TOOLS = {
    "lollipop": "it cuts under overhangs, which the height grid cannot hold",
    "keyway": "it cuts under overhangs, which the height grid cannot hold",
    "slittingsaw": "saws are not simulated",
    "tap": "tapping is not simulated",
    "probe": "probes do not cut",
}


def _controller_of(op):
    """The tool controller of an operation. Dressups have none of their own,
    so we follow them to the operation they wrap."""
    for _ in range(10):
        tc = getattr(op, "ToolController", None)
        if tc is not None:
            return tc
        op = getattr(op, "Base", None)
        if op is None or not hasattr(op, "Path"):
            break
    return None


def _profile_from_shape(shape):
    """Measure the bottom profile of the real 3D tool shape: how high the
    tool surface is above its tip at several distances from the axis.
    Returns (radii, heights) or None."""
    bb = shape.BoundBox
    cx, cy = bb.Center.x, bb.Center.y
    radius = max(bb.XLength, bb.YLength) / 2.0
    if radius <= 0:
        return None
    # All the lines in one section: FreeCAD shows its own progress bar (status bar) for every section, which is
    # slower than the section itself.
    step = radius * 0.999 / 40.0
    lines = [Part.makeLine(FreeCAD.Vector(cx + step * k, cy, bb.ZMax + 1.0),
                           FreeCAD.Vector(cx + step * k, cy, bb.ZMin - 1.0)) for k in range(41)]
    low = {}                                    # line number -> its lowest point on the tool
    for v in shape.section(Part.makeCompound(lines)).Vertexes:
        k = int(round((v.Point.x - cx) / step))
        low[k] = min(low.get(k, v.Point.z), v.Point.z)
    radii = [step * k for k in sorted(low)]
    heights = [low[k] - bb.ZMin for k in sorted(low)]
    if len(radii) < 5:
        return None
    return radii, heights


def _read_holder(tool):
    """The tool holder of a tool bit (FreeCAD CAM, commit d66aa08 and later; older builds have none).
    Returns holder_supported (does this FreeCAD know holders at all), holder_name ("" = in no holder),
    holder_profile ((radius, height) points in mm, up from the face the bit leaves the holder; None if
    the holder could not be read), holder_diameter, holder_height and stickout (mm, 0 = not set).
    The holder's bottom face is at tip height + stickout."""
    out = {"holder_supported": False, "holder_name": "", "holder_profile": None,
           "holder_diameter": 0.0, "holder_height": 0.0, "stickout": 0.0}
    proxy = getattr(tool, "Proxy", None)
    if not hasattr(tool, "ToolHolder") or not hasattr(proxy, "get_holder"):
        return out
    out["holder_supported"] = True
    try:
        out["stickout"] = _number(proxy.get_stickout())
    except Exception:
        pass
    name = str(getattr(tool, "ToolHolder", "") or "")
    if not name or name == "None":           # FreeCAD's text for "in no holder"
        return out
    out["holder_name"] = name
    try:
        holder = proxy.get_holder()          # the copy the document keeps, else the holder file
        profile = [(float(r), float(z)) for r, z in holder.profile] if holder is not None else None
    except Exception as e:
        FreeCAD.Console.PrintWarning("Cammi: the tool holder '%s' of '%s' could not be read (%s)\n"
                                     % (name, getattr(tool, "Label", "?"), e))
        profile = None
    if profile and len(profile) >= 3:
        out["holder_name"] = str(getattr(holder, "name", "") or name)   # the name in the file, not its id
        out["holder_profile"] = profile
        out["holder_diameter"] = 2.0 * max(r for r, _ in profile)
        out["holder_height"] = max(z for _, z in profile)
    return out


def _feed_mm_min(q):
    """A tool controller's feed (a FreeCAD quantity, kept in mm/s) in mm/min; 0 when unknown."""
    try:
        v = q.getValueAs("mm/min")
        return float(getattr(v, "Value", v))
    except Exception:
        return 0.0


def _read_tool(core, tc):
    """Everything the simulation needs to know about a tool controller."""
    import math as _m
    tool = tc.Tool
    shape_type = str(getattr(tool, "ShapeType", "") or "")
    kind = shape_type.lower().replace("-", "").replace(" ", "").replace("_", "")
    info = {
        "label": tc.Label,
        "shape_type": shape_type or "?",
        "diameter": _number(getattr(tool, "Diameter", 0.0)),
        "rpm": _number(tc.SpindleSpeed),
        "horiz_feed": _feed_mm_min(getattr(tc, "HorizFeed", None)),   # feed per revolution on the card
        "vert_feed": _feed_mm_min(getattr(tc, "VertFeed", None)),     # the plunge feed (0 = not set)
        "flutes": _number(getattr(tool, "Flutes", 0)),
        "cutting_height": _number(getattr(tool, "CuttingEdgeHeight", 0.0)),
        "shank_diameter": _number(getattr(tool, "ShankDiameter", 0.0)),
        "cutter": None, "reason": "", "shape": None, "notes": [],
        # for the tool card in the data column (ui_toolcard.py)
        "tool": tool, "tool_label": str(getattr(tool, "Label", "") or ""),
        "tool_number": int(_number(getattr(tc, "ToolNumber", 0))),
        # rapid speeds set on the tool controller, mm/min (FreeCAD stores mm/s; 0 = not set)
        "rapid_h": _number(getattr(tc, "HorizRapid", 0.0)) * 60.0,
        "rapid_v": _number(getattr(tc, "VertRapid", 0.0)) * 60.0,
        "shape_id": str(getattr(tool, "ShapeID", "") or ""),
    }
    info.update(_read_holder(tool))
    if kind in UNSUPPORTED_TOOLS:
        info["reason"] = UNSUPPORTED_TOOLS[kind]
        return info
    if info["diameter"] <= 0:
        info["reason"] = "the tool diameter could not be read"
        return info

    # the real 3D shape (used for the tool marker and as a cross-check)
    table = None
    try:
        info["shape"] = tool.Shape
        table = _profile_from_shape(tool.Shape)
    except Exception:
        info["notes"].append("could not measure the 3D tool shape")

    # the tool described by its parameters
    D = info["diameter"]
    formula = None
    try:
        if kind == "endmill":
            formula = core.Cutter(D, "flat")
        elif kind == "ballend":
            formula = core.Cutter(D, "ball")
        elif kind == "bullnose":
            formula = core.Cutter(D, "bull", corner_radius=_number(
                getattr(tool, "CornerRadius", 0.0)))
        elif kind == "taperedballnose":
            props = list(tool.PropertiesList)

            def find(*needles):
                for p in props:
                    if all(n in p.lower() for n in needles):
                        return p
                return None

            ang_name = find("taper", "angle") or find("angle")
            td_name = find("taper", "diam")
            if ang_name is None:
                raise ValueError("no taper angle property found")
            angle = _number(getattr(tool, ang_name))
            td = _number(getattr(tool, td_name), 0.0) if td_name else 0.0
            h = _number(getattr(tool, "CuttingEdgeHeight", 0.0))
            half = angle / 2.0
            rho = D / 2.0
            zt = rho * (1.0 - _m.sin(_m.radians(half)))
            rt = rho * _m.cos(_m.radians(half))
            r_h = rt + max(h - zt, 0.0) * _m.tan(_m.radians(half))
            outer = min(td / 2.0, r_h) if td > 0 else r_h
            formula = core.Cutter(2.0 * outer, "taper_ball", ball_radius=rho,
                                  half_angle_deg=half)
            info["notes"].append(
                "tapered ball nose: '%s' = %.2f deg taken as the INCLUDED "
                "angle (half %.2f deg)" % (ang_name, angle, half))
        elif kind == "threadmill":
            # its real profile, a V head (cuttingAngle, Crest) on its neck (NeckDiameter): the stock keeps
            # the material above the groove in layers, so the thread form is cut. The shank starts at the neck length above the tip (FreeCAD's ThreadMill shape)
            angle = _number(getattr(tool, "cuttingAngle", 60.0)) or 60.0
            neck_d = _number(getattr(tool, "NeckDiameter", 0.0))
            # NECK_DEFAULT: a library tool bit without a neck size gets FreeCAD's ThreadMill shape default (3.0 mm),
            # which cannot be told from a real 3.0 (most library thread mills have none), so it is
            # treated as not given. Then the head is taken as deep enough (neck a third of the cutting
            # diameter) and the neck is not checked; a real neck in the tool bit turns the check on.
            neck_known = 0 < neck_d < D and abs(neck_d - THREADMILL_NECK_DEFAULT) > 1e-6
            if not neck_known:
                neck_d = D / 3.0
                info["neck_unknown"] = True
            formula = core.Cutter(D, "thread", half_angle_deg=angle / 2.0, neck_radius=neck_d / 2.0,
                                  crest=_number(getattr(tool, "Crest", 0.0)), neck_checked=neck_known)
            neck = _number(getattr(tool, "NeckLength", 0.0))
            if neck > 0:
                info["clear_height"] = neck
            info["approximate"] = True
            info["edge_feed"] = True     # chip thickness graph: feed per tooth at the edge, no thinning (below)
            info["notes"].append("thread mill: cut with its %.0f deg V head on a %.2f mm neck (cutting diameter "
                                 "%.2f mm); chip numbers are approximate" % (angle, neck_d, D)
                                 + ("; its neck size is not in the tool bit (taken as a third of the cutting "
                                    "diameter): the neck is not checked" if not neck_known else ""))
            table = None       # the 3D shape's underside is the head's lower flank and the shank: not the cutter
        elif kind == "drill":
            # the tip as a cone from the tip angle (118 deg when not set), the body a cylinder; a drill
            # cuts straight down, so the height grid holds it. The canned cycles are expanded (drill_cycles.py)
            angle = _number(getattr(tool, "TipAngle", 0.0)) or 118.0
            formula = core.Cutter(D, "cone", half_angle_deg=angle / 2.0, tip_diameter=0.0)
            # FreeCAD gives a drill the tip length as its cutting edge height (only the tip cuts sideways);
            # the flutes go much higher, so the shank starts at the tool's length less a third (no flute length)
            length = _number(getattr(tool, "Length", 0.0))
            if length > 0:
                info["clear_height"] = length * 2.0 / 3.0
        elif kind in ("chamfer", "vbit"):
            angle = _number(getattr(tool, "CuttingEdgeAngle", 0.0))
            formula = core.Cutter(D, "cone", half_angle_deg=angle / 2.0,
                                  tip_diameter=_number(
                                      getattr(tool, "TipDiameter", 0.0)))
    except Exception as e:
        info["notes"].append("tool parameters not usable: %s" % e)

    measured = None
    if table is not None:
        radii, heights = table
        measured = core.Cutter(2.0 * max(radii) / 0.999, "table",
                               table=(radii, heights))

    if formula is not None and measured is not None:
        # do the two agree? the 3D shape is what FreeCAD itself draws
        rs = [r for r in radii if r <= 0.98 * formula.radius]
        import numpy as _np
        diff = float(_np.abs(formula.height(_np.array(rs))
                             - measured.height(_np.array(rs))).max()) if rs else 0.0
        bb = info["shape"].BoundBox
        if diff > PROFILE_NOTE_MM:
            info["notes"].append(
                "profile check: parameters vs 3D shape differ by up to %.3f mm "
                "(3D shape Z %.1f..%.1f mm)" % (diff, bb.ZMin, bb.ZMax))
        flat_shape = max(heights) < 0.01
        # (only the profile itself decides: the 3D shape also contains the
        # shank, which can be wider than the cutting part)
        if diff > 0.05:
            if not formula.flat and flat_shape:
                # a ball/bull/V tool whose shape measures flat: the shape is
                # probably upside down, so do not trust it
                info["cutter"] = formula
                info["notes"].append(
                    "the 3D shape measures flat; using the tool parameters")
            else:
                info["cutter"] = measured
                info["notes"].append(
                    "3D shape and parameters disagree; using the 3D shape")
        else:
            info["cutter"] = formula
    elif formula is not None:
        info["cutter"] = formula
    elif measured is not None:
        info["cutter"] = measured
        info["notes"].append("unknown tool type '%s'; using its 3D shape"
                             % shape_type)
    else:
        info["reason"] = "unknown tool type '%s' and no usable 3D shape" % shape_type
    return info


def _spread_thread(recs, cmds, external, radius, core=None):
    """The numbers of a thread mill's pieces. The height grid cuts the tool as a cylinder, so a helix
    that climbs (an internal thread cut bottom up, climb milling) clears the whole wall in its lead-in and first
    turn and then reads as air. In the machine each turn cuts one pitch of the groove. So per hole (pieces that
    follow each other without a gap) the volume the grid removed is spread over the helix pieces (G2 / G3) by
    their length; the radial width follows from that volume and the helix, the axial depth is one pitch, and
    the chip share comes from the radial width as on a straight cut, times the edge factor of the helix (the
    cutting edge runs on a bigger circle than the tool centre inside a hole, a smaller one round a boss). The
    lead-in and lead-out read as air.
    Changes recs in place."""
    groups, prev_end = [], None
    for r in recs:
        if not r.points:
            continue
        if prev_end is None or math.dist(prev_end, r.points[0]) > 0.01:
            groups.append([])
        groups[-1].append(r)
        prev_end = r.points[-1]
    for group in groups:
        def is_helix(r):
            return any(0 <= k < len(cmds) and cmds[k][0] in ("G2", "G3") for k in r.seg_cmds)
        helix = [r for r in group if is_helix(r)]
        total = sum(r.volume for r in group)
        length = sum(r.length for r in helix)
        if not helix or length <= 0:
            continue
        pts = [p for r in helix for p in r.points]
        cx = sum(p[0] for p in pts) / len(pts)
        cy = sum(p[1] for p in pts) / len(pts)
        rh = sum(math.hypot(p[0] - cx, p[1] - cy) for p in pts) / len(pts)
        zs = [p[2] for p in pts]
        height = max(zs) - min(zs)
        xy = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for r in helix for a, b in zip(r.points, r.points[1:]))
        turns = xy / (2.0 * math.pi * rh) if rh > 0 else 0.0
        if height <= 0 or turns <= 0:
            continue
        area = total / height                      # mm2: the ring the grid cleared, across the axis
        cut = recs[0].cutter if recs else None
        if cut is not None and getattr(cut, "has_top", False):
            # the real V groove: per turn a ring of cross-section t^2 tan(half angle) + crest t at depth t
            r_g = rh - radius if external else rh + radius     # where the groove is, from the hole's axis
            per = total / max(2.0 * math.pi * max(r_g, 1e-6) * turns, 1e-9)    # mm2 per turn
            tn = math.tan(cut.half_angle)
            ae = (-cut.crest + math.sqrt(cut.crest ** 2 + 4.0 * tn * per)) / (2.0 * tn) if tn > 0 else 0.0
        elif external:
            r_in = max(rh - radius, 0.0)
            ae = math.sqrt(r_in * r_in + area / math.pi) - r_in
        else:
            r_reach = rh + radius
            ae = r_reach - math.sqrt(max(r_reach * r_reach - area / math.pi, 0.0))
        ae = min(ae, 2.0 * radius)
        k = 1.0 - ae / radius                      # chip share on a straight cut: 1 from half the diameter on
        engage = 1.0 if k <= 0 else math.sqrt(max(1.0 - k * k, 0.0))
        pitch = height / turns
        edge = 1.0
        if core is not None:
            # the material across the tool, as offsets from its centre line, positive away from the axis
            span = (-radius, ae - radius) if external else (radius - ae, radius)
            edge = core.edge_factor([span], radius, rh)
        for r in group:
            if r in helix:
                r.volume = total * r.length / length
                r.ae, r.ap, r.engage, r.edge = ae, pitch, engage, edge
            else:
                r.volume, r.ae, r.ap, r.engage, r.edge = 0.0, 0.0, 0.0, 0.0, 1.0


def _cutting(core):
    """The names of the cutting moves (G1, G2, G3)."""
    return core.LINE + core.ARC_CW + core.ARC_CCW


def _cuts_without_feed(cmds, core):
    """True when these commands cut, but none of the cutting moves has a feed above 0."""
    cuts = [params for name, params in cmds if name in _cutting(core)]
    return bool(cuts) and not any(params.get("F", 0.0) > 0 for params in cuts)


def _command_seconds(cmds, radius, core, cell):
    """Roughly how long simulating takes up to each command (only for the progress bar)."""
    out, total, p = [], 0.0, [0.0, 0.0, 0.0]
    per_mm = 25e-6 * core.stamp_cost(radius, cell) / cell + 0.9e-3        # cutting + measuring the engagement
    for name, params in cmds:
        q = [params.get(k, v) for k, v in zip("XYZ", p)]
        total += 1e-4
        if name in core.LINE or name in core.ARC_CW or name in core.ARC_CCW:
            total += per_mm * max(math.dist(p, q), 3.0 * math.hypot(params.get("I", 0.0), params.get("J", 0.0))
                                  if name not in core.LINE else 0.0)
        p = q
        out.append(total)
    return out


def build_data(doc, core, job_name=None):
    """build_steps in one go: returns the data."""
    return core.finish(build_steps(doc, core, job_name))


def build_steps(doc, core, job_name=None):
    """Read the job and simulate every operation, a little at a time: a generator that yields (how far 0..1,
    what it is doing) and returns a namespace with job, sim, records, per_op, skipped, cell. Raises RuntimeError
    with a message for the user when it cannot. The operations and tools are read before the first yield, so
    changing them while it runs does not mix two versions of the job."""
    jobs = [o for o in doc.Objects
            if hasattr(o, "Operations") and hasattr(o, "Stock")]
    if job_name:
        jobs = [o for o in jobs if o.Name == job_name] or jobs
    if not jobs:
        raise RuntimeError("No CAM job found.")
    job = jobs[0]
    if len(jobs) > 1:
        FreeCAD.Console.PrintWarning(
            "Cammi: several jobs found, using '%s'.\n" % job.Label)

    bb = job.Stock.Shape.BoundBox
    tcs = list(job.Tools.Group)
    if not tcs:
        raise RuntimeError("The job has no tool controller.")
    tool_cache = {}

    def tool_for(op):
        tc = _controller_of(op)
        if tc is None:
            tc = tcs[0]
            FreeCAD.Console.PrintWarning(
                "Cammi: '%s' has no tool controller, using '%s'.\n"
                % (op.Label, tc.Label))
        if tc.Name not in tool_cache:
            tool_cache[tc.Name] = _read_tool(core, tc)
        return tool_cache[tc.Name]

    cell = max(CELL, math.sqrt(bb.XLength * bb.YLength / MAX_CELLS))
    sim = core.HeightGridSim(bb.XMin, bb.YMin, bb.XMax, bb.YMax, bb.ZMax,
                             1.0, cell=cell)
    records, per_op, skipped = [], [], []
    op_cmds, all_cmds = {}, []
    todo = []                                   # what to simulate: read from FreeCAD first, cut after that
    for op in job.Operations.Group:
        if not getattr(op, "Active", True):
            continue
        path = getattr(op, "Path", None)
        if path is None or len(path.Commands) == 0:
            continue
        cmds = _commands_of(op)
        all_cmds.append((op.Label, cmds))      # also operations we skip (for the G-code link)
        tinfo = tool_for(op)
        if tinfo["cutter"] is None:
            skipped.append("%s (%s: %s)" % (op.Label, tinfo["label"],
                                            tinfo["reason"]))
            continue
        op_cmds[op.Label] = cmds
        # how high above the tip the tool may meet material without its shank: the cutting edge, or for a
        # thread mill the neck (its cutting edge is only the short head at the tip)
        clear_h = tinfo.get("clear_height") or tinfo.get("cutting_height", 0.0)
        body = core.Body(tinfo["cutter"].radius, cut_h=clear_h,
                         shank_d=tinfo.get("shank_diameter", 0.0), stickout=tinfo.get("stickout", 0.0),
                         holder_profile=tinfo.get("holder_profile"))
        run_cmds, index_of = cmds, None
        if drill_cycles.has_cycles(cmds):          # canned drilling cycles into plain moves
            modes = [(getattr(c, "Annotations", None) or {}).get("RetractMode") for c in op.Path.Commands]
            run_cmds, index_of = drill_cycles.expand(cmds, modes)
        todo.append((op.Label, cmds, run_cmds, index_of, tinfo, body, clear_h,
                     "External" in str(getattr(op, "ThreadType", ""))))
    no_feed = [t for t in todo if _cuts_without_feed(t[2], core)]
    if no_feed and len(no_feed) == len([t for t in todo if any(c[0] in _cutting(core) for c in t[2])]):
        raise RuntimeError("The cutting moves have no feed rate, so Cammi cannot work out times or chip loads.\n\n"
                           "Set the horizontal and vertical feed in the tool controller (%s), then open Cammi "
                           "again." % ", ".join(sorted({t[4]["label"] for t in no_feed})))
    if no_feed:
        FreeCAD.Console.PrintWarning(
            "Cammi: no feed rate in %s, so its moves take no time here. Set the feeds in the tool controller (%s).\n"
            % (", ".join(t[0] for t in no_feed), ", ".join(sorted({t[4]["label"] for t in no_feed}))))
    costs = [_command_seconds(t[2], t[4]["cutter"].radius, core, cell) for t in todo]
    total = max(1e-9, sum(c[-1] for c in costs)) + 1.0          # 1 s: comparing with the part
    before = 0.0
    for (label, cmds, run_cmds, index_of, tinfo, body, clear_h, external), cost in zip(todo, costs):
        steps = sim.run_steps(run_cmds, label, cutter=tinfo["cutter"], info=tinfo, body=body,
                              cut_h=clear_h, index_of=index_of)
        while True:
            try:
                at = next(steps)
            except StopIteration as e:
                recs = e.value
                break
            yield (before + cost[int(at)]) / total, label
        before += cost[-1]
        if tinfo.get("approximate"):
            _spread_thread(recs, cmds, external, tinfo["cutter"].radius, core)
        records += recs
        per_op.append((label, len(recs), sum(r.volume for r in recs), tinfo))
    if not records:
        raise RuntimeError("No cutting moves found.")
    if not no_feed and any(r.feed <= 0 for r in records):
        FreeCAD.Console.PrintWarning(
            "Cammi: some cutting moves have feed 0. Set the feed in the "
            "tool controller.\n")
    from cammi import forces, presets
    material = presets.resolve(doc, job)
    forces.set_material(material)          # the Kienzle numbers for power, torque and force
    data = types.SimpleNamespace(job=job, sim=sim, records=records,
                                 per_op=per_op, skipped=skipped, cell=cell,
                                 core=core, commands=op_cmds,
                                 all_commands=all_cmds, machine=_read_machine(job),
                                 doc=doc, material=material)
    yield before / total, "comparing with the part"
    _compare_with_part(data)
    return data


def _compare_with_part(data):
    """The stock at the end of the job compared with the part (part_compare): data.part_compare (or None:
    no model), data.compare_counts {kind: spots}, data.gouge_areas (deepest first), data.compare_ms. The stock
    view's "Compare with part" uses the same PartCompare. Costs ~0.03-0.5 s at start-up."""
    import time
    from cammi import part_compare
    data.part_compare, data.compare_counts, data.gouge_areas, data.compare_ms = None, {}, [], 0.0
    t0 = time.perf_counter()
    try:
        pc = part_compare.compare_from_job(data.job, data.sim)
        if pc is None:
            return
        sim, records = data.sim, data.records
        data.thread_flags = part_compare.thread_flags(records)
        data.edge_flags = part_compare.edge_flags(records, op_kinds(data.job))
        cls, dev = pc.classify(sim.h, part_compare.flags_at(data.thread_flags, sim.owner),
                               part_compare.flags_at(data.edge_flags, sim.owner))
        data.part_compare = pc
        data.compare_counts = pc.counts(cls)
        data.gouge_areas = part_compare.gouge_areas(cls, dev, sim.owner)
    except Exception:
        import traceback
        FreeCAD.Console.PrintWarning("Cammi: comparing with the part failed:\n" + traceback.format_exc() + "\n")
        data.part_compare = None
    finally:
        data.compare_ms = (time.perf_counter() - t0) * 1000.0


def gouge_hits(data):
    """The gouges at the end of the job, deepest first, as issues: op and piece of the deepest spot
    (the piece that last cut it), depth (mm into the part), spots, area (mm2), width (mm: about how wide the area
    is; a wall cut too far is a narrow band as deep as the wall), point (the tool tip there), the
    pieces of that operation that cut the area (i0..i1), times t / t0 / t1, cmd_index."""
    areas = getattr(data, "gouge_areas", None) or []
    if not areas:
        return []
    starts, ends, total = timeline(data.records)
    n = len(data.records)
    sim = data.sim

    def time_of(i):
        i = min(max(i, 0), n - 1)
        return starts[i] + data.records[i].time_min * 0.5

    out = []
    for a in areas:
        iy, ix = a["worst"]
        k = int(sim.owner[iy, ix])
        if not 0 <= k < n:
            continue
        rec = data.records[k]
        same = [int(i) for i in a["owners"] if 0 <= i < n and data.records[int(i)].op == rec.op]
        i0, i1 = (min(same), max(same)) if same else (k, k)
        out.append(types.SimpleNamespace(
            op=rec.op, i0=i0, i1=i1, i_worst=k, depth=a["depth"], spots=a["spots"],
            area=a["spots"] * sim.cell * sim.cell, width=a["width"] * sim.cell, point=(float(sim.xs[ix]), float(sim.ys[iy]), float(sim.h[iy, ix])),
            cmd_index=rec.cmd_last, part="gouge", t=time_of(k), t0=time_of(i0), t1=time_of(i1)))
    return out


def _read_machine(job):
    """The job's machine (FreeCAD 27: Job.Machine names a .fcm file in the CAM assets): its name, the
    largest speed of the X, Y and Z axes (mm/min) and how tools are changed. None when the job names
    no machine or it cannot be read (older FreeCAD)."""
    name = str(getattr(job, "Machine", "") or "")
    if not name:
        return None
    try:
        from Machine.models import MachineFactory
        m = MachineFactory.get_machine(name)
        axes = m.linear_axes
        speeds = {a: float(axes[a].max_velocity) for a in "XYZ" if a in axes}
        change = ""
        heads = getattr(m, "toolheads", None) or []
        if heads:
            change = str(getattr(heads[0], "tool_change", "") or "")
        # the spindle's rated power and rpm range (the first toolhead with a spindle speed)
        spindle_kw, min_rpm, max_rpm = 0.0, 0.0, 0.0
        for h in heads:
            caps = getattr(h, "capabilities", None)
            if caps is not None and not getattr(caps, "has_speed_control", False):
                continue
            spindle_kw = float(getattr(h, "max_power_kw", 0.0) or 0.0)
            min_rpm = float(getattr(h, "min_rpm", 0.0) or 0.0)
            max_rpm = float(getattr(h, "max_rpm", 0.0) or 0.0)
            break
        return types.SimpleNamespace(name=name, speeds=speeds, tool_change=change, spindle_kw=spindle_kw,
                                     min_rpm=min_rpm, max_rpm=max_rpm)
    except Exception as e:
        FreeCAD.Console.PrintMessage("Cammi: the machine '%s' could not be read (%s); rapid times "
                                     "use the tool controllers' rapid speeds only.\n" % (name, e))
        return None


# ---- what can be shown in colors ----
METRICS = [
    ("Removal rate (mm3/min)", "removal"),
    ("Engagement (mm2)", "engagement"),
    ("Feed rate (mm/min)", "feed"),
    ("Chip load (mm/tooth)", "chipload"),
    # measured by the simulation (cam_sim_core._engagement)
    ("Chip thickness (mm)", "chipthick"),
    ("Radial width (mm)", "ae"),
    ("Axial depth (mm)", "ap"),
    # estimates from the Kienzle formula (forces.py); 0 without a material
    ("Power, estimate (W)", "power"),
    ("Torque, estimate (N·m)", "torque"),
    ("Cutting force, estimate (N)", "force"),
]


def _chip_load(rec):
    """Feed per tooth, mm (0 when the rpm or the flutes are unknown)."""
    rpm = rec.info.get("rpm", 0.0)
    flutes = rec.info.get("flutes", 0.0)
    return rec.feed / (rpm * flutes) if rpm > 0 and flutes > 0 else 0.0


def _air(rec):
    """A feed move that cuts nothing: it removes less than AIR_VOLUME and the simulation found no material
    at the tool's edge (a sliver thinner than a grid cell removes no volume but is cut)."""
    return rec.volume < AIR_VOLUME and (getattr(rec, "engage", -1.0) <= 0.0
                                        or getattr(rec, "ae", 0.0) < AIR_WIDTH)


def _real_chip(rec):
    """The chip as cut: chip load x the share the tool really cuts (engage) x the edge factor on arcs."""
    engage = getattr(rec, "engage", -1.0)
    return _chip_load(rec) * (engage if engage >= 0.0 else 1.0) * getattr(rec, "edge", 1.0)


def value_of(rec, key):
    if key == "removal":
        return rec.removal_rate
    if key == "engagement":
        return rec.engagement
    if key == "feed":
        return rec.feed
    if key == "chipload":
        if _air(rec):
            return 0.0      # air cutting: no chip, so no chip load (and never over its limit), like removal
        return _chip_load(rec)
    if key == "chipthick":
        # the chip load times the share of it the tool really cuts (thinner with a small stepover, and
        # near a ball's tip); not measured (a straight-down move): the chip load itself. On an arc
        # times the edge factor (the edge runs faster than the tool centre inside a hole, slower round a boss)
        # Thread mills: the feed per tooth at the cutting edge WITHOUT the
        # radial thinning, the way thread mill makers state it (Harvey, SCT), so their table compares directly;
        # with the thinning Cammi suggested feeds about 1.45 x the makers' for M6. Power keeps the real chip.
        if _air(rec):
            return 0.0
        if rec.info.get("edge_feed"):
            return _chip_load(rec) * getattr(rec, "edge", 1.0)
        return _real_chip(rec)
    if key == "ae":
        return max(0.0, getattr(rec, "ae", 0.0)) if not _air(rec) else 0.0
    if key == "ap":
        return max(0.0, getattr(rec, "ap", 0.0)) if not _air(rec) else 0.0
    if key in ("power", "torque", "force"):
        if _air(rec):
            return 0.0
        from cammi import forces
        d = rec.info.get("diameter", 0.0)
        p = forces.power(rec.removal_rate, _real_chip(rec), max(0.0, getattr(rec, "ae", 0.0)), d)
        if key == "power":
            return p
        t = forces.torque(p, rec.info.get("rpm", 0.0))
        return t if key == "torque" else forces.force(t, d)
    return 0.0



# ---- the colormap: used by the 3D path, the graphs, the legend bar, the trail and the stock view ----
# The palettes live in colors.py (one palette in use at a time, chosen in the View tab).
# OVER_COLOR is the alarm color of the text and marks that say "over the limit" (data column, Issues pin).
OVER_COLOR = (1.0, 0.0, 1.0)          # magenta


# Metrics whose line is a TARGET, not a limit (chip thickness 0.025 is a target, going over
# is fine). Above it: no magenta, not "over the limit", no Issues entry, the "!" button does not stop there;
# under its minimum is still an issue (CHIP TOO THIN). What can break the tool is watched by power (the
# spindle, a real limit) and, one day, tool bending.
TARGET_METRICS = ("chipthick",)


def is_target(key):
    """True when metric key's line is a target you may go over (not a limit)."""
    return key in TARGET_METRICS


def color_for(v, limit, target=False):
    """(r, g, b) 0..1 for one value, in the palette in use (colors.py). target: see TARGET_METRICS."""
    return colors.color_for(v, limit, target)


def colors_array(values, limit, target=False):
    """The same colors as color_for, for many values at once (numpy): an array (n, 3) of float32."""
    return colors.colors_array(values, limit, target)


# ---- playback helpers ----
def timeline(records):
    starts, ends = [], []
    t = 0.0
    for r in records:
        starts.append(t)
        t += r.time_min
        ends.append(t)
    return starts, ends, t


def point_at(points, frac):
    """Point at a fraction (0..1) of the way along a polyline."""
    if len(points) == 1:
        return points[0]
    lens = [math.dist(a, b) for a, b in zip(points[:-1], points[1:])]
    total = sum(lens)
    if total <= 0:
        return points[0]
    target = max(0.0, min(1.0, frac)) * total
    for (a, b), L in zip(zip(points[:-1], points[1:]), lens):
        if target <= L and L > 0:
            f = target / L
            return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f,
                    a[2] + (b[2] - a[2]) * f)
        target -= L
    return points[-1]


# ---- rapid moves ----
def command_text(cmd, feed=True):
    """A path command as G-code text (feed in mm/min)."""
    name, params = cmd
    order = ["X", "Y", "Z", "I", "J", "K", "R"] + (["F"] if feed else [])
    parts = [name]
    for k in order:
        if k in params:
            parts.append("%s%.3f" % (k, params[k]))
    if feed:
        for k in sorted(params):
            if k not in order:
                parts.append("%s%s" % (k, params[k]))
    return " ".join(parts)


def bite_text(r):
    if r.bite_floor:
        return "the tool tip is below the stock surface (plunging into material)"
    return "the tool edge reaches about %.2f mm into the material" % r.bite


def gcode_context(data, rapid):
    """The rapid's command with the two commands before and after it, so it can be found in
    the G-code (the exact line numbers differ because the post processor adds a header)."""
    cmds = data.commands.get(rapid.op, [])
    i = rapid.cmd_index
    out = []
    for k in range(max(0, i - 2), min(len(cmds), i + 3)):
        out.append("      %s #%d  %s" % (">>" if k == i else "  ", k + 1, command_text(cmds[k])))
    return out


def rapid_hits(data):
    """The rapid collisions (rapid moves that run through material), in program order: [(rapid, time)].
    time = cutting minutes when it happens (a rapid happens right after the piece before it)."""
    starts, ends, total = timeline(data.records)
    out = []
    for r in data.sim.rapids:
        if r.hit:
            t = ends[min(r.rec_index, len(ends)) - 1] if r.rec_index > 0 else 0.0
            out.append((r, t))
    return out


AIR_VOLUME = 1e-3  # mm3: a feed move that removes less than this is air cutting
AIR_WIDTH = 0.01    # mm: a sliver narrower than this (a pass grazing a wall) does not count as cutting


SETTINGS = "User parameter:BaseApp/Preferences/Mod/Cammi"      # Cammi's own settings (as ui_overlay)


def tool_change_seconds():
    """The time of one tool change, typed in the Settings tab (0 = not timed). FreeCAD's machine file only
    says whether tool changes are manual or automatic, not how long they take."""
    try:
        import FreeCAD
        return max(0.0, FreeCAD.ParamGet(SETTINGS).GetFloat("ToolChangeSeconds", 0.0))
    except Exception:
        return 0.0


def save_tool_change_seconds(seconds):
    try:
        import FreeCAD
        FreeCAD.ParamGet(SETTINGS).SetFloat("ToolChangeSeconds", float(max(0.0, seconds)))
    except Exception:
        pass


def rapid_minutes(rap, info, machine):
    """How long one rapid move takes, minutes, from the tool controller's rapid speeds, else the machine's
    axis speeds; None when neither is known. Without acceleration."""
    dx, dy, dz = (abs(b - a) for a, b in zip(rap.p0, rap.p1))
    if info.get("rapid_h", 0) > 0 and info.get("rapid_v", 0) > 0:
        return max(math.hypot(dx, dy) / info["rapid_h"], dz / info["rapid_v"])
    if machine is not None and all(machine.speeds.get(a, 0) > 0 for a in "XYZ"):
        v = machine.speeds
        return max(dx / v["X"], dy / v["Y"], dz / v["Z"])
    return None


def cycle_times(data, change_seconds=None):
    """The cycle time, split per operation (in job order) into tool change, cutting (feed moves that remove
    material), air (feed moves that remove nothing), rapid (G0) and dwell (G4), in minutes. Returns a
    namespace: ops = [namespace(op, tool, change, cut, air, rapid, dwell, total)], change / cut / air / rapid
    / dwell / total for the job, rapid_known (False: no rapid speed found, rapid times are 0), rapid_source
    (text), tool_changes (how many times the tool changes between operations), tool_change_kind ("manual",
    ... or ""), change_seconds (one tool change; 0 = not timed). A tool change is counted in the operation
    that starts with the new tool. change_seconds None = the one from the Settings tab.
    Without acceleration: the real machine takes a little longer."""
    if change_seconds is None:
        change_seconds = tool_change_seconds()
    machine = getattr(data, "machine", None)
    by_op, order, tools = {}, [], {}
    for r in data.records:
        if r.op not in by_op:
            by_op[r.op] = {"cut": 0.0, "air": 0.0, "rapid": 0.0, "dwell": 0.0}
            order.append(r.op)
            tools[r.op] = r.info
        key = "air" if _air(r) else "cut"
        by_op[r.op][key] += r.time_min

    sources = set()
    short = set()          # the same, short, for the Time tab: "My mill, 4000 mm/min"
    unknown = 0
    for rap in data.sim.rapids:
        if rap.op not in by_op:
            continue
        info = tools[rap.op]
        t = rapid_minutes(rap, info, machine)
        if info.get("rapid_h", 0) > 0 and info.get("rapid_v", 0) > 0:
            sources.add("tool controller")
            short.add("tool controllers")
        elif t is not None:
            v = machine.speeds
            sources.add("machine %s (%.0f / %.0f / %.0f mm/min)" % (machine.name, v["X"], v["Y"], v["Z"]))
            same = v["X"] == v["Y"] == v["Z"]
            short.add("%s, %s mm/min" % (machine.name, "%.0f" % v["X"] if same
                                         else "%.0f / %.0f / %.0f" % (v["X"], v["Y"], v["Z"])))
        if t is None:
            unknown += 1
        else:
            by_op[rap.op]["rapid"] += t

    for op in order:
        for name, params in data.commands.get(op, []):
            if name in ("G4", "G04"):
                by_op[op]["dwell"] += float(params.get("P", 0.0)) / 60.0     # P in seconds
            elif name == "G82":                    # a drilling cycle's dwell at the bottom
                by_op[op]["dwell"] += float(params.get("P", 0.0) or 0.0) * max(1, int(params.get("L", 1) or 1)) / 60.0

    ops = []
    for op in order:
        d = by_op[op]
        info = tools[op]
        ops.append(types.SimpleNamespace(op=op, tool=info.get("tool_label") or info.get("label", ""),
                                         tool_number=info.get("tool_number", 0), change=0.0, **d))
    changes = 0
    for a, b in zip(ops, ops[1:]):
        if (a.tool_number, a.tool) != (b.tool_number, b.tool):
            changes += 1
            b.change = change_seconds / 60.0
    for o in ops:
        o.total = o.change + o.cut + o.air + o.rapid + o.dwell
    out = types.SimpleNamespace(ops=ops, tool_changes=changes, change_seconds=change_seconds,
                                tool_change_kind=machine.tool_change if machine is not None else "",
                                rapid_known=unknown == 0 and bool(data.sim.rapids),
                                rapid_source=", ".join(sorted(sources)) if sources else "",
                                rapid_short="; ".join(sorted(short)),
                                rapids_unknown=unknown)
    for key in ("change", "cut", "air", "rapid", "dwell", "total"):
        setattr(out, key, sum(getattr(o, key) for o in ops))
    return out


def clock(minutes):
    """Minutes as m:ss (h:mm:ss from an hour), without Qt (the panel has its own in ui_charts)."""
    secs = int(round(max(0.0, minutes) * 60.0))
    h, rest = divmod(secs, 3600)
    m, s = divmod(rest, 60)
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)


BODY_GAP = 2       # pieces: holder / shank hits closer together than this are one collision


def holder_hits(data):
    """The holder and shank collisions, in program order: one per stretch of hits close together.
    Each is a namespace: op, part ("holder", "shank" or "holder and shank"), depth (mm, the worst),
    point (tool tip at the worst spot), cmd_index (its command), t (cutting minutes at the worst spot),
    t0 / t1 (the stretch), spots (how many checked spots hit)."""
    return _group_hits(data, getattr(data.sim, "body_hits", []))


PLUNGE_GAP = 2         # pieces: plunges closer together than this are one stretch
STEEP_ROUNDED = 60.0   # degrees: a rounded tool (ball, bull nose) only plunges this steep or steeper; less steep,
                       # it cuts with the side of its tip going down a slope (3D finishing), not with its bottom


def _rounded(info):
    kind = str(info.get("shape_type", "")).lower()
    return "ball" in kind or "bull" in kind or "torus" in kind or "radius" in kind


def plunge_hits(data):
    """The cutting moves going down faster than the tool controller's plunge feed (VertFeed), in
    program order, grouped. The speed down is the feed's downward part (feed x dz / length), so a steep ramp
    counts too: the flat bottom of an end mill cuts there like in a plunge (a test: the tag
    ramps at 45 degrees sink at 200 mm/min). Rounded tools only on moves STEEP_ROUNDED degrees or steeper.
    Each: op, i0, i1, t, t0, t1, down (mm/min, the worst), vert (plunge feed), ratio, angle (degrees),
    point, cmd_index."""
    starts, ends, total = timeline(data.records)
    out = []
    for i, r in enumerate(data.records):
        vert = r.info.get("vert_feed", 0.0) or 0.0
        if vert <= 0 or r.volume <= 0 or r.length <= 0 or len(r.points) < 2:
            continue
        dz = r.points[0][2] - r.points[-1][2]
        if dz <= 1e-6:
            continue
        down = r.feed * dz / r.length
        if not colors.is_over(down, vert):
            continue
        flat = math.hypot(r.points[-1][0] - r.points[0][0], r.points[-1][1] - r.points[0][1])
        angle = math.degrees(math.atan2(dz, flat))
        if _rounded(r.info) and angle < STEEP_ROUNDED:
            continue
        mid = starts[i] + r.time_min * 0.5
        last = out[-1] if out else None
        if last is not None and last.op == r.op and i - last.i1 - 1 <= PLUNGE_GAP:
            last.i1, last.t1 = i, ends[i]
            if down > last.down:
                last.down, last.angle, last.t, last.i_worst = down, angle, mid, i
                last.point, last.cmd_index = tuple(r.points[0]), r.cmd_last
        else:
            out.append(types.SimpleNamespace(op=r.op, i0=i, i1=i, t=mid, t0=starts[i], t1=ends[i], down=down,
                                             vert=vert, angle=angle, i_worst=i, point=tuple(r.points[0]),
                                             cmd_index=r.cmd_last))
    for c in out:
        c.ratio = c.down / c.vert
    return out


def op_kinds(job):
    """{operation label: FreeCAD's operation type} ("Surface", "Pocket", "Deburr" ...: the module of its Proxy); a
    dressup gives the type of the operation it wraps. Empty when the job cannot be read."""
    out = {}
    try:
        for obj in job.Operations.Group:
            base, seen = obj, 0
            while seen < 10 and "Dressup" in type(getattr(base, "Proxy", None)).__module__ and \
                    getattr(base, "Base", None) is not None:
                base, seen = base.Base, seen + 1
            out[obj.Label] = type(getattr(base, "Proxy", None)).__module__.split(".")[-1]
    except Exception:
        pass
    return out


def neck_hits(data):
    """Stretches where a thread mill's neck cut material (its head is not deep enough for the thread);
    depth = how far the neck reached into the material, mm."""
    return _group_hits(data, getattr(data.sim, "neck_hits", []))


def deep_hits(data):
    """The stretches where the cutter removes material above its cutting edge, in program order, grouped
    like holder_hits (depth = mm above the cutting edge, the worst)."""
    return _group_hits(data, getattr(data.sim, "deep_hits", []))


def _group_hits(data, hits):
    """Hits (BodyHit / DeepHit) close together (BODY_GAP pieces) as one stretch with its worst spot."""
    starts, ends, total = timeline(data.records)
    n = len(data.records)

    def time_of(i):
        i = min(max(i, 0), n - 1)
        return starts[i] + data.records[i].time_min * 0.5

    out = []
    for h in hits:
        last = out[-1] if out else None
        if last is not None and last.op == h.op and h.rec_index - last.i1 <= BODY_GAP:
            last.i1 = h.rec_index
            last.spots += 1
            last.parts.add(h.part)
            if h.depth > last.depth:
                last.depth, last.point, last.cmd_index, last.i_worst = h.depth, h.point, h.cmd_index, h.rec_index
        else:
            out.append(types.SimpleNamespace(op=h.op, i0=h.rec_index, i1=h.rec_index, spots=1, parts={h.part},
                                             depth=h.depth, point=h.point, cmd_index=h.cmd_index,
                                             i_worst=h.rec_index))
    for c in out:
        c.part = " and ".join(sorted(c.parts))
        c.t, c.t0, c.t1 = time_of(c.i_worst), time_of(c.i0), time_of(c.i1)
    return out


def report_lines(data):
    """A short text summary of a simulation (the first lines of Cammi's report)."""
    records = data.records
    lines = ["Grid cell %.2f mm." % data.cell]
    for name, count, vol, ti in data.per_op:
        lines.append("  %s: %d pieces, %.1f mm3 removed. Tool %s (%s, %.3f mm, "
                     "%s, %.0f rpm)" % (name, count, vol, ti["label"],
                                                ti["shape_type"], ti["diameter"],
                                                plural(int(ti["flutes"]), "flute"), ti["rpm"]))
        for note in ti["notes"]:
            lines.append("     note: " + note)
    for sk in data.skipped:
        lines.append("  SKIPPED (not simulated): " + sk)
    cutting = [r for r in records if not _air(r)]
    measured = sum(1 for r in cutting if getattr(r, "engage", -1.0) >= 0.0)
    lines.append("Chip thickness, radial width, axial depth: measured on %d of %d cutting pieces (the others "
                 "go straight down: chip thickness = chip load there)" % (measured, len(cutting)))
    from cammi import presets
    lines.append("Material: " + presets.describe(data.material))
    from cammi import forces
    cut = forces.numbers()
    if cut is None:
        lines.append("Power, torque, cutting force: no estimate (no material)")
    else:
        kc11, mc, src = cut
        watts = [(value_of(r, "power"), r) for r in records]
        top, rec = max(watts, key=lambda x: x[0]) if watts else (0.0, None)
        spindle, how = forces.spindle_power(data.machine)
        tail = (" = %.0f%% of the spindle's %.0f W at the cutter (%s)" % (100.0 * top / spindle, spindle, how)
                if spindle > 0 else " (spindle power unknown: set it in the Settings tab)")
        lines.append("Power, estimate: highest %.0f W in %s%s; Kienzle kc1.1 %.0f N/mm2, mc %.2f from %s. "
                     "Leaves out the spindle's losses and its lower power at low rpm."
                     % (top, rec.op if rec else "-", tail, kc11, mc, src))
    ct = cycle_times(data)
    rapid = clock(ct.rapid) if ct.rapid_known else "unknown (no rapid speed on the tool controllers or machine)"
    lines.append("Cycle time: %s (cutting %s, air %s, rapid %s, dwell %s%s), without acceleration"
                 % (clock(ct.total), clock(ct.cut), clock(ct.air), rapid, clock(ct.dwell),
                    ", tool changes %s" % clock(ct.change) if ct.change > 0 else ""))
    if ct.rapid_source:
        lines.append("  rapid speeds from: " + ct.rapid_source)
    if ct.tool_changes:
        lines.append("  %s%s, %s" % (plural(ct.tool_changes, "tool change"),
                                                " (%s)" % ct.tool_change_kind if ct.tool_change_kind else "",
                                                "%g s each (Settings tab)" % ct.change_seconds
                                                if ct.change_seconds > 0 else "not timed"))
    rapids = data.sim.rapids
    hits = [r for r in rapids if r.hit]
    lines.append("Rapid moves: %d, rapid collisions (through material): %d"
                 % (len(rapids), len(hits)))
    body = holder_hits(data)
    checks = getattr(data.sim, "body_checks", 0)
    if body:
        worst = max(body, key=lambda c: c.depth)
        lines.append("Holder / shank collisions: %d (worst %.2f mm into the stock, %s in %s); %d spots checked"
                     % (len(body), worst.depth, worst.part, worst.op, checks))
    elif checks:
        lines.append("Holder / shank collisions: none (%d spots checked; tools without a holder outline and "
                     "stickout, and shanks no wider than the cutter, are not checked)" % checks)
    else:
        lines.append("Holder / shank collisions: not checked (no tool has a holder outline and stickout with a "
                     "shank wider than the cutter)")
    deep = deep_hits(data)
    if deep:
        worst = max(deep, key=lambda c: c.depth)
        lines.append("Cut deeper than the cutting edge: %s (worst %.2f mm above the edge, in %s)"
                     % (plural(len(deep), "stretch", "stretches"), worst.depth, worst.op))
    else:
        lines.append("Cut deeper than the cutting edge: none (tools without a cutting edge height are not "
                     "checked)")
    if getattr(data, "part_compare", None) is None:
        lines.append("Compared with the part: no (the job has no model with a shape)")
    else:
        g = gouge_hits(data)
        cc = data.compare_counts
        extra = ", ".join("%d %s spots" % (cc.get(k, 0), k) for k in ("thread", "edge break") if cc.get(k, 0))
        if g:
            ops = sorted({c.op for c in g})
            lines.append("Gouges (cut into the part, at the end of the job): %d areas in %s; %d uncut spots%s"
                         % (len(g), ", ".join(ops), cc.get("uncut", 0), ("; not counted: " + extra) if extra else ""))
            for c in g[:5]:
                lines.append("    %s: %s" % (c.op, ("a band %.2f mm wide, %.2f mm deep" % (c.width, c.depth))
                                              if c.width < 1.0 else ("%.2f mm deep, %.1f mm2" % (c.depth, c.area))))
        else:
            lines.append("Gouges (cut into the part, at the end of the job): none; %d uncut spots%s"
                         % (cc.get("uncut", 0), ("; not counted: " + extra) if extra else ""))
        lines.append("    (compared with the part in %.0f ms)" % data.compare_ms)
    neck = neck_hits(data)
    if neck:
        worst = max(neck, key=lambda c: c.depth)
        lines.append("Thread mill neck cuts: %s (worst about %.2f mm into the material, in %s): the head "
                     "is not deep enough for the thread" % (plural(len(neck), "stretch", "stretches"), worst.depth,
                                                            worst.op))
    plunges = plunge_hits(data)
    if plunges:
        worst = max(plunges, key=lambda c: c.ratio)
        lines.append("Plunge too fast: %s going down faster than the plunge feed (worst %.0f mm/min "
                     "down against %.0f, in %s)" % (plural(len(plunges), "stretch", "stretches"), worst.down,
                                                    worst.vert, worst.op))
    else:
        lines.append("Plunge too fast: none (tool controllers without a vertical feed are not checked)")
    for r in sorted(hits, key=lambda r: -r.hit_volume)[:5]:
        p = r.hit_point
        lines.append("  RAPID COLLISION in %s: would cut %.2f mm3 near X %.2f Y %.2f Z %.2f "
                     "(move from X %.2f Y %.2f Z %.2f to X %.2f Y %.2f Z %.2f); %s. "
                     "Command #%d of '%s':"
                     % ((r.op, r.hit_volume) + tuple(p) + tuple(r.p0) + tuple(r.p1)
                        + (bite_text(r), r.cmd_index + 1, r.op)))
        lines += gcode_context(data, r)
    return lines

