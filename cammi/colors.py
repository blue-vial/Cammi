# Cammi - colors.py
# The palettes: how a value becomes a color, for the 3D path, the graphs, the legend bar, the trail and
# the stock view. One palette is in use at a time (chosen in the Settings tab, kept in FreeCAD's settings).
#
# A palette is a list of stops: (position, color). The position counts in limits: 0 = zero, 1.0 = the
# limit, 2.0 = twice the limit. Between stops the color runs smoothly; past the last stop it stays.
# "over": the colors above the limit, after a clear jump at the limit (as engineering programs do it:
# matplotlib's over color, ParaView's above-range color): one color, or its own stops from 1.0 up to
# OVER_RANGE. Viridis, Cividis and Turbo are their standard gradients, untouched, from 0 to the limit, with
# the magenta OVER_GRADIENT above it. A small overrun must be easy to see, so there is no smooth passage
# over the limit (tried: the limit inside one gradient; 26% over looked the same as the limit).
# A palette without "over" just keeps going with its own stops (Storm, up to OVER_RANGE).
# A TARGET is not a limit (chip thickness: 0.025 is a target, going over is fine, you tune
# each operation to be neither too high nor too low): the palette's normal range, unchanged, runs from 0 to
# TARGET_TOP x the target, so the target sits in the middle (Viridis: teal-green; under it blue to purple,
# above it green to yellow). No jump, no magenta; past TARGET_TOP it stays the last color.
# "dark_start": a palette that starts with a very dark color starts this far in on a dark graph, so low
# values stay visible against the dark background.
#
# The stop tables are meant to be edited: change a color or a position and restart Cammi (Refresh).

import bisect

import numpy as np

SETTINGS = "User parameter:BaseApp/Preferences/Mod/Cammi"      # Cammi's own settings
DEFAULT = "Viridis"
OVER_RANGE = 2.5            # how far past the limit the colors go on changing (in limits; = the graphs' top)
MAGENTA = "#ff00ff"
TARGET_TOP = 2.0            # a target sits in the middle of the palette: its top color = 2 x the target
AT_LIMIT = 0.005            # up to 0.5 % over the limit counts as on it (feeds and speeds are not set finer)


def is_over(value, limit):
    """Over the limit, beyond AT_LIMIT (the one test for the data column and the jumps; the graphs and the 3D
    view get values already set to the limit by GraphStack)."""
    return limit is not None and limit > 0 and value > limit * (1.0 + AT_LIMIT)


def round_up(value, digits=5):
    """A "highest" limit rounded up, never under the highest value (round() put 0.021154 at 0.02115)."""
    import math
    f = 10.0 ** digits
    return math.ceil(value * f - 1e-6) / f
# above the limit: bright magenta just over, darker up to 2.5 x the limit, so the 3D path shows how far
# over (it has no height, like the graphs). Magenta is in none of the gradients and matches the magenta
# marks (data column, Issues, graphs). It stops well before the dark purple at 0 of Viridis and Turbo.
OVER_GRADIENT = [(1.0, MAGENTA), (OVER_RANGE, "#a0008c")]

PALETTES = {
    # matplotlib's viridis: even steps in brightness, readable for color-blind people
    "Viridis": {
        "stops": [(i / 8.0, c) for i, c in enumerate(
            ("#440154", "#472c7a", "#3b528b", "#2c728e", "#21918c", "#28ae80", "#5ec962", "#addc30", "#fde725"))],
        "over": OVER_GRADIENT,
        "dark_start": 0.1,
    },
    # matplotlib's cividis: dark blue -> grey -> yellow, made to look the same with and without red-green
    # color blindness
    "Cividis": {
        "stops": [(i / 8.0, c) for i, c in enumerate(
            ("#00224e", "#123570", "#3b496c", "#575d6d", "#707173", "#8a8779", "#a69d75", "#c4b56c", "#fee838"))],
        "over": OVER_GRADIENT,
        "dark_start": 0.1,
    },
    # Google's turbo: a smooth rainbow (dark blue -> cyan -> green -> yellow -> orange -> dark red)
    "Turbo": {
        "stops": [(i / 14.0, c) for i, c in enumerate(
            ("#30123b", "#4145ab", "#4675ed", "#39a2fc", "#1bcfd4", "#24eca6", "#61fc6c", "#a4fc3b",
             "#d1e834", "#f3c63a", "#fe9b2d", "#f36315", "#d93806", "#b11901", "#7a0403"))],
        "over": OVER_GRADIENT,
        "dark_start": 0.1,
    },
    # Windy-style: blue -> teal -> green -> olive -> rust -> dark red (limit), then it keeps going:
    # pink -> purple -> blue-purple -> pale pink -> pale yellow. Which color sits at the limit and how the
    # stops are spread is to be tried in the addon.
    "Storm": {
        "stops": [(0.0, "#2c5ac8"), (0.2, "#2a8fb0"), (0.4, "#3aa65a"), (0.6, "#8f9a2e"), (0.8, "#b8612a"),
                  (1.0, "#b51f2e"), (1.2, "#d24f9a"), (1.5, "#8a3fb8"), (1.9, "#6a5ad0"), (2.2, "#f2d4e6"),
                  (2.5, "#f4eeb0")],
        "dark_start": 0.0,
    },
}
NAMES = ["Viridis", "Cividis", "Turbo", "Storm"]       # the order in the chooser


def _rgb(hex_color):
    h = hex_color.lstrip("#")
    return tuple(int(h[k:k + 2], 16) / 255.0 for k in (0, 2, 4))


