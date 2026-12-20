# Cammi - presets.py
# The material presets: data only, no windows.
#
# Two places, read once and kept:
#   1. presets.json next to this file: Cammi's built-in presets, replaced by every update of the addon;
#   2. your own presets in FreeCAD's settings (Mod/Cammi, "MyPresets": one JSON text with the same
#      layout, {"materials": [...]}), so an update never loses them. Yours win: the same name replaces a
#      built-in preset, a new name adds one.
# A preset (units: mm, m/min, N/mm2): name, group (Aluminium, Steel ...), tool_material ("carbide"),
# freecad (FreeCAD material names it stands for), vc (surface speed [low, high]), fz (chip thickness per
# tooth by tool diameter: {"diameter": [minimum, target]}), fz_threadmill (the same for thread mills,
# at the cutting edge; optional), kc11 and mc (the Kienzle cutting-force
# formula kc = kc11 x h^-mc), plunge (plunge feed as a part of the slot feed), source (where the numbers
# come from). Every number is an estimate.
#
# Which material a job uses: what you picked for this document file (kept per file in FreeCAD's settings,
# "MaterialByFile"), else the material of the job's stock (FreeCAD 27: Stock.ShapeMaterial) when a preset
# stands for it, else none. FreeCAD's own machining cards (its "Machining" materials) also carry cutting
# numbers (UnitCuttingForce = kc1.1, ChipThicknessExponent = mc, SurfaceSpeedCarbide / HSS): they are read
# and shown next to the preset's.
#
# Cost: the files are read once (a few kB); resolving the material of a job is a few dictionary lookups.

import json
import os
import types

SETTINGS = "User parameter:BaseApp/Preferences/Mod/Cammi"      # Cammi's own settings
BUILT_IN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "presets.json")
AUTO = ""           # the choice "from the stock" (nothing kept for this file)
NONE = "none"       # the choice "no material": no estimates

_cache = None       # name -> preset (dict), built-in first, then yours


def _read_json(text, where):
    try:
        data = json.loads(text)
    except ValueError as e:
        _message("Cammi: the material presets in %s could not be read (%s).\n" % (where, e))
        return []
    mats = data.get("materials", []) if isinstance(data, dict) else []
    return [m for m in mats if isinstance(m, dict) and m.get("name")]


def _message(text):
    try:
        import FreeCAD
        FreeCAD.Console.PrintWarning(text)
    except Exception:
        print(text.strip())


def _settings():
    import FreeCAD
    return FreeCAD.ParamGet(SETTINGS)


def load(reload=False):
    """All presets, name -> dict: the built-in ones, then yours (the same name replaces)."""
    global _cache
    if _cache is not None and not reload:
        return _cache
    presets = {}
    try:
        with open(BUILT_IN, encoding="utf-8") as f:
            for m in _read_json(f.read(), BUILT_IN):
                presets[m["name"]] = dict(m, origin="built-in")
    except OSError as e:
        _message("Cammi: %s is missing (%s).\n" % (BUILT_IN, e))
    try:
        mine = _settings().GetString("MyPresets", "")
    except Exception:
        mine = ""
    if mine.strip():
        for m in _read_json(mine, "FreeCAD's settings (MyPresets)"):
            presets[m["name"]] = dict(m, origin="yours")
    _cache = presets
    return presets


def names():
    return list(load().keys())


def get(name):
    return load().get(name)


def fz_at(preset, diameter, key="fz"):
    """(minimum, target) chip thickness in mm for a tool diameter: straight-line between the table's
    diameters, the end values beyond them. None when the preset has no table or the diameter is unknown.
    key: "fz" (end mills) or "fz_threadmill" (thread mills)."""
    table = preset.get(key) if preset else None
    if not table or not diameter or diameter <= 0:
        return None
    rows = sorted((float(d), (float(v[0]), float(v[1]))) for d, v in table.items())
    if diameter <= rows[0][0]:
        return rows[0][1]
    if diameter >= rows[-1][0]:
        return rows[-1][1]
    for (d0, v0), (d1, v1) in zip(rows, rows[1:]):
        if d0 <= diameter <= d1:
            f = (diameter - d0) / (d1 - d0)
            return (v0[0] + f * (v1[0] - v0[0]), v0[1] + f * (v1[1] - v0[1]))
    return rows[-1][1]


# ---- FreeCAD's materials ----

def stock_material(job):
    """The FreeCAD material of the job's stock, or None (older FreeCAD, or none set)."""
    try:
        mat = getattr(job.Stock, "ShapeMaterial", None)
    except Exception:
        return None
    if mat is None or not getattr(mat, "Name", ""):
        return None
    return mat


def _quantity(text, factor):
    """A FreeCAD property text such as '3000 mm/s' as a plain number: its value in FreeCAD's base units
    (mm, kg, s) times factor. None when it cannot be read."""
    if not text:
        return None
    try:
        import FreeCAD
        return FreeCAD.Units.Quantity(str(text)).Value * factor
    except Exception:
        try:
            return float(str(text).split()[0]) * factor
        except Exception:
            return None


