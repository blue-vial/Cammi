# Cammi - drill_cycles.py
# FreeCAD's drilling operation writes canned cycles (G81, G82, G83, G73, G85), one command per hole,
# which the simulation does not read. Here each is expanded into the plain moves the machine makes, the way
# FreeCAD's own expander does (Path/Post/DrillCycleExpander.py, LinuxCNC's rules):
#   - start: below R first a rapid up to R; a rapid to the hole's X, Y at the height the tool is at; a rapid
#     down to R;
#   - G81: feed to Z, rapid out; G82: the same with a dwell (G4 P, seconds) at the bottom;
#   - G83 (peck): feed one peck (Q) deeper, rapid out to R, rapid back to 5 % of Q above the last depth, ...;
#   - G73 (chip breaking): feed one peck deeper, rapid up 5 % of Q, ...; at the bottom rapid out to R;
#   - G85 (boring / reaming): feed to Z, feed back up to R;
#   - then out to the return height: G98 (the default) the height before the cycle (at least R), G99 R.
#     FreeCAD puts the mode on each cycle command (annotation RetractMode); G98 / G99 commands set it too.
#   - L repeats the cycle (absolute coordinates: the same hole again).
# The operation's own commands stay as they are (G-code tab, Issues): each expanded move keeps the number of
# the command it comes from (index_of).
# Cost: nothing for operations without a cycle (has_cycles); a few moves per hole otherwise.

CYCLES = ("G73", "G81", "G82", "G83", "G85")
PECK_CLEAR = 0.05      # re-approach / chip-break height, as a part of the peck (FreeCAD's expander)


def has_cycles(cmds):
    return any(name in CYCLES for name, _ in cmds)


def expand(cmds, modes=None):
    """cmds: [(name, params)], feeds in mm/min. modes: per command its RetractMode ("G98" / "G99" / None).
    Returns (new commands, index_of: for each new command the number of the command it comes from)."""
    out, index_of = [], []
    x = y = z = None
    mode = "G98"

    def emit(i, name, params):
        out.append((name, params))
        index_of.append(i)

    for i, (name, params) in enumerate(cmds):
        if modes is not None and i < len(modes) and modes[i] in ("G98", "G99"):
            mode = modes[i]
        if name in ("G98", "G99"):
            mode = name
            continue
        if name == "G80":
            continue
        if name not in CYCLES:
            emit(i, name, params)
            if name.startswith("G"):
                x, y, z = params.get("X", x), params.get("Y", y), params.get("Z", z)
            continue
        hx, hy = params.get("X", x), params.get("Y", y)
        bottom, r = params.get("Z"), params.get("R")
        if hx is None or hy is None or bottom is None or r is None or r < bottom:
            emit(i, name, params)                 # not a usable cycle: left as it is (read as nothing)
            continue
        feed = {"F": params["F"]} if "F" in params else {}
        start_z = z if z is not None else r
        back = max(start_z, r) if mode == "G98" else r
        q = float(params.get("Q", 0.0) or 0.0)
        for _ in range(max(1, int(params.get("L", 1) or 1))):
            if z is None or z < r:
                z = r
                emit(i, "G0", {"X": x if x is not None else hx, "Y": y if y is not None else hy, "Z": r})
            if (x, y) != (hx, hy):
                x, y = hx, hy
                emit(i, "G0", {"X": x, "Y": y, "Z": z})
            if z != r:
                z = r
                emit(i, "G0", {"X": x, "Y": y, "Z": z})
            if name in ("G83", "G73") and q > 0:
                depth = r
                while depth > bottom + 1e-9:
                    nxt = max(depth - q, bottom)
                    if name == "G83" and depth != r:
                        emit(i, "G0", {"X": x, "Y": y, "Z": depth + q * PECK_CLEAR})
                    emit(i, "G1", dict({"X": x, "Y": y, "Z": nxt}, **feed))
                    if name == "G83" or nxt <= bottom + 1e-9:
                        emit(i, "G0", {"X": x, "Y": y, "Z": r})
                    else:
                        emit(i, "G0", {"X": x, "Y": y, "Z": nxt + q * PECK_CLEAR})
                    depth = nxt
                z = r
            else:
                emit(i, "G1", dict({"X": x, "Y": y, "Z": bottom}, **feed))
                if name == "G82" and float(params.get("P", 0.0) or 0.0) > 0:
                    emit(i, "G4", {"P": float(params["P"])})
                if name == "G85":
                    emit(i, "G1", dict({"X": x, "Y": y, "Z": r}, **feed))
                    z = r
                else:
                    z = bottom
            if z != back:
                z = back
                emit(i, "G0", {"X": x, "Y": y, "Z": z})
    return out, index_of


if __name__ == "__main__":
    # self-test: python -m cammi.drill_cycles
    base = [("G0", {"Z": 10.0}), ("G0", {"X": 5.0, "Y": 5.0})]
    out, idx = expand(base + [("G81", {"X": 5.0, "Y": 5.0, "Z": -3.0, "R": 2.0, "F": 60.0})])
    assert out[2:] == [("G0", {"X": 5.0, "Y": 5.0, "Z": 2.0}), ("G1", {"X": 5.0, "Y": 5.0, "Z": -3.0, "F": 60.0}),
                       ("G0", {"X": 5.0, "Y": 5.0, "Z": 10.0})], out
    assert idx == [0, 1, 2, 2, 2], idx
    out, _ = expand(base + [("G83", {"X": 8.0, "Y": 5.0, "Z": -4.0, "R": 2.0, "Q": 3.0, "F": 60.0})], ["G99"] * 3)
    zs = [(n, p["Z"]) for n, p in out[2:]]
    assert zs == [("G0", 10.0), ("G0", 2.0), ("G1", -1.0), ("G0", 2.0), ("G0", -1.0 + 0.15), ("G1", -4.0),
                  ("G0", 2.0)], zs                                   # G99: ends at R
    out, _ = expand(base + [("G73", {"Z": -4.0, "R": 2.0, "Q": 3.0})])
    zs = [(n, round(p["Z"], 3)) for n, p in out[2:]]
    assert zs == [("G0", 2.0), ("G1", -1.0), ("G0", -0.85), ("G1", -4.0), ("G0", 2.0), ("G0", 10.0)], zs
    out, _ = expand(base + [("G82", {"Z": -1.0, "R": 2.0, "P": 0.5}), ("G85", {"Z": -1.0, "R": 2.0, "F": 30.0})])
    names = [n for n, _ in out[2:]]
    assert names == ["G0", "G1", "G4", "G0", "G0", "G1", "G1", "G0"], names
    assert not has_cycles(base) and expand(base)[0] == base
    print("drill cycles self-test passed")