class _Stops:
    """A list of stops, ready for numpy (pos, rgb) and for plain Python (pos_list, rgb_list)."""

    def __init__(self, stops):
        self.pos_list = [float(p) for p, _ in stops]
        self.rgb_list = [_rgb(c) for _, c in stops]
        self.pos = np.array(self.pos_list, dtype=np.float64)
        self.rgb = np.array(self.rgb_list, dtype=np.float64)

    def array(self, t):
        return np.stack([np.interp(t, self.pos, self.rgb[:, j]) for j in range(3)], axis=1)

    def one(self, t):
        pos, rgb = self.pos_list, self.rgb_list
        if t <= pos[0]:
            return rgb[0]
        i = bisect.bisect_right(pos, t)
        if i >= len(pos):
            return rgb[-1]
        p0, p1 = pos[i - 1], pos[i]
        f = (t - p0) / (p1 - p0) if p1 > p0 else 0.0
        a, b = rgb[i - 1], rgb[i]
        return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f)


class _Palette:
    def __init__(self, name, spec):
        self.name = name
        self.under = _Stops(spec["stops"])
        over = spec.get("over")
        if isinstance(over, str):
            over = [(1.0, over)]                # one color = flat over the limit
        self.over = _Stops(over) if over else None
        self.dark_start = float(spec.get("dark_start", 0.0))


_current = None
version = 0                 # goes up at every change of palette: pictures kept by the views know they are old


def _load():
    try:
        import FreeCAD
        name = FreeCAD.ParamGet(SETTINGS).GetString("Palette", DEFAULT)
    except Exception:
        name = DEFAULT
    return name if name in PALETTES else DEFAULT


def current():
    """The palette in use (loaded from FreeCAD's settings the first time)."""
    global _current
    if _current is None:
        name = _load()
        _current = _Palette(name, PALETTES[name])
    return _current


def name():
    return current().name


def set_palette(new_name):
    """Use the palette new_name from now on and keep it for the next start. Returns True if it changed.
    The views are not recolored here: the caller does that (GraphStack.recolor_all)."""
    global _current, version
    if new_name not in PALETTES or new_name == name():
        return False
    _current = _Palette(new_name, PALETTES[new_name])
    version += 1
    try:
        import FreeCAD
        FreeCAD.ParamGet(SETTINGS).SetString("Palette", new_name)
    except Exception:
        pass
    return True


def breaks_at_limit(target=False):
    """True when the palette jumps to its over colors at the limit (all but Storm). The graphs then keep
    the columns over the limit in their own color, instead of blending them with their neighbours.
    A target never jumps (it sits in the middle of the palette)."""
    return current().over is not None and not target


def dark_start():
    return current().dark_start


PREVIEW_LIMIT = 0.85          # the preview strip: 0 to the limit over this share, then over the limit to OVER_RANGE


def preview(palette_name, n):
    """n colors of the palette palette_name (in use or not), for a small strip in the chooser, like the
    color bar of an engineering plot: the palette from 0 to the limit over the first PREVIEW_LIMIT of the
    strip, then a short end from the limit to OVER_RANGE (what it does over the limit)."""
    pal = _Palette(palette_name, PALETTES[palette_name])
    k = np.arange(n) / float(max(1, n - 1))
    cut = PREVIEW_LIMIT
    t = np.where(k <= cut, k / cut, 1.0 + (k - cut) / (1.0 - cut) * (OVER_RANGE - 1.0))
    return _array(pal, t, 1.0)


def jumps_at_limit(palette_name):
    """True when the palette palette_name has its own over colors (a visible jump at the limit)."""
    return bool(PALETTES[palette_name].get("over"))


def colors_array(values, limit, target=False):
    """(r, g, b) 0..1 for many values at once: an array (n, 3) of float32. limit: a number or one per value.
    target: the line is a target, not a limit: the palette's normal range from 0 to TARGET_TOP x the target."""
    return _array(current(), values, limit, target)


def _array(pal, values, limit, target=False):
    """limit: one number, or one per value (per-tool limits)."""
    v = np.asarray(values, dtype=np.float64)
    lim = np.asarray(limit, dtype=np.float64)
    if lim.ndim == 0:
        t = v / limit if limit > 0 else np.where(v > limit, 1.0, 0.0)  # no limit: over = its first color
    else:
        pos = lim > 0
        t = np.where(pos, v / np.where(pos, lim, 1.0), np.where(v > lim, 1.0, 0.0))
    if target:
        return pal.under.array(np.clip(t / TARGET_TOP, 0.0, 1.0)).astype(np.float32)
    if pal.over is None:
        return pal.under.array(np.clip(t, 0.0, OVER_RANGE)).astype(np.float32)
    out = pal.under.array(np.clip(t, 0.0, 1.0))
    above = v > limit
    if above.any():
        out[above] = pal.over.array(np.clip(t[above], 1.0, OVER_RANGE))
    return out.astype(np.float32)


def color_for(v, limit, target=False):
    """(r, g, b) 0..1 for one value: the same colors as colors_array, in plain Python (the trail asks for
    a color per piece on every frame, so this one has to be quick)."""
    pal = current()
    t = v / limit if limit > 0 else (1.0 if v > limit else 0.0)
    if target:
        return pal.under.one(max(0.0, min(t / TARGET_TOP, 1.0)))
    if pal.over is not None and v > limit:
        return pal.over.one(min(max(t, 1.0), OVER_RANGE))
    return pal.under.one(max(0.0, min(t, OVER_RANGE if pal.over is None else 1.0)))
