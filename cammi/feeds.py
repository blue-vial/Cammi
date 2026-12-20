# Cammi - feeds.py
# The facts per operation for the Feeds tab (ui_feeds.py), and the experimental feed suggestion. Data only:
# no windows, no FreeCAD.
#
# Facts first (feeds and speeds advice depends on too many factors to publish as advice;
# Cammi's strength is what the simulation measures):
#   typical chip: the time-weighted median of the operation's measured chip thickness (the steady cut);
#   peak: the largest measured chip: the full-width moments (first pass, line turns, entries) always reach the
#     chip load (feed per tooth), whatever the stepover;
#   x target, the minimum, power (95 % of the cutting time at or under) against the spindle;
#   finishing passes (3D Surface, Waterline, Deburr, or a typical radial width at most FINISH_AE of the tool
#     diameter): their thin chip is chosen on purpose, so only the minimum (rubbing) counts for them.
# (A first version aimed 90 % of the time at the target: on a 10 % stepover ZigZag the full-width moments were
# more than 10 % of the time, so it slowed the whole operation for its corners. The median is the cut itself.)
#
# The experimental suggestion (Settings > Feeds, off by default): the feed for the target chip =
# feed x target / typical chip; for a finishing pass only when its chip is under the minimum, and then just to
# the minimum. Only the feed: chip thickness = feed / (rpm x flutes) x thinning(ae / D); rpm comes from the
# material's surface speed, ae and ap from the strategy and the machine (ap does not change the chip of a flat
# end mill). Then the checks:
#   1. over the machine's top feed: the top feed and a lower rpm (inside the surface speed and rpm ranges);
#   2. not even at the lowest such rpm: the stepover is too light (more ae or a smaller tool);
#   3. the power at the new feed over the spindle's limit: the feed at the limit, then reduce ap or ae (NOT a
#      lower feed: that thins the chip again, rubbing);
#   4. power well under the spindle (under ROOM_SHARE): room for more depth at the same chip, up to the
#      cutting edge; tool bending is not checked (Cammi has no bending model yet).
# Power at another feed and rpm, without simulating again: removal rate x feed factor, kc x chip factor^-mc.
# Cost: a few weighted medians per operation, worked out when the Feeds tab is shown after a change (ms).

import math
import types

import numpy as np

POWER_SHARE = 0.95      # the power checked against the spindle: this share of the cutting time at or under it
OK_BAND = 0.05          # within 5 % of the target: on target
PEAK_WARN = 2.0         # a peak over this many times the target is shown in the warning color
FEED_MATCH = 0.02       # pieces at the tool controller's feed (within 2 %): ramps at the vertical feed left out
FINISH_AE = 0.05        # a typical radial width at most this share of the diameter: a finishing pass
FINISH_KINDS = ("Surface", "Waterline", "Deburr")   # FreeCAD operation types that finish (their module name)
ROOM_SHARE = 0.5        # power under this share of the spindle: room for more depth (experimental hint)


def weighted_quantile(values, weights, q):
    """The value with share q of the total weight at or under it (values and weights: numpy arrays)."""
    if len(values) == 0:
        return 0.0
    order = np.argsort(values)
    v, w = values[order], weights[order]
    total = float(w.sum())
    if total <= 0:
        return float(np.quantile(v, q))
    k = int(np.searchsorted(np.cumsum(w), q * total, side="left"))
    return float(v[min(k, len(v) - 1)])


def rpm_range(diameter, vc, machine_min=0.0, machine_max=0.0):
    """(lowest, highest) rpm allowed: the material's surface speed range [low, high] m/min at this diameter,
    inside the machine's rpm range. 0 = not known."""
    lo = hi = 0.0
    if vc and len(vc) == 2 and diameter > 0:
        lo, hi = float(vc[0]) * 1000.0 / (math.pi * diameter), float(vc[1]) * 1000.0 / (math.pi * diameter)
    if machine_min > 0:
        lo = max(lo, machine_min)
    if machine_max > 0:
        hi = min(hi, machine_max) if hi > 0 else machine_max
    return lo, hi