def freecad_cutting(mat):
    """The cutting numbers of a FreeCAD machining card, or None when the material has none:
    {"kind", "kc11" (N/mm2), "mc", "vc_carbide", "vc_hss" (m/min)}."""
    try:
        props = dict(mat.Properties)
    except Exception:
        return None
    kc = _quantity(props.get("UnitCuttingForce"), 1e-3)         # kg/(mm s2) -> N/mm2
    if kc is None:
        return None
    mc = _quantity(props.get("ChipThicknessExponent"), 1.0)
    return {"kind": props.get("KindOfMaterial", ""), "kc11": kc, "mc": mc,
            "vc_carbide": _quantity(props.get("SurfaceSpeedCarbide"), 0.06),   # mm/s -> m/min
            "vc_hss": _quantity(props.get("SurfaceSpeedHSS"), 0.06)}


def match(mat):
    """The preset that stands for a FreeCAD material: one that names it, else the first of the same
    kind (KindOfMaterial = the preset's group). None if there is none."""
    if mat is None:
        return None
    name = str(getattr(mat, "Name", "") or "")
    for p in load().values():
        if name in p.get("freecad", []):
            return p["name"]
    cut = freecad_cutting(mat)
    kind = (cut or {}).get("kind", "").lower()
    if kind:
        for p in load().values():
            if str(p.get("group", "")).lower() == kind:
                return p["name"]
    return None


# ---- the choice per document file ----

def _file_key(doc):
    return str(getattr(doc, "FileName", "") or "") or "unsaved:" + str(getattr(doc, "Name", ""))


def _choices():
    try:
        data = json.loads(_settings().GetString("MaterialByFile", "") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def get_choice(doc):
    """What you picked for this document file: AUTO (from the stock), NONE or a preset name."""
    return _choices().get(_file_key(doc), AUTO)


def set_choice(doc, choice):
    data = _choices()
    key = _file_key(doc)
    if choice == AUTO:
        data.pop(key, None)
    else:
        data[key] = choice
    try:
        _settings().SetString("MaterialByFile", json.dumps(data))
    except Exception:
        pass


def resolve(doc, job):
    """The material of a job: namespace(name (preset name or None), preset (dict or None), how ("chosen",
    "stock" or "none"), choice, stock_name (FreeCAD material of the stock or ""), stock_preset (the preset
    that stands for it or None), freecad (cutting numbers of the stock's FreeCAD card or None))."""
    mat = stock_material(job)
    stock_name = str(getattr(mat, "Name", "") or "") if mat is not None else ""
    stock_preset = match(mat)
    freecad = freecad_cutting(mat) if mat is not None else None
    choice = get_choice(doc)
    if choice == NONE:
        name, how = None, "none"
    elif choice != AUTO and choice in load():
        name, how = choice, "chosen"
    else:
        choice = AUTO
        name, how = stock_preset, ("stock" if stock_preset else "none")
    return types.SimpleNamespace(name=name, preset=get(name) if name else None, how=how, choice=choice,
                                 stock_name=stock_name, stock_preset=stock_preset, freecad=freecad)


def describe(m):
    """One line for the Report view."""
    if m.name is None:
        text = "none (no estimates)"
        if m.choice == NONE:
            text = "none (picked for this file, no estimates)"
        elif m.stock_name:
            text += "; the stock's material %s has no Cammi preset" % m.stock_name
        return text
    how = ("from the stock's material %s" % m.stock_name if m.how == "stock" else "picked for this file")
    text = "%s (%s, estimate)" % (m.name, how)
    if m.freecad:
        f = m.freecad
        text += "; FreeCAD's card %s: kc1.1 %.0f N/mm2, mc %s, carbide %s m/min" % (
            m.stock_name, f["kc11"], "%.2f" % f["mc"] if f["mc"] is not None else "?",
            "%.0f" % f["vc_carbide"] if f["vc_carbide"] else "?")
    return text


if __name__ == "__main__":
    # self-test without FreeCAD: python presets.py
    p = get("Aluminium 6061-T6")
    assert p is not None, "built-in preset missing"
    assert fz_at(p, 4) == (0.006, 0.025)
    lo, hi = fz_at(p, 5)
    assert abs(lo - 0.007) < 1e-9 and abs(hi - 0.030) < 1e-9, (lo, hi)
    assert fz_at(p, 1) == (0.004, 0.012) and fz_at(p, 20) == (0.015, 0.060)
    assert fz_at(p, 0) is None and fz_at({}, 4) is None
    lo, hi = fz_at(p, 4, "fz_threadmill")                  # Harvey single form, about 0.016 at 4 mm
    assert lo == 0.005 and abs(hi - 0.0160) < 0.0005, (lo, hi)

    class _M:
        Name = "Aluminum-Generic"
        Properties = {"UnitCuttingForce": "641000 kg/(mm*s^2)", "ChipThicknessExponent": "0.27",
                      "KindOfMaterial": "Aluminium", "SurfaceSpeedCarbide": "3000 mm/s"}

    class _Kind(_M):
        Name = "Aluminum-Something"
    assert match(_M()) == "Aluminium 6061-T6"
    assert match(_Kind()) == "Aluminium 6061-T6"          # by kind
    cut = freecad_cutting(_M())
    assert abs(cut["kc11"] - 641) < 1e-6 and abs(cut["vc_carbide"] - 180) < 1e-6, cut
    print("presets self-test passed: %d preset(s): %s" % (len(load()), ", ".join(names())))
