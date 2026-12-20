# Cammi - limits.py
# the limits of the graphs, per tool, and where they come from. Data only, no windows.
#
# Chip thickness, chip load and feed get one limit per tool controller (PER_TOOL); the other graphs keep one
# limit for the whole job (they are about the machine). Where a tool's limit comes from, in this order:
#   1. yours: a limit you set or dragged for that tool (this session; kept by the graph stack);
#   1b. saved: a limit you saved with "Save for this tool and material" in the graph menu,
#      kept in FreeCAD's settings for the tool bit (name, diameter, flutes) and the material, so it works in
#      every document; "Reset to estimate" forgets it (saved_limit / save_limit / forget_limit);
#   2. the material preset (presets.json): the chip thickness table [minimum, target] at the diameter that cuts;
#   3. the tool bit: its own chip load for the job's material (FreeCAD's tool bit "Presets"), only for tools
#      the table has no number for (chamfer, V-bit). A chip load is meant the way tool makers state it: the
#      largest chip (a full slot), so it is used as a chip thickness as it is;
#   4. "highest": the highest value of that tool, the fallback.
# The tool bits' chip loads are estimates too (FreeCAD works them out from estimated feeds
# and speeds), and the job's feeds come from them, so a limit taken from them shows nothing over. Cammi's
# table comes first; the tool bit's chip load is offered in the graph menu to compare (alternative()).
# Chip load and feed: "highest" per tool (no material limit).
# The minimum chip thickness (rubbing below it) always comes from the material preset.
# Shapes: flat end mill and bull nose: the tool diameter; ball nose: the diameter that cuts at its depth
# (from the tool bit's notes, else the median axial depth of its cuts); chamfer and V-bits: only the tool
# bit's own number (their cutting diameter changes along the edge), else "highest". Thread mills (no estimated target
# unless set, or unless correctly estimated): the end mill table does not fit a thread mill's thin head, so they use the preset's own thread mill table (fz_threadmill: Harvey's
# single form values, chip per tooth at the cutting edge, as Cammi measures it on arcs), shown as
# "estimate"; a preset without one: yours, saved, the tool bit's own chip load, else "highest".
#
# Cost: worked out once when the panel opens and when the material changes (a few ms); nothing while playing.

import json
import math
import re

from cammi import colors, presets

SAVED_GROUP = "User parameter:BaseApp/Preferences/Mod/Cammi"
SAVED_KEY = "RememberedLimits"      # one JSON text: {saved key: value} (old name kept: saved values stay)
on_saved = []                       # functions called after a saved limit was added or deleted

PER_TOOL = ("chipthick", "chipload", "feed", "torque", "force")     # power: one limit, the spindle's


def tool_of(rec):
    """The key of a piece's tool: its tool controller."""
    return rec.info.get("label", "")


def _kind(recs):
    for r in recs:
        if r.cutter is not None:
            return r.cutter.kind
    return ""


def tool_preset(info, material):
    """The tool bit's own entry for the job's material (a dict with chipload, notes, surface_speed ...),
    or None. The entry's name is matched to the material preset's name or group: "Aluminium" fits
    "Aluminium 6061-T6"; "POM / Plastic" fits the group Plastic."""
    m = material.preset if material is not None else None
    tool = info.get("tool")
    if m is None or tool is None:
        return None
    raw = getattr(tool, "Presets", None)
    try:
        entries = json.loads(raw) if isinstance(raw, str) else list(raw or [])
    except (ValueError, TypeError):
        return None
    name = str(m.get("name", "")).lower()
    group = str(m.get("group", "")).lower()
    for e in entries:
        if not isinstance(e, dict):
            continue
        en = str(e.get("name", "")).lower().strip()
        words = [w.strip() for w in re.split(r"[/,]", en) if w.strip()]
        if en and (en == name or en == group or group in words or name.startswith(en)):
            return e
    return None