def facts(chip, times, power, ae, ap, target, minimum, diameter, kind="", spindle_w=0.0):
    """What the simulation measured for one operation.
    chip, times, power, ae, ap: numpy arrays of its measured cutting pieces (mm, minutes, W, mm, mm);
    target, minimum: its tool's chip thickness target and minimum (0 = none); kind: FreeCAD's operation type
    ("Surface", "Pocket" ...); spindle_w: the power limit at the cutter (0 = unknown).
    Returns a namespace: status ("cut", "nocut", "notarget"), typical, peak, ratio, peak_ratio, under_min,
    finishing (bool) and why, power, spindle, ae, ap."""
    f = types.SimpleNamespace(status="nocut", typical=0.0, peak=0.0, ratio=0.0, peak_ratio=0.0, under_min=False,
                              finishing=False, why="", power=0.0, spindle=spindle_w, ae=0.0, ap=0.0,
                              target=target, minimum=minimum, on_target=False)
    if len(chip) == 0:
        return f
    f.typical = weighted_quantile(chip, times, 0.5)
    f.peak = float(chip.max())
    f.power = weighted_quantile(power, times, POWER_SHARE) if len(power) else 0.0
    good = ae > 0
    f.ae = weighted_quantile(ae[good], times[good], 0.5) if good.any() else 0.0
    good = ap > 0
    f.ap = weighted_quantile(ap[good], times[good], 0.5) if good.any() else 0.0
    if kind in FINISH_KINDS:
        f.finishing, f.why = True, "a %s operation" % kind
    elif diameter > 0 and 0 < f.ae <= FINISH_AE * diameter:
        f.finishing, f.why = True, "radial width %.2g mm, %d%% of the tool" % (f.ae, round(100 * f.ae / diameter))
    f.under_min = bool(minimum and minimum > 0 and f.typical < minimum)
    if not target or target <= 0:
        f.status = "notarget"
        return f
    f.status = "cut"
    f.ratio, f.peak_ratio = f.typical / target, f.peak / target
    f.on_target = abs(f.ratio - 1.0) <= OK_BAND
    return f


def suggest(f, feed, rpm, top_feed=0.0, rpm_low=0.0, mc=0.0, cutting_height=0.0):
    """The experimental feed for the target chip of one operation, from its facts f (facts()).
    Returns a namespace: feed, feed_new (= feed: no change), rpm, rpm_new, power_new, peak_new, aim
    ("target", "minimum" or ""), notes [(kind, text)] (kinds: "rpm", "light", "power", "room")."""
    s = types.SimpleNamespace(feed=feed, feed_new=feed, rpm=rpm, rpm_new=rpm, power_new=f.power, peak_new=f.peak,
                              aim="", notes=[])
    if f.status != "cut" or feed <= 0 or f.typical <= 0:
        return s
    if f.finishing:
        if not f.under_min:
            return s                             # a finishing pass above the minimum: its feed is not the chip's
        aim, s.aim = f.minimum, "minimum"
    else:
        if f.on_target:
            s.aim = "target"
            aim = None
        else:
            aim, s.aim = f.target, "target"
    if aim:
        want = feed * aim / f.typical            # the feed that puts the typical chip on the aim at this rpm
        new_feed, new_rpm = want, rpm
        # 1. over the machine's top feed: the top feed, and a lower rpm makes the same chip
        if top_feed > 0 and want > top_feed:
            new_feed = top_feed
            new_rpm = rpm * top_feed / want if rpm > 0 else rpm
            if rpm_low > 0 and new_rpm < rpm_low:
                # 2. not even at the lowest rpm allowed: the stepover is too light for this tool
                new_rpm = rpm_low
                reach = f.typical * (top_feed / feed) * (rpm / rpm_low)
                s.notes.append(("light", "even at %.0f mm/min and %.0f rpm the chip is %.3g: stepover too light, "
                                         "more ae or a smaller tool" % (top_feed, round(rpm_low, -2), reach)))
            else:
                s.notes.append(("rpm", "top feed %.0f reached: lower rpm to %.0f for the same chip"
                                % (top_feed, round(new_rpm, -2))))
        # 3. power at the new feed and rpm (removal rate x feed factor, kc x chip factor^-mc)
        f_feed = new_feed / feed
        f_chip = f_feed * (rpm / new_rpm if new_rpm > 0 else 1.0)
        power_new = f.power * f_feed * f_chip ** (-mc)
        if f.spindle > 0 and power_new > f.spindle and power_new > f.power:
            need = power_new
            limit_feed = feed * (f.spindle / f.power) ** (1.0 / max(1e-6, 1.0 - mc)) if f.power > 0 else feed
            new_feed, new_rpm = max(min(new_feed, limit_feed), min(feed, new_feed)), rpm
            f_feed = f_chip = new_feed / feed
            power_new = f.power * f_feed * f_chip ** (-mc)
            s.notes = [("power", "the %s needs %.0f W of %.0f: feed %.0f, then reduce ap or ae"
                        % (s.aim, need, f.spindle, new_feed))]
        s.feed_new, s.rpm_new, s.power_new, s.peak_new = new_feed, new_rpm, power_new, f.peak * f_chip
    # 4. room for more depth: same chip, power grows with the depth
    if (not f.finishing and f.spindle > 0 and 0 < s.power_new < ROOM_SHARE * f.spindle and f.ap > 0
            and not any(k == "power" for k, _ in s.notes)):
        deeper = f.ap * f.spindle * ROOM_SHARE / s.power_new
        cap = ""
        if cutting_height > 0:
            deeper = min(deeper, cutting_height)
            cap = ", the cutting edge is %.3g mm" % cutting_height
        if deeper > f.ap * 1.2:
            s.notes.append(("room", "power %.0f W of %.0f: room for more depth (%.2g mm now, %.2g mm at half the "
                                    "spindle%s); tool bending is not checked"
                            % (s.power_new, f.spindle, f.ap, deeper, cap)))
    return s


