# Cammi - forces.py
# cutting power, torque and force per piece, estimated with the Kienzle formula, and the
# spindle power of the machine. Data only, no windows.
#
# The Kienzle formula (the one tool makers use): kc = kc1.1 x hm^-mc (N/mm2), the force per mm2 of chip; a
# thin chip needs more force per mm2. hm = the mean chip thickness over the tooth's turn in the material:
# Cammi's chip thickness is the peak; the mean is a part of it that depends on the radial width (half for a
# light pass, 2/pi in a full slot).
#   power (W)   = kc x removal rate (mm3/min) / 60 000
#   torque (Nm) = power / spindle speed (rad/s)
#   force (N)   = torque / tool radius: the cutting force at the edge (the one that turns against the spindle)
# kc1.1 and mc: from FreeCAD's material card of the stock when it has them (you can edit them in FreeCAD's
# material editor), else from Cammi's material preset. No material: no estimates (0).
# The model leaves out: chatter, tool wear, the tool bending, the spindle's losses and its lower power at low
# rpm; it is one kc per material. It is an estimate: the graph names say so.
#
# Spindle power: the "Spindle power" field in the Settings tab when set, else FreeCAD's machine file of the
# job (Job.Machine: its spindle toolhead's max power), else unknown ("highest"). The power graph shows the
# power at the cutting edge, so its limit is the rated power times EFFICIENCY: part of the motor's power is lost as heat
# and friction before it reaches the cutter (the tool makers' power formulas, Sandvik's for one, divide the
# cutting power by the machine's efficiency, usually about 0.8). A 150 W spindle: 150 W x 0.8 = 120 W, so a cut
# needing 140 W shows as over the limit.
#
# Cost: a few multiplications per piece, worked out with the other values when the panel opens and when the
# material changes. Nothing while playing.

import math

SETTINGS = "User parameter:BaseApp/Preferences/Mod/Cammi"
HM_MIN = 0.002          # mm: thinner chips are counted as this thick (the formula runs away near 0)
HM_UNKNOWN = 0.02       # mm: the mean chip when the chip load is unknown (no rpm or flutes)

EFFICIENCY = 0.8        # share of the rated spindle power that reaches the cutting edge

_cut = None             # (kc11, mc, source) of the material in use, or None


def set_material(material):
    """The material of the job (presets.resolve): its Kienzle numbers for the estimates."""
    global _cut
    _cut = kienzle(material)


def kienzle(material):
    """(kc1.1, mc, source) or None: FreeCAD's card of the stock first, then the preset."""
    if material is None or material.preset is None:
        return None
    card = material.freecad
    if card and card.get("kc11"):
        mc = card.get("mc")
        return float(card["kc11"]), float(mc if mc is not None else material.preset.get("mc", 0.0)), \
            "FreeCAD's material card %s" % material.stock_name
    p = material.preset
    if p.get("kc11"):
        return float(p["kc11"]), float(p.get("mc", 0.0)), "Cammi's preset %s" % p.get("name", "")
    return None


def numbers():
    return _cut


def mean_share(ae, diameter):
    """Mean chip thickness / peak chip thickness for a radial width ae: the tooth is in the material over the
    angle phi (cos phi = 1 - 2 ae/D); the chip is fz sin(angle) there."""
    if ae is None or ae <= 0 or diameter <= 0:
        return 0.55
    x = min(ae / diameter, 1.0)
    phi = math.acos(max(-1.0, 1.0 - 2.0 * x))
    if phi < 1e-6:
        return 0.5
    mean = (1.0 - math.cos(phi)) / phi
    peak = math.sin(phi) if phi < math.pi / 2 else 1.0
    return mean / peak


def power(removal, chip, ae, diameter):
    """Cutting power (W) of a piece: removal rate (mm3/min), peak chip thickness (mm), radial width (mm)."""
    if _cut is None or removal <= 0:
        return 0.0
    kc11, mc, _ = _cut
    hm = chip * mean_share(ae, diameter) if chip > 0 else HM_UNKNOWN
    kc = kc11 * max(hm, HM_MIN) ** (-mc)
    return kc * removal / 60000.0


def torque(p, rpm):
    """N.m at the spindle for p watts."""
    return p * 60.0 / (2.0 * math.pi * rpm) if rpm > 0 else 0.0


def force(t, diameter):
    """N at the cutting edge for a torque t (N.m)."""
    return t / (diameter / 2000.0) if diameter > 0 else 0.0


# ---- spindle power ----

def setting_watts():
    try:
        import FreeCAD
        return max(0.0, FreeCAD.ParamGet(SETTINGS).GetFloat("SpindlePower", 0.0))
    except Exception:
        return 0.0


def save_setting_watts(watts):
    try:
        import FreeCAD
        FreeCAD.ParamGet(SETTINGS).SetFloat("SpindlePower", float(watts))
    except Exception:
        pass


def rated_power(machine):
    """(rated watts, where from); (0, "") when unknown."""
    w = setting_watts()
    if w > 0:
        return w, "Settings"
    name = getattr(machine, "name", "") if machine is not None else ""
    kw = float(getattr(machine, "spindle_kw", 0.0) or 0.0) if machine is not None else 0.0
    if kw > 0:
        return kw * 1000.0, "FreeCAD's machine %s" % name
    return 0.0, ""


def spindle_power(machine):
    """(watts at the cutting edge, source) for the power limit: the rated power x EFFICIENCY; (0, "") when
    unknown."""
    w, how = rated_power(machine)
    if w <= 0:
        return 0.0, ""
    return w * EFFICIENCY, "%g W rated in %s, x %g efficiency" % (w, how, EFFICIENCY)


if __name__ == "__main__":
    import types
    assert abs(mean_share(4.0, 4.0) - 2 / math.pi) < 1e-12
    assert abs(mean_share(1e-4, 4.0) - 0.5) < 1e-3
    m = types.SimpleNamespace(name="Test mill", spindle_kw=0.15)
    assert abs(spindle_power(m)[0] - 120.0) < 1e-9 or setting_watts() > 0
    assert spindle_power(types.SimpleNamespace(name="Test mill"))[0] == 0.0 or setting_watts() > 0
    mat = types.SimpleNamespace(preset={"name": "Al", "kc11": 641, "mc": 0.27}, freecad=None, stock_name="")
    set_material(mat)
    # 3000 mm3/min at a 0.025 mm mean chip: kc = 641 x 0.025^-0.27 = 1735 N/mm2 -> 87 W
    p = power(3000.0, 0.025 / mean_share(4.0, 4.0), 4.0, 4.0)
    assert abs(p - 641 * 0.025 ** -0.27 * 3000 / 60000) < 1e-9, p
    t = torque(p, 13000)
    print("3000 mm3/min, full slot, mean chip 0.025: %.1f W, %.3f N.m, %.1f N at a 4 mm tool" % (p, t, force(t, 4.0)))
    set_material(None)
    assert power(3000, 0.03, 4, 4) == 0.0
    print("forces self-test passed")