def _note(notes, word, diameter):
    """A number from a tool bit's notes: 'ae: 1.6mm' -> 1.6; 'stepover: 10%' -> 10% of the diameter."""
    hit = re.search(r"\b%s\s*[:=]\s*([0-9]*\.?[0-9]+)\s*(mm|%%)?" % word, str(notes or ""), re.I)
    if not hit:
        return None
    v = float(hit.group(1))
    return v / 100.0 * diameter if hit.group(2) == "%" else v


def cutting_diameter(diameter, ap):
    """The diameter of a ball nose where it cuts at depth ap (the whole diameter from the radius on)."""
    if ap is None or ap <= 0 or ap >= diameter / 2.0:
        return diameter
    return 2.0 * math.sqrt(ap * (diameter - ap))


def thinning(ae, diameter):
    """Chip thickness / chip load for a radial width ae (under half the diameter the chip gets thinner)."""
    if ae is None or ae <= 0 or diameter <= 0 or ae >= diameter / 2.0:
        return 1.0
    f = ae / diameter
    return 2.0 * math.sqrt(f * (1.0 - f))


def _is_threadmill(info):
    kind = str(info.get("shape_type", "")).lower().replace("-", "").replace(" ", "").replace("_", "")
    return kind == "threadmill"


def _no_table(info, recs):
    """True for pointed tools: their cutting diameter changes along the edge, no table fits."""
    return _kind(recs) in ("cone", "taper_ball", "table")


def _table_key(info):
    """Which table of the preset: thread mills have their own."""
    return "fz_threadmill" if _is_threadmill(info) else "fz"