if __name__ == "__main__":
    # self-test: python feeds.py
    assert weighted_quantile(np.array([1.0, 2.0, 3.0, 4.0]), np.ones(4), 0.5) == 2.0
    assert weighted_quantile(np.array([1.0, 2.0]), np.array([1.0, 9.0]), 0.5) == 2.0
    one = np.ones

    def mk(chip, n=10, power=10.0, ae=0.4, ap=1.0, target=0.025, minimum=0.006, kind="", spindle=120.0, peak=None):
        c = np.full(n, chip)
        if peak is not None:
            c[: max(1, n // 5)] = peak                   # 20 % of the time at full width (first pass, turns)
        return facts(c, one(n), np.full(n, power), np.full(n, ae), np.full(n, ap), target, minimum, 4.0, kind,
                     spindle)

    # 10 % stepover ZigZag: typical 0.0194, 20 % of the time at the full chip load 0.0323
    f = mk(0.0194, peak=0.0323)
    assert f.typical == 0.0194 and f.peak == 0.0323 and not f.finishing and abs(f.ratio - 0.776) < 1e-9, f
    s = suggest(f, 420.0, 13000.0, mc=0.27)
    assert abs(s.feed_new - 420 * 0.025 / 0.0194) < 1e-9 and s.feed_new > 420, s          # faster, not slower
    assert abs(s.peak_new - 0.0323 * 0.025 / 0.0194) < 1e-9
    assert s.notes and s.notes[-1][0] == "room", s.notes                                  # 10 W of 120
    # on target: no change
    assert suggest(mk(0.0251), 400.0, 13000.0).feed_new == 400
    # finishing by type above the minimum: no change; under it: just to the minimum
    f = mk(0.008, kind="Surface")
    assert f.finishing and suggest(f, 600.0, 13000.0).feed_new == 600
    f = mk(0.002, kind="Waterline")
    s = suggest(f, 600.0, 13000.0)
    assert s.aim == "minimum" and abs(s.feed_new - 600 * 0.006 / 0.002) < 1e-9, s
    # finishing by radial width: 0.1 mm on a 4 mm tool
    assert mk(0.01, ae=0.1).finishing and not mk(0.01, ae=0.4).finishing
    # over the top feed: top feed, lower rpm; not even then: stepover too light
    s = suggest(mk(0.005), 1000.0, 13000.0, top_feed=4000.0, rpm_low=8000.0)
    assert s.feed_new == 4000 and abs(s.rpm_new - 13000 * 4000 / 5000) < 1e-9 and s.notes[0][0] == "rpm", s
    s = suggest(mk(0.0015), 1000.0, 13000.0, top_feed=4000.0, rpm_low=12000.0)
    assert s.rpm_new == 12000 and s.notes[0][0] == "light", s
    # power: the target would need more than the spindle -> the feed at the limit, reduce ap or ae
    s = suggest(mk(0.0125, power=100.0), 400.0, 13000.0, mc=0.27)
    assert s.notes[-1][0] == "power" and abs(s.power_new - 120.0) < 1e-6 and 400 < s.feed_new < 800, s
    # room for depth capped by the cutting edge
    s = suggest(mk(0.025, power=5.0, ap=1.0), 400.0, 13000.0, cutting_height=6.0)
    assert s.notes[-1][0] == "room" and "6 mm" in s.notes[-1][1], s.notes
    # no target, no cutting
    assert mk(0.01, target=0.0).status == "notarget"
    assert facts(np.zeros(0), np.zeros(0), np.zeros(0), np.zeros(0), np.zeros(0), 0.025, 0.006, 4.0).status == "nocut"
    lo, hi = rpm_range(4.0, [150, 400], 2000, 13000)
    assert abs(lo - 150000 / (math.pi * 4)) < 1e-9 and hi == 13000
    print("feeds self-test passed")