def _median(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else None


def tool_limits(key, info, recs, values, material):
    """(limit, minimum or None, source) of one tool for one per-tool metric. recs / values: that tool's
    pieces and their values."""
    high = max(values) if values else 0.0
    highest = (colors.round_up(high) or 1.0, None, "highest")
    mat = material.preset if material is not None else None
    if mat is None or key in ("feed", "torque", "force"):
        return highest
    D = float(info.get("diameter", 0.0) or 0.0)
    kind = _kind(recs)
    tp = tool_preset(info, material)
    cl = float(tp.get("chipload", 0.0) or 0.0) if tp else 0.0
    mname = mat.get("name", "?")
    if key == "chipload":
        return highest
    # chip thickness
    pointed = _no_table(info, recs)
    if kind == "ball":
        ap_notes = _note(tp.get("notes"), "ap", D) if tp else None
        cut_ap = [r.ap for r in recs if getattr(r, "ap", 0.0) > 0 and getattr(r, "engage", -1) > 0]
        ap = ap_notes if ap_notes else _median(cut_ap)
        Dc = cutting_diameter(D, ap)
    else:
        ap, Dc = None, D
    table = None if pointed else presets.fz_at(mat, Dc, _table_key(info))
    minimum = table[0] if table else None
    if table:
        return table[1], minimum, _table_source(mname, D, Dc, ap, info)
    if cl > 0:
        return cl, minimum, "tool bit (%s: chip load %.3f)" % (tp.get("name", ""), cl)
    return highest


def alternative(key, info, recs, material, source):
    """The other number to compare with, for the graph menu: (value, text) or None. Next to Cammi's table:
    the tool bit's chip load for this material."""
    if key != "chipthick" or not source.startswith("estimate"):
        return None
    tp = tool_preset(info, material)
    cl = float(tp.get("chipload", 0.0) or 0.0) if tp else 0.0
    if cl <= 0:
        return None
    return cl, "the tool bit's chip load (%s): %.3f" % (tp.get("name", ""), cl)


def _table_source(mname, D, Dc, ap, info=None):
    what = "thread mill" if info is not None and _is_threadmill(info) else "tool"
    at = ("%s, cutting diameter %.2g mm at %.2g mm deep" % (mname, Dc, ap) if Dc < D - 1e-9
          else "%s, %g mm %s" % (mname, round(D, 3), what))
    return "estimate (%s)" % at


def table_limit(info, recs, material):
    """Cammi's own chip thickness estimate for a tool from the material table, also when the tool bit has
    its own chip load (to compare the two): (target, minimum, source) or None (no material, a pointed tool)."""
    mat = material.preset if material is not None else None
    if mat is None:
        return None
    D = float(info.get("diameter", 0.0) or 0.0)
    kind = _kind(recs)
    if _no_table(info, recs):
        return None
    ap = None
    Dc = D
    if kind == "ball":
        tp = tool_preset(info, material)
        ap = (_note(tp.get("notes"), "ap", D) if tp else None) or _median(
            [r.ap for r in recs if getattr(r, "ap", 0.0) > 0 and getattr(r, "engage", -1) > 0])
        Dc = cutting_diameter(D, ap)
    table = presets.fz_at(mat, Dc, _table_key(info))
    if not table:
        return None
    return table[1], table[0], _table_source(mat.get("name", "?"), D, Dc, ap, info)


def surface_speed_line(info, material):
    """The tool card's line on surface speed and feed per revolution, as (text, warning or "")."""
    D = float(info.get("diameter", 0.0) or 0.0)
    rpm = float(info.get("rpm", 0.0) or 0.0)
    if D <= 0 or rpm <= 0:
        return "", ""
    vc = math.pi * D * rpm / 1000.0
    bits = ["%.0f m/min" % vc]
    feed = float(info.get("horiz_feed", 0.0) or 0.0)
    if feed > 0:
        bits.append("%.3g mm/rev" % (feed / rpm))
    warn = ""
    mat = material.preset if material is not None else None
    rng = mat.get("vc") if mat else None
    if rng and len(rng) == 2:
        lo, hi = float(rng[0]), float(rng[1])
        r_lo, r_hi = lo * 1000.0 / (math.pi * D), hi * 1000.0 / (math.pi * D)
        if vc < lo or vc > hi:
            warn = "rpm %s for %s: %g-%g m/min = %.0f-%.0f rpm" % (
                "low" if vc < lo else "high", mat.get("group") or mat.get("name"), lo, hi, r_lo, r_hi)
    return " &middot; ".join(bits), warn


if __name__ == "__main__":
    # self-test without FreeCAD: python -m cammi.limits
    assert abs(thinning(1.6, 4.0) - 2 * math.sqrt(0.4 * 0.6)) < 1e-12 and thinning(2.0, 4.0) == 1.0
    assert abs(cutting_diameter(4.0, 0.3) - 2 * math.sqrt(0.3 * 3.7)) < 1e-12 and cutting_diameter(4, 3) == 4
    assert _note("ap: 0.45mm, ae: 1.6mm", "ae", 4) == 1.6 and abs(_note("stepover: 10%", "stepover", 4) - 0.4) < 1e-12

    class _Tool:
        Presets = json.dumps([{"name": "Aluminium", "chipload": 0.032308, "notes": "ap: 0.45mm, ae: 1.6mm"},
                              {"name": "POM / Plastic", "chipload": 0.05, "notes": ""}])

    class _Rec:
        def __init__(self, kind):
            self.cutter = type("C", (), {"kind": kind})()
            self.ap, self.engage = 1.0, 0.5

    class _M:
        preset = presets.get("Aluminium 6061-T6")
    info = {"tool": _Tool(), "diameter": 4.0, "rpm": 13000}
    lim, mn, src = tool_limits("chipthick", info, [_Rec("flat")], [0.01], _M())
    assert lim == 0.025 and mn == 0.006 and src.startswith("estimate"), (lim, mn, src)
    assert alternative("chipthick", info, [_Rec("flat")], _M(), src)[0] == 0.032308
    assert tool_limits("chipload", info, [_Rec("flat")], [0.01], _M())[2] == "highest"
    assert tool_limits("chipthick", info, [_Rec("cone")], [0.01], _M())[0] == 0.032308   # no table: tool bit
    assert table_limit(info, [_Rec("flat")], _M())[:2] == (0.025, 0.006)
    lim, mn, src = tool_limits("chipthick", {"diameter": 4.0}, [_Rec("flat")], [0.01], _M())
    assert lim == 0.025 and mn == 0.006 and src.startswith("estimate"), (lim, src)
    lim, mn, src = tool_limits("chipthick", {"diameter": 4.0}, [_Rec("ball")], [0.01], _M())
    assert abs(lim - presets.fz_at(_M.preset, cutting_diameter(4.0, 1.0))[1]) < 1e-12, (lim, src)
    assert tool_limits("chipthick", {"diameter": 4.0}, [_Rec("cone")], [0.01], _M())[2] == "highest"
    assert tool_limits("chipthick", {"diameter": 4.0}, [_Rec("flat")], [0.01], None)[2] == "highest"
    tm = {"diameter": 4.0, "shape_type": "ThreadMill"}           # a thread mill's own table
    lim, mn, src = tool_limits("chipthick", tm, [_Rec("flat")], [0.01], _M())
    assert abs(lim - 0.016) < 0.0005 and mn == 0.005 and src == "estimate (Aluminium 6061-T6, 4 mm thread mill)", (lim, mn, src)
    assert table_limit(tm, [_Rec("flat")], _M())[:2] == (lim, mn)
    class _NoTM:
        preset = {"name": "x", "fz": {"4": [0.006, 0.025]}}
    assert tool_limits("chipthick", tm, [_Rec("flat")], [0.01], _NoTM())[2] == "highest"
    assert table_limit(tm, [_Rec("flat")], _NoTM()) is None
    print(surface_speed_line({"diameter": 4.0, "rpm": 13000, "horiz_feed": 840}, _M()))
    print(surface_speed_line({"diameter": 4.0, "rpm": 5000}, _M()))
    print("limits self-test passed")


# ---- saved limits ----
def remember_key(key, info, material):
    """Which tool and material a saved limit belongs to: the tool bit's name, diameter and flutes (the
    same tool in another document finds it), the material preset's name, and the metric."""
    mat = material.preset if material is not None else None
    return "%s|D%g|z%g|%s|%s" % (info.get("tool_label") or info.get("label", "?"),
                                   float(info.get("diameter", 0.0) or 0.0), float(info.get("flutes", 0) or 0),
                                   mat.get("name", "?") if mat else "no material", key)


def _load_saved():
    try:
        import FreeCAD
        raw = FreeCAD.ParamGet(SAVED_GROUP).GetString(SAVED_KEY, "")
        data = json.loads(raw) if raw else {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _store_saved(data):
    import FreeCAD
    FreeCAD.ParamGet(SAVED_GROUP).SetString(SAVED_KEY, json.dumps(data, sort_keys=True))
    for f in list(on_saved):
        try:
            f()
        except Exception:
            pass


def all_saved():
    """Every saved limit, for the list in the Settings tab: dicts with key (to delete it), tool, diameter,
    flutes, material, metric, value; sorted by tool, material, metric."""
    out = []
    for k, v in _load_saved().items():
        parts = k.split("|")
        if len(parts) != 5:
            continue
        try:
            out.append({"key": k, "tool": parts[0], "diameter": float(parts[1][1:]), "flutes": float(parts[2][1:]),
                        "material": parts[3], "metric": parts[4], "value": float(v)})
        except (TypeError, ValueError):
            continue
    return sorted(out, key=lambda d: (d["tool"].lower(), d["material"], d["metric"]))


def delete_saved(keys=None):
    """Delete saved limits by their key; None = all."""
    data = _load_saved()
    if keys is None:
        data = {}
    else:
        for k in keys:
            data.pop(k, None)
    _store_saved(data)


def saved_limit(key, info, material):
    """Your saved limit for this tool, material and metric, or None."""
    v = _load_saved().get(remember_key(key, info, material))
    try:
        return float(v) if v is not None and float(v) > 0 else None
    except (TypeError, ValueError):
        return None


def save_limit(key, info, material, value):
    data = _load_saved()
    data[remember_key(key, info, material)] = float(value)
    _store_saved(data)


def forget_limit(key, info, material):
    data = _load_saved()
    if data.pop(remember_key(key, info, material), None) is not None:
        _store_saved(data)
