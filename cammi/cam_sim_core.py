"""
cam_sim_core.py  -  the material removal simulation of Cammi.

This file knows NOTHING about FreeCAD. It only does maths:

  1. It keeps a "height grid" of the stock: a flat grid of small squares
     (cells), each remembering how high the material is there.
  2. For every cutting move it slides a round flat endmill along the move.
     Wherever the tool bottom is lower than the material, the material is
     lowered to the tool bottom, and we add up the removed volume.
  3. For each short piece of path it reports:
        engagement   (mm2)    = removed volume / path length
                                (the cross-section of the chip being cut)
        removal rate (mm3/min) = removed volume / time
                                = engagement * feed

Units used in this file: mm, minutes, feed in mm/min.
(FreeCAD gives feed in mm/s: data_builder.py multiplies it by 60.)

A "command" is a tuple: (name, params), for example
    ("G1", {"X": 30.0, "F": 500.0})
Missing X/Y/Z mean "stay where you are", exactly like G-code.

Self-test:   python cam_sim_core.py
"""

import math
import zlib
from dataclasses import dataclass, field

import numpy as np

CORE_VERSION = 14  # the version of this core, shown in the Report view
HIT_VOLUME_MIN = 0.05   # mm3: a rapid that would remove more than this hit material
HIT_MARGIN = 0.1        # mm: ignore the outer rim of the tool when checking rapids, so a rapid that
                        # only brushes a wall (path rounding, grid cells) is not reported

BODY_TOL = 0.05         # mm: the holder or shank must reach this far into the material to count as a collision
BODY_CELL = 0.25        # mm: the holder check samples the stock grid at least this coarsely (cheaper)
BODY_STEP = 0.05        # mm: radius step of the holder's underside table
DEEP_TOL = 0.05         # mm: the cutter must remove material this far above its cutting edge to count as too deep
# material in layers. A tool with a top (Cutter.has_top: a thread mill's head) cuts a groove and leaves the
# material above it, which one height per spot cannot hold. Where such a tool cuts, the grid gets TILES of
# TILE x TILE spots that keep every piece of material along Z ([bottom, top] each, up to K per spot, more on
# demand); everywhere else the grid stays one height per spot and today's code runs unchanged (no slower).
# h stays the top of the highest piece (the surface the stock view draws, the rapid and holder checks use).
TILE = 64
TILE_LAYERS = 8         # pieces per spot a new tile starts with (doubled when a spot needs more)
BASE_LO = -1.0e6        # the bottom of the first piece: as the height grid, no stock bottom
TOP_STEP = 0.25         # mm: a tool with a top is placed this often along a move (others: every cell). The thread
                        # mill's head is round in plan: at 0.25 mm the ridges between two places are under 0.005 mm

# how the tool meets the material, measured per piece (for chip thickness). The grid only knows
# which cell centres a cut reached, so a wall's place is known to a cell (0.1-0.2 mm): far too coarse for a
# small stepover. Instead the edge of the tool is tested against the exact paths of the earlier cuts (each
# piece keeps its segments and its cutter): a point on the edge is in material unless an earlier cut swept
# over it at or below the tool's height. The grid only says which earlier cuts are near.
MEASURE_ENGAGEMENT = True
ENGAGE_SAMPLES = 48     # points across the tool's width on its leading half (first look)
ENGAGE_FINE = 24        # more points between two of them where the material starts or ends
ENGAGE_TOL = 0.01       # mm: material must stand this far above the tool's level to count
ENGAGE_SIMPLIFY = 0.002  # mm: a finished piece is kept as fewer segments, at most this far from its path
ENGAGE_3D_ALONG = 16     # rounded / pointed tools: points up the tool's outline (tip to the cut depth) ...
ENGAGE_3D_AROUND = 36    # ... times this many around it
ENGAGE_3D_FINE = 15      # the fine grid around the best point: this many steps along and around
ENGAGE_WALL_TRIES = 8   # a piece that finds nothing (or only the wall beside the tool) stops looking after this many moves
ENGAGE_DOWN_VOL = 1e-3   # mm3: a move going down keeps its measurement only when it removes more than this

RAPID = ("G0", "G00")
LINE = ("G1", "G01")
ARC_CW = ("G2", "G02")
ARC_CCW = ("G3", "G03")


class Cutter:
    """The shape of the bottom of a rotating tool, seen from the side.

    height(r) = how far the tool surface is above the tool tip at distance
    r from the tool axis. A flat endmill is 0 everywhere. Kinds:
      flat       flat endmill
      ball       ball end: a half circle
      bull       bull nose: flat middle, rounded corners (corner_radius)
      cone       chamfer / V-bit: tip_diameter and half_angle_deg
      taper_ball ball tip (ball_radius) that blends into a cone
      table      measured profile: table = (radii, heights)
      thread     thread mill: a V head (half_angle, flat crest at the tip of the V) on a neck
                 (neck_radius); the head has a TOP as well (top(r)), so it cuts a groove and leaves the
                 material above it: the stock keeps it in layers (HeightGridSim, tiles)
    """

    def __init__(self, diameter, kind="flat", corner_radius=0.0,
                 tip_diameter=0.0, half_angle_deg=45.0, ball_radius=None,
                 table=None, name="", neck_radius=0.0, crest=0.0, neck_checked=True):
        self.diameter = float(diameter)
        self.radius = self.diameter / 2.0
        self.kind = kind
        self.name = name
        self.corner_radius = min(float(corner_radius), self.radius)
        self.tip_radius = max(0.0, float(tip_diameter)) / 2.0
        self.half_angle = math.radians(half_angle_deg)
        self.ball_radius = (float(ball_radius) if ball_radius
                            else self.radius)
        if table is not None:
            self.table_r = np.asarray(table[0], dtype=float)
            self.table_h = np.maximum.accumulate(
                np.asarray(table[1], dtype=float))
        self.neck_radius = min(max(0.0, float(neck_radius)), self.radius)
        self.crest = max(0.0, float(crest))
        self.neck_checked = bool(neck_checked)   # False: the neck's size is not known (no neck warning)
        if kind == "thread":
            # head centre above the tip: half the head's height at the neck
            self._hc = self.crest / 2.0 + (self.radius - self.neck_radius) * math.tan(self.half_angle)
            self.head_height = 2.0 * self._hc        # the top of the head at the neck: above it only the neck
        if kind in ("cone", "taper_ball", "thread") and not 0 < self.half_angle < math.pi / 2:
            raise ValueError("tool angle must be between 0 and 180 degrees")

    @property
    def flat(self):
        return self.kind == "flat"

    @property
    def has_top(self):
        """True for a tool that cuts only a band at some distances from its axis (a thread mill's head)."""
        return self.kind == "thread"

    def top(self, r):
        """How high the tool reaches above its tip at distance r (inf: it goes up for ever, the neck / shank).
        Only for has_top tools."""
        hh = self.crest / 2.0 + (self.radius - np.minimum(r, self.radius)) * math.tan(self.half_angle)
        return np.where(r <= self.neck_radius, np.inf, self._hc + hh)

    def height(self, r):
        r = np.minimum(r, self.radius)
        k = self.kind
        if k == "flat":
            return np.zeros_like(r)
        if k == "ball":
            R = self.radius
            return R - np.sqrt(np.maximum(R * R - r * r, 0.0))
        if k == "bull":
            Rc = self.corner_radius
            d = np.maximum(r - (self.radius - Rc), 0.0)
            return Rc - np.sqrt(np.maximum(Rc * Rc - d * d, 0.0))
        if k == "cone":
            return np.maximum(r - self.tip_radius, 0.0) / math.tan(self.half_angle)
        if k == "taper_ball":
            rho, a = self.ball_radius, self.half_angle
            rt, zt = rho * math.cos(a), rho * (1.0 - math.sin(a))
            sphere = rho - np.sqrt(np.maximum(rho * rho - r * r, 0.0))
            return np.where(r <= rt, sphere, zt + (r - rt) / math.tan(a))
        if k == "table":
            return np.interp(r, self.table_r, self.table_h)
        if k == "thread":
            hh = self.crest / 2.0 + (self.radius - r) * math.tan(self.half_angle)
            return np.where(r <= self.neck_radius, 0.0, np.maximum(self._hc - hh, 0.0))
        raise ValueError("unknown cutter kind " + str(k))


@dataclass
class Rapid:
    """One rapid (G0) move, checked against the stock at that moment."""
    op: str
    p0: tuple
    p1: tuple
    rec_index: int = 0          # number of cutting pieces finished before it
    hit_volume: float = 0.0     # mm3 the tool would have cut at the worst spot
    hit_point: tuple = None     # where that worst spot is
    cmd_index: int = -1         # which command of the operation (0 = first)
    bite: float = 0.0           # mm: how far the tool edge reaches into material at the worst spot
    bite_floor: bool = False    # True: the tool tip itself is below the surface (plunge / floor)

    @property
    def hit(self):
        return self.hit_volume > HIT_VOLUME_MIN


@dataclass
class Record:
    """One short piece of the toolpath and what it removed."""
    op: str
    points: list = field(default_factory=list)  # [(x, y, z), ...] polyline
    length: float = 0.0   # mm, 3D length
    volume: float = 0.0   # mm3 removed along this piece
    feed: float = 0.0     # mm/min
    cutter: object = None  # the Cutter that made this piece
    info: dict = field(default_factory=dict)  # tool name, rpm, flutes ...
    cmd_first: int = -1   # first command of the operation this piece comes from (0 = first)
    cmd_last: int = -1    # last command it comes from (short commands are merged into one piece)
    seg_cmds: list = field(default_factory=list)  # command number of each part: part k lies between points[k] and points[k+1]
    # how the tool met the material (measured at the first part of the piece that cuts; -1 = not measured:
    # plunges, straight-down moves, or the measuring switched off)
    ap: float = -1.0      # axial depth, mm: from the tool tip up to the highest material it meets
    ae: float = -1.0      # radial width, mm: how wide the cut is across the direction of travel
    engage: float = -1.0  # chip thickness / chip load, 0..1: 1 = the full chip load (from half the diameter on)
    # on an arc (G2 / G3) the cutting edge runs faster or slower than the tool centre, whose speed the
    # feed is: inside a hole faster (up to D / (D - d)), round a boss slower. The chip thickness is multiplied by
    # this (1 = a straight move, or not measured); the chip load stays the programmed feed per tooth.
    edge: float = 1.0

    @property
    def time_min(self):
        return self.length / self.feed if self.feed > 0 else 0.0

    @property
    def engagement(self):
        """Chip cross-section in mm2."""
        return self.volume / self.length if self.length > 0 else 0.0

    @property
    def removal_rate(self):
        """mm3 per minute."""
        t = self.time_min
        return self.volume / t if t > 0 else 0.0


def edge_factor(spans_away, r, rp, n=17):
    """How much thicker (> 1) or thinner (< 1) the chip is on an arc than on a straight move, for a
    flat tool of radius r whose centre runs on a circle of radius rp. spans_away: the material across the
    tool, as (s0, s1) offsets from the tool's centre line, positive AWAY from the arc's centre. An edge point
    at offset s runs on a circle of radius sqrt(r^2 + rp^2 + 2 rp s) round the arc's centre while the tool
    centre runs on rp: its feed per tooth is that many times the programmed one. The chip there is that times
    sqrt(1 - (s / r)^2) (the share of a straight cut). Returns the peak of the product over the material
    divided by the peak of the straight share (the engage Cammi measures): 1 when it cannot tell."""
    if rp <= 1e-3 or r <= 0 or not spans_away:
        return 1.0
    best_arc, best_line = 0.0, 0.0
    for s0, s1 in spans_away:
        ss = np.linspace(max(s0, -r), min(s1, r), n)
        if s0 <= 0.0 <= s1:
            ss = np.append(ss, 0.0)
        line = np.sqrt(np.maximum(1.0 - (ss / r) ** 2, 0.0))
        arc = line * np.sqrt(np.maximum(r * r + rp * rp + 2.0 * rp * ss, 0.0)) / rp
        best_arc = max(best_arc, float(arc.max()))
        best_line = max(best_line, float(line.max()))
    return best_arc / best_line if best_line > 1e-9 else 1.0


def _simplify(pts, tol):
    """Fewer points along a polyline, none of the dropped ones further than tol from it
    (Douglas-Peucker). pts: list of (x, y, z). Returns a list of indices to keep."""
    keep = [0, len(pts) - 1]
    stack = [(0, len(pts) - 1)]
    pts = np.asarray(pts, dtype=float)
    while stack:
        i, j = stack.pop()
        if j - i < 2:
            continue
        a, b = pts[i], pts[j]
        mid = pts[i + 1:j]
        ab = b - a
        l2 = float(ab @ ab)
        if l2 < 1e-18:
            off = mid - a
        else:
            t = np.minimum(np.maximum((mid - a) @ ab / l2, 0.0), 1.0)
            off = mid - (a + t[:, None] * ab)
        dd = np.sqrt((off * off).sum(axis=1))
        k = int(np.argmax(dd))
        if dd[k] > tol:
            m = i + 1 + k
            keep.append(m)
            stack += [(i, m), (m, j)]
    return sorted(set(keep))


def finish(steps):
    """Run a generator to its end; returns what it returns."""
    while True:
        try:
            next(steps)
        except StopIteration as e:
            return e.value


def _dist(a, b):
    return math.sqrt((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2 + (b[2] - a[2]) ** 2)


def _lerp(a, b, t):
    return (a[0] + (b[0] - a[0]) * t,
            a[1] + (b[1] - a[1]) * t,
            a[2] + (b[2] - a[2]) * t)


def stamp_cost(radius, cell):
    """About how long one stamp of a tool takes, compared with a very small tool: a big tool covers more cells."""
    return 1.0 + (2.0 * radius / cell) ** 2 / 7000.0


def line_points(p0, p1, seg_len):
    """Straight line cut into pieces no longer than seg_len."""
    n = max(1, int(math.ceil(_dist(p0, p1) / seg_len)))
    return [_lerp(p0, p1, i / n) for i in range(n + 1)]


def arc_points(p0, p1, i, j, ccw, seg_len):
    """
    Arc (or helix, if Z changes) as a list of points.
    I and J are the centre offset from the START point (G-code rule).
    ccw=True is G3, ccw=False is G2.
    """
    cx, cy = p0[0] + i, p0[1] + j
    r0 = math.hypot(i, j)
    r1 = math.hypot(p1[0] - cx, p1[1] - cy)
    a0 = math.atan2(p0[1] - cy, p0[0] - cx)
    a1 = math.atan2(p1[1] - cy, p1[0] - cx)
    two_pi = 2 * math.pi
    if ccw:
        sweep = (a1 - a0) % two_pi
    else:
        sweep = -((a0 - a1) % two_pi)
    # start and end at the same XY = a full circle
    if math.hypot(p1[0] - p0[0], p1[1] - p0[1]) < 1e-6:
        sweep = two_pi if ccw else -two_pi
    arc_len = abs(sweep) * (r0 + r1) / 2
    n = max(1, int(math.ceil(arc_len / seg_len)))
    pts = []
    for k in range(n + 1):
        t = k / n
        a = a0 + sweep * t
        r = r0 + (r1 - r0) * t
        pts.append((cx + r * math.cos(a),
                    cy + r * math.sin(a),
                    p0[2] + (p1[2] - p0[2]) * t))
    pts[0] = tuple(p0)
    pts[-1] = tuple(p1)
    return pts


@dataclass
class BodyHit:
    """One spot where the part of the tool that does not cut (holder, or a shank wider than the cutter)
    runs into the stock."""
    op: str
    rec_index: int      # the piece (record) being cut
    point: tuple        # tool tip (x, y, z)
    depth: float        # mm: how far the holder / shank reaches into the material there
    part: str           # "holder" or "shank"
    cmd_index: int = -1


@dataclass
class DeepHit:
    """One piece where the cutter removes material above the top of its cutting edge (the part above the
    flutes does not cut: it rubs)."""
    op: str
    rec_index: int      # the piece (record) being cut
    point: tuple        # tool tip (x, y, z) at the worst spot
    depth: float        # mm: how far above the cutting edge material was removed
    part: str = "cutting edge"
    cmd_index: int = -1


class Body:
    """The non-cutting part of the tool, as an underside: for every radius from the tool axis, how far
    above the tip its lowest material is (inf = nothing there).
      shank:  only when it is wider than the cutter, from the top of the cutting edge (cut_h) up; where it
              is no wider, the cutter has cleared the way already
      holder: its outline ((radius, height) points above the face the tool leaves it), from the stickout up
    """

    def __init__(self, cutter_radius, cut_h=0.0, shank_d=0.0, stickout=0.0, holder_profile=None):
        self.shank_r = shank_d / 2.0 if (cut_h > 0 and shank_d / 2.0 > cutter_radius + 1e-6) else 0.0
        self.cut_h = float(cut_h)
        self.stickout = float(stickout)
        self.table = None
        if holder_profile and stickout > 0:
            pts = [(float(r), float(z)) for r, z in holder_profile]
            rmax = max(r for r, _ in pts)
            ds = np.arange(0.0, rmax + BODY_STEP, BODY_STEP)
            under = np.full(ds.shape, np.inf)
            # the lowest crossing of the outline with each radius enters the holder: that is its underside.
            # Vertical edges are skipped: their ends are the ends of the edges next to them.
            for (r1, z1), (r2, z2) in zip(pts, pts[1:] + pts[:1]):
                if abs(r2 - r1) < 1e-9:
                    continue
                lo, hi = min(r1, r2), max(r1, r2)
                m = (ds >= lo - 1e-9) & (ds <= hi + 1e-9)
                z = z1 + (ds[m] - r1) * (z2 - z1) / (r2 - r1)
                under[m] = np.minimum(under[m], z)
            self.table = under + self.stickout
            self.holder_r = rmax
        self.rmax = max(self.shank_r, self.holder_r if self.table is not None else 0.0)
        lows = []
        if self.shank_r > 0:
            lows.append(self.cut_h)
        if self.table is not None:
            lows.append(float(self.table.min()))
        self.zmin = min(lows) if lows else math.inf      # the lowest point of the body above the tip

    @property
    def empty(self):
        return self.rmax <= 0 or not math.isfinite(self.zmin)

    def underside(self, d):
        """For distances d (array, mm from the axis): (height of the lowest body material above the tip,
        True where that is the shank)."""
        h_holder = np.full(d.shape, np.inf)
        if self.table is not None:
            idx = np.minimum((d / BODY_STEP + 0.5).astype(np.int64), len(self.table) - 1)
            h_holder = np.where(d <= self.holder_r + 1e-9, self.table[idx], np.inf)
        h_shank = np.where(d <= self.shank_r, self.cut_h, np.inf) if self.shank_r > 0 else np.full(d.shape, np.inf)
        return np.minimum(h_holder, h_shank), h_shank <= h_holder


@dataclass
class Violation:
    """A stretch of the toolpath that is over the limit (one or several
    pieces in a row, close together)."""
    i0: int            # first and last piece (record index) of the stretch
    i1: int
    op: str
    tool: str
    t0: float          # cutting minutes at the start and end
    t1: float
    seconds: float     # how long the stretch lasts
    length: float      # mm of path
    pieces: int        # number of pieces in the stretch
    over_pieces: int   # how many of them are over the limit
    peak: float        # highest value
    peak_index: int    # the piece with the highest value
    ratio: float       # peak / limit
    point: tuple       # where the highest piece starts (x, y, z)
    kind: str          # "cut" or "ramp/plunge"


def find_violations(records, values, limit, gap=2):
    """Group pieces over the limit into stretches. Pieces over the limit that
    are at most `gap` pieces apart (in the same operation and tool) belong to
    one stretch. Returns a list of Violation in program order. limit: one number, or one per piece (a
    limit per tool); ratio = how far over its own limit the worst piece is."""
    n = len(records)
    lims = list(limit) if hasattr(limit, "__len__") else [limit] * n
    starts, t = [], 0.0
    for r in records:
        starts.append(t)
        t += r.time_min
    ends = [s + r.time_min for s, r in zip(starts, records)]

    runs = []                       # [first, last] of consecutive over pieces
    i = 0
    while i < n:
        if values[i] > lims[i]:
            j = i
            while j + 1 < n and values[j + 1] > lims[j + 1]:
                j += 1
            runs.append([i, j])
            i = j + 1
        else:
            i += 1

    merged = []
    for run in runs:
        if merged:
            prev = merged[-1]
            same = (records[prev[1]].op == records[run[0]].op and
                    records[prev[1]].info.get("label") == records[run[0]].info.get("label"))
            if same and run[0] - prev[1] - 1 <= gap:
                prev[1] = run[1]
                continue
        merged.append(list(run))

    out = []
    for i0, i1 in merged:
        span = range(i0, i1 + 1)
        pk = max(span, key=lambda k: values[k] / lims[k] if lims[k] > 0 else values[k])
        rec = records[pk]
        p0, p1 = rec.points[0], rec.points[-1]
        kind = "cut"
        if rec.length > 0 and abs(p1[2] - p0[2]) / rec.length > 0.3:
            kind = "ramp/plunge"
        out.append(Violation(
            i0=i0, i1=i1, op=rec.op, tool=rec.info.get("label", ""),
            t0=starts[i0], t1=ends[i1],
            seconds=(ends[i1] - starts[i0]) * 60.0,
            length=sum(records[k].length for k in span),
            pieces=i1 - i0 + 1,
            over_pieces=sum(1 for k in span if values[k] > lims[k]),
            peak=values[pk], peak_index=pk,
            ratio=values[pk] / lims[pk] if lims[pk] > 0 else 0.0,
            point=tuple(p0), kind=kind))
    return out


# False (normal): short commands are merged into pieces of about seg_len. Every piece remembers which
# command each of its parts comes from (Record.seg_cmds), so the G-code tab can still show the exact command.
# True: a piece never covers more than one command. That gives about twice as many pieces, and the
# short ones (a 0.2 mm plunge, for example) show their real, much higher removal rate instead of being
# averaged with the cut that follows. On a test job: highest removal rate 1517 -> 3945 mm3/min.
ONE_PIECE_PER_COMMAND = False
JUMP_MIN = 128          # pieces: a jump forward uses a saved copy of the stock when that skips at least this many


class HeightGridSim:
    def __init__(self, xmin, ymin, xmax, ymax, top_z, tool_diameter,
                 cell=0.1, seg_len=0.5, snap_every=256, max_snaps=60,
                 cutter=None):
        """
        xmin..ymax : stock outline in mm
        top_z      : height of the stock top in mm
        cell       : grid cell size in mm (smaller = more exact, slower)
        seg_len    : reporting piece length in mm (tiny moves are merged
                     until they add up to about this length)
        cutter     : a Cutter for a non-flat tool (default: flat endmill of
                     tool_diameter). run() can switch the cutter per operation.
        snap_every : save a copy of the stock every this many pieces, so
                     the replay can jump around quickly. At most max_snaps copies are kept:
                     with more, the one that is the least work to cut again goes. The copies are
                     packed (zlib): a stock grid is mostly flat; 0.1 mm on a 126 x 90 mm
                     stock, 54 copies: 10 MB instead of 490 MB, 20 ms to pack one.
        """
        self.cell = cell
        self.cutter = cutter or Cutter(tool_diameter)
        self.r = self.cutter.radius
        self.seg_len = seg_len
        self.xmin, self.ymin = xmin, ymin
        self.nx = int(math.ceil((xmax - xmin) / cell))
        self.ny = int(math.ceil((ymax - ymin) / cell))
        self.xs = xmin + (np.arange(self.nx) + 0.5) * cell
        self.ys = ymin + (np.arange(self.ny) + 0.5) * cell
        self.h = np.full((self.ny, self.nx), float(top_z))
        # which piece (record number) last cut each cell; -1 = untouched
        self.owner = np.full((self.ny, self.nx), -1, dtype=np.int32)
        self.top_z = float(top_z)
        self.rapids = []         # every rapid move, with its collision check
        self.body = None         # the holder / shank of the tool running now (a Body), or None
        self.body_hits = []      # every spot where it ran into the stock (BodyHit)
        self.body_checks = 0     # how many spots were really checked (not skipped by the height test)
        self.cut_h = 0.0         # cutting edge height of the tool running now (0 = unknown: no check)
        self.deep_hits = []      # every piece that cut above the cutting edge (DeepHit)
        self._deep_worst = 0.0   # while cutting one piece: the most material above the cutting edge
        self._deep_point = None
        self.neck_hits = []      # pieces where a thread mill's neck cut material (DeepHit, part "neck")
        self._axis = []          # this operation: the thread mill's places (x, y, z, piece, command)
        self._neck_cells = []    # this operation: the spots its neck cut, (xs, ys, piece)
        self._cur_cmd = -1
        self.pos = None          # current tool position (x, y, z)
        self.feed = 0.0          # current feed, mm/min
        self._last_stamp = None
        self._tag = 0            # record number being cut right now
        self._rec_count = 0      # records finished so far
        self.cur_rec = -1        # replay: stock state is after this record
        self.snap_every = snap_every
        self.max_snaps = max_snaps
        self.tiles = {}          # (tile row, tile column) -> [lo, hi] arrays (K, TILE, TILE), float32
        self.layered = None      # bool grid: True where a tile keeps the pieces (None until the first tile)
        self.snapshots = []
        self._work = 0.0         # cutting done so far, in stamps of a small tool (see _cut_piece)
        self._take_snapshot(-1)
        # rows of the grid changed since the display last asked (for fast
        # partial redraws): None = nothing changed
        self._dy0, self._dy1 = 0, self.ny
        # the segments of every finished piece (index = its record number, as in self.owner) and of
        # the piece being cut now, for the exact engagement test
        self._seg_p0 = np.zeros((1024, 3))   # every finished piece's segments, one after the other
        self._seg_p1 = np.zeros((1024, 3))
        self._seg_cut = np.zeros(1024, dtype=np.int32)   # index into self._cutters
        self._seg_n = 0
        self._tag_start = np.zeros(1024, dtype=np.int64)   # piece k owns segments tag_start[k]..[k+1]
        self._tags = 0                       # pieces kept so far
        self._cutters = []
        self._cur_seg = []
        self._move_low = 0.0
        self._wall_only = False
        self.pos_z_now = 0.0
        nx = self.nx
        self._off4 = np.array([0, 1, nx, nx + 1])                          # the 4 cells around a point
        self._off9 = np.array([oy * nx + ox for oy in (-1, 0, 1) for ox in (-1, 0, 1)])   # the 3 x 3

    # ---- the heart: put the tool at one spot and cut -------------------
    def _stamp(self, x, y, z, modify=True, shrink=0.0):
        c, r = self.cell, self.r
        ix0 = max(0, int(math.floor((x - r - self.xmin) / c)))
        ix1 = min(self.nx, int(math.ceil((x + r - self.xmin) / c)) + 1)
        iy0 = max(0, int(math.floor((y - r - self.ymin) / c)))
        iy1 = min(self.ny, int(math.ceil((y + r - self.ymin) / c)) + 1)
        if ix0 >= ix1 or iy0 >= iy1:
            return 0.0
        sub = self.h[iy0:iy1, ix0:ix1]          # a view: changes the grid
        dx2 = (self.xs[ix0:ix1] - x) ** 2
        dy2 = (self.ys[iy0:iy1] - y) ** 2
        dist2 = dy2[:, None] + dx2[None, :]
        r_eff = r - shrink
        if r_eff <= 0:
            return 0.0
        if modify and (self.tiles or self.cutter.has_top):
            return self._stamp_layers(x, y, z, ix0, ix1, iy0, iy1, dist2, r_eff)
        inside = dist2 <= r_eff * r_eff
        if self.cutter.flat:
            mask = inside & (sub > z + 1e-6)
            if not mask.any():
                return 0.0
            was = sub[mask]
            vol = float((was - z).sum()) * c * c
            if not modify:
                return vol
            self._note_deep(was, x, y, z)
            sub[mask] = z
        else:
            # the tool's shape only where material stands above its tip (no part of the tool is lower): for a
            # big tool that is a thin crescent, not its whole circle
            mask = inside & (sub > z + 1e-6)
            if not mask.any():
                return 0.0
            was = sub[mask]
            bottom = z + self.cutter.height(np.sqrt(dist2[mask]))
            cut = was > bottom + 1e-6
            if not cut.any():
                return 0.0
            was, bottom = was[cut], bottom[cut]
            vol = float((was - bottom).sum()) * c * c
            if not modify:
                return vol
            self._note_deep(was, x, y, z)
            mask[mask] = cut
            sub[mask] = bottom
        self.owner[iy0:iy1, ix0:ix1][mask] = self._tag
        if self._dy0 is None or iy0 < self._dy0:
            self._dy0 = iy0
        if self._dy1 is None or iy1 > self._dy1:
            self._dy1 = iy1
        return vol

    # ---- material in layers ----
    def _ensure_tiles(self, iy0, iy1, ix0, ix1):
        """Tiles over these spots, made from the heights (one piece [BASE_LO, h] per spot)."""
        if self.layered is None:
            self.layered = np.zeros((self.ny, self.nx), dtype=bool)
        for ty in range(iy0 // TILE, (iy1 - 1) // TILE + 1):
            for tx in range(ix0 // TILE, (ix1 - 1) // TILE + 1):
                if (ty, tx) in self.tiles:
                    continue
                lo = np.full((TILE_LAYERS, TILE, TILE), np.inf, dtype=np.float32)
                hi = np.full((TILE_LAYERS, TILE, TILE), -np.inf, dtype=np.float32)
                gy0, gx0 = ty * TILE, tx * TILE
                gy1, gx1 = min(self.ny, gy0 + TILE), min(self.nx, gx0 + TILE)
                lo[0, :gy1 - gy0, :gx1 - gx0] = BASE_LO
                hi[0, :gy1 - gy0, :gx1 - gx0] = self.h[gy0:gy1, gx0:gx1]
                self.tiles[(ty, tx)] = [lo, hi, 1]
                self.layered[gy0:gy1, gx0:gx1] = True

    def _stamp_layers(self, x, y, z, ix0, ix1, iy0, iy1, dist2, r_eff):
        """_stamp where the stock keeps pieces: the plain spots as today, the tiles piece by piece."""
        c = self.cell
        cut = self.cutter
        inside = dist2 <= r_eff * r_eff
        d = np.sqrt(dist2)
        a = z + cut.height(d)
        top = (z + cut.top(d)) if cut.has_top else None
        if top is not None:
            self._ensure_tiles(iy0, iy1, ix0, ix1)
        sub = self.h[iy0:iy1, ix0:ix1]
        if top is not None and cut.neck_radius > 0 and cut.neck_checked:
            # material above the head, within the neck's radius: the neck cuts it (rubs). The cells are
            # kept; at the end of the operation each is measured to the tool's path (_neck_finish)
            self._axis.append((x, y, z, self._tag, self._cur_cmd))
            nk = inside & (d <= cut.neck_radius) & (sub > z + cut.head_height + DEEP_TOL)
            if nk.any():
                jy, jx = np.nonzero(nk)
                self._neck_cells.append((self.xs[ix0 + jx], self.ys[iy0 + jy], self._tag))
        own = self.owner[iy0:iy1, ix0:ix1]
        lay = self.layered[iy0:iy1, ix0:ix1] if self.layered is not None else np.zeros_like(inside)
        vol = 0.0
        touched = False
        plain = inside & ~lay & (sub > a + 1e-6)
        if plain.any():
            vol += float((sub[plain] - a[plain]).sum())
            self._note_deep(sub[plain], x, y, z)
            sub[plain] = a[plain]
            own[plain] = self._tag
            touched = True
        if lay.any():
            for ty in range(iy0 // TILE, (iy1 - 1) // TILE + 1):
                for tx in range(ix0 // TILE, (ix1 - 1) // TILE + 1):
                    t = self.tiles.get((ty, tx))
                    if t is None:
                        continue
                    gy0, gy1 = max(iy0, ty * TILE), min(iy1, ty * TILE + TILE)
                    gx0, gx1 = max(ix0, tx * TILE), min(ix1, tx * TILE + TILE)
                    if gy0 >= gy1 or gx0 >= gx1:
                        continue
                    w = (slice(gy0 - iy0, gy1 - iy0), slice(gx0 - ix0, gx1 - ix0))
                    lw = (slice(gy0 - ty * TILE, gy1 - ty * TILE), slice(gx0 - tx * TILE, gx1 - tx * TILE))
                    aa = a[w]
                    bb = top[w] if top is not None else np.full_like(aa, np.inf)
                    v, hit, high = self._cut_tile(t, lw, inside[w] & (bb > aa), aa, bb)
                    if v > 0.0:
                        vol += v
                        self._note_deep(high, x, y, z)
                    if hit.any():
                        lo, hi, used = t
                        k_hi = hi[:used, lw[0], lw[1]]
                        has = (k_hi > lo[:used, lw[0], lw[1]]).any(axis=0)
                        newh = np.where(has, k_hi.max(axis=0), aa)
                        sw = sub[w]
                        sw[hit] = newh[hit]
                        own[w][hit] = self._tag
                        touched = True
        if not touched:
            return 0.0
        if self._dy0 is None or iy0 < self._dy0:
            self._dy0 = iy0
        if self._dy1 is None or iy1 > self._dy1:
            self._dy1 = iy1
        return vol * c * c

    def _cut_tile(self, t, lw, on, a, b):
        """Take the tool's range [a, b] out of every piece of a tile's spots (lw: the spots, as slices), all
        pieces at once. t = [lo, hi, used]: used = how many of the K pieces are in use somewhere in the tile.
        Returns (volume / cell area, the spots cut (bool), the heights the material was cut from)."""
        lo, hi, used = t
        ys, xs = lw
        L = lo[:used, ys, xs]                        # views: writing them writes the tile
        H = hi[:used, ys, xs]
        cut_top = np.minimum(H, b)
        cut_bot = np.maximum(L, a)
        hit = on & (cut_top > cut_bot + 1e-6)
        if not hit.any():
            return 0.0, np.zeros(on.shape, dtype=bool), np.zeros(0)
        vol = float((cut_top - cut_bot)[hit].sum())
        high = cut_top[hit]
        keep_bot = L < a - 1e-6
        keep_top = H > b + 1e-6
        split = hit & keep_bot & keep_top             # cut through the middle: the part above is a new piece
        if split.any():
            sp = split.any(axis=0)
            new_lo = np.where(split, b, np.inf).min(axis=0)
            new_hi = np.where(split, H, -np.inf).max(axis=0)
        L2 = np.where(keep_bot, L, np.where(keep_top, b, np.inf))
        H2 = np.where(keep_bot, a, np.where(keep_top, H, -np.inf))
        L[hit] = L2[hit]
        H[hit] = H2[hit]
        if split.any():
            while True:
                free = ~(hi[:, ys, xs] > lo[:, ys, xs])
                if (free.any(axis=0) | ~sp).all():
                    break
                t[0] = lo = np.concatenate([lo, np.full_like(lo, np.inf)])     # a spot needs more pieces
                t[1] = hi = np.concatenate([hi, np.full_like(hi, -np.inf)])
            first = free.argmax(axis=0)
            iy, ix = np.nonzero(sp)
            k = first[iy, ix]
            gy, gx = iy + ys.start, ix + xs.start
            lo[k, gy, gx] = new_lo[iy, ix]
            hi[k, gy, gx] = new_hi[iy, ix]
            t[2] = max(used, int(k.max()) + 1)
        return vol, hit.any(axis=0), high

    def layers_at(self, x, y):
        """The pieces of material at a spot, bottom first ([(bottom, top)]); one piece = the height grid."""
        ix = int((x - self.xmin) / self.cell)
        iy = int((y - self.ymin) / self.cell)
        if self.layered is None or not self.layered[iy, ix]:
            return [(BASE_LO, float(self.h[iy, ix]))]
        lo, hi, _used = self.tiles[(iy // TILE, ix // TILE)]
        ly, lx = iy % TILE, ix % TILE
        return sorted((float(lo[k, ly, lx]), float(hi[k, ly, lx])) for k in range(lo.shape[0])
                      if hi[k, ly, lx] > lo[k, ly, lx])

    # ---- drawing the pieces ------------------------------------
    def floor_heights(self):
        """The heights with, at the spots that keep pieces, the top of the lowest piece (the stock view draws
        that as its surface when paused, and the pieces above it with layer_quads)."""
        if not self.tiles:
            return self.h
        f = self.h.copy()
        for (ty, tx), (lo, hi, used) in self.tiles.items():
            gy0, gx0 = ty * TILE, tx * TILE
            gy1, gx1 = min(self.ny, gy0 + TILE), min(self.nx, gx0 + TILE)
            f[gy0:gy1, gx0:gx1] = hi[0, :gy1 - gy0, :gx1 - gx0]     # slot 0 is the stock's own piece, always
        return f

    def _tile_block(self, ty, tx, floor):
        """A tile's pieces with one spot of its neighbours round it: (lo, hi) of shape (K, TILE + 2, TILE + 2).
        Plain neighbours are one piece [BASE_LO, height]; outside the grid: no material."""
        lo0, hi0, used0 = self.tiles[(ty, tx)]
        K = used0
        nb = {}
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            t = self.tiles.get((ty + dy, tx + dx))
            nb[(dy, dx)] = t
            if t is not None:
                K = max(K, t[2])
        T = TILE
        lo = np.full((K, T + 2, T + 2), np.inf, dtype=np.float32)
        hi = np.full((K, T + 2, T + 2), -np.inf, dtype=np.float32)
        lo[:used0, 1:-1, 1:-1] = lo0[:used0]
        hi[:used0, 1:-1, 1:-1] = hi0[:used0]
        gy0, gx0 = ty * T, tx * T
        for (dy, dx), t in nb.items():
            if dy:                                   # a row above / below
                src_row = T - 1 if dy < 0 else 0
                dst = 0 if dy < 0 else T + 1
                gy = gy0 - 1 if dy < 0 else gy0 + T
                if t is not None:
                    lo[:t[2], dst, 1:-1] = t[0][:t[2], src_row]
                    hi[:t[2], dst, 1:-1] = t[1][:t[2], src_row]
                elif 0 <= gy < self.ny:
                    gx1 = min(self.nx, gx0 + T)
                    lo[0, dst, 1:1 + gx1 - gx0] = BASE_LO
                    hi[0, dst, 1:1 + gx1 - gx0] = floor[gy, gx0:gx1]
            else:                                    # a column left / right
                src_col = T - 1 if dx < 0 else 0
                dst = 0 if dx < 0 else T + 1
                gx = gx0 - 1 if dx < 0 else gx0 + T
                if t is not None:
                    lo[:t[2], 1:-1, dst] = t[0][:t[2], :, src_col]
                    hi[:t[2], 1:-1, dst] = t[1][:t[2], :, src_col]
                elif 0 <= gx < self.nx:
                    gy1 = min(self.ny, gy0 + T)
                    lo[0, 1:1 + gy1 - gy0, dst] = BASE_LO
                    hi[0, 1:1 + gy1 - gy0, dst] = floor[gy0:gy1, gx]
        return lo, hi

    def layer_quads(self):
        """The pieces above the lowest one (a thread's crests, what hangs over a groove) as little
        boxes: their tops, bottoms and the sides no neighbour covers. Returns (corners (n, 4, 3) float32,
        normals (n, 3) float32, owners (n,) int32: the piece that last cut the spot, for its color); n = 0 when
        there is nothing above a lowest piece."""
        c = self.cell
        h2 = c / 2.0
        floor = self.floor_heights()
        out_v, out_n, out_o = [], [], []
        for (ty, tx), (lo0, hi0, used) in self.tiles.items():
            if used < 2:
                continue
            L, H = self._tile_block(ty, tx, floor)
            K = L.shape[0]
            Lc, Hc = L[1:used, 1:-1, 1:-1], H[1:used, 1:-1, 1:-1]       # the pieces to draw: slots 1.. (0 = floor)
            draw = Hc > Lc
            if not draw.any():
                continue
            gy0, gx0 = ty * TILE, tx * TILE
            ky, iy, ix = np.nonzero(draw)
            lo = Lc[ky, iy, ix]
            hi = Hc[ky, iy, ix]
            gy, gx = iy + gy0, ix + gx0
            ok = (gy < self.ny) & (gx < self.nx)
            ky, iy, ix, lo, hi, gy, gx = ky[ok], iy[ok], ix[ok], lo[ok], hi[ok], gy[ok], gx[ok]
            x, y = self.xs[gx], self.ys[gy]
            own = self.owner[gy, gx]
            m = len(lo)
            xa, xb, ya, yb = x - h2, x + h2, y - h2, y + h2
            # top (seen from above) and bottom (seen from below)
            for z, nz, rev in ((hi, 1.0, False), (lo, -1.0, True)):
                q = np.empty((m, 4, 3), dtype=np.float32)
                order = ((xa, ya), (xb, ya), (xb, yb), (xa, yb))
                if rev:
                    order = order[::-1]
                for k, (qx, qy) in enumerate(order):
                    q[:, k, 0], q[:, k, 1], q[:, k, 2] = qx, qy, z
                nrm = np.zeros((m, 3), dtype=np.float32)
                nrm[:, 2] = nz
                out_v.append(q), out_n.append(nrm), out_o.append(own)
            # sides: drawn unless one piece of the neighbour covers this piece's height
            for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)):
                NL = L[:, 1 + iy + dy, 1 + ix + dx]          # (K, m)
                NH = H[:, 1 + iy + dy, 1 + ix + dx]
                covered = ((NL <= lo[None, :] + 1e-4) & (NH >= hi[None, :] - 1e-4)).any(axis=0)
                sel = ~covered
                if not sel.any():
                    continue
                k = int(sel.sum())
                q = np.empty((k, 4, 3), dtype=np.float32)
                zl, zh = lo[sel], hi[sel]
                if dx:
                    xx = (xb if dx > 0 else xa)[sel]
                    ys_ = (ya[sel], yb[sel]) if dx > 0 else (yb[sel], ya[sel])
                    pts = ((xx, ys_[0], zl), (xx, ys_[1], zl), (xx, ys_[1], zh), (xx, ys_[0], zh))
                else:
                    yy = (yb if dy > 0 else ya)[sel]
                    xs_ = (xb[sel], xa[sel]) if dy > 0 else (xa[sel], xb[sel])
                    pts = ((xs_[0], yy, zl), (xs_[1], yy, zl), (xs_[1], yy, zh), (xs_[0], yy, zh))
                for j, (qx, qy, qz) in enumerate(pts):
                    q[:, j, 0], q[:, j, 1], q[:, j, 2] = qx, qy, qz
                nrm = np.zeros((k, 3), dtype=np.float32)
                nrm[:, 0], nrm[:, 1] = dx, dy
                out_v.append(q), out_n.append(nrm), out_o.append(own[sel])
        if not out_v:
            return (np.zeros((0, 4, 3), np.float32), np.zeros((0, 3), np.float32), np.zeros(0, np.int32))
        return np.concatenate(out_v), np.concatenate(out_n), np.concatenate(out_o).astype(np.int32)

    def _note_deep(self, removed_from, x, y, z):
        """Called while cutting: the heights the material is cut from. Is any of it above the cutting
        edge? Skipped with one comparison while the edge's top is above the stock top (nearly always)."""
        lim = z + self.cut_h
        if self.cut_h <= 0 or lim >= self.top_z - DEEP_TOL:
            return
        over = float(removed_from.max()) - lim
        if over > self._deep_worst:
            self._deep_worst, self._deep_point = over, (x, y, z)

    # ---- how the tool meets the material ----------------------
    def _cutter_index(self, cutter):
        for i, c in enumerate(self._cutters):
            if c is cutter:
                return i
        self._cutters.append(cutter)
        return len(self._cutters) - 1

    def _keep_segments(self):
        """The piece just finished: keep its segments (fewer, ENGAGE_SIMPLIFY) for the engagement test."""
        segs = []
        if self._cur_seg:
            chain = [self._cur_seg[0][0]] + [q[1] for q in self._cur_seg]
            if len(chain) > 2:
                chain = [chain[i] for i in _simplify(chain, ENGAGE_SIMPLIFY)]
            segs = chain
        m = max(0, len(segs) - 1)
        if self._seg_n + m > len(self._seg_p0):
            cap = max(2 * len(self._seg_p0), self._seg_n + m)
            for name in ("_seg_p0", "_seg_p1", "_seg_cut"):
                old = getattr(self, name)
                new = np.zeros((cap,) + old.shape[1:], dtype=old.dtype)
                new[:self._seg_n] = old[:self._seg_n]
                setattr(self, name, new)
        if m:
            chain = np.asarray(segs, dtype=float)
            n0 = self._seg_n
            self._seg_p0[n0:n0 + m] = chain[:-1]
            self._seg_p1[n0:n0 + m] = chain[1:]
            self._seg_cut[n0:n0 + m] = self._cutter_index(self.cutter)
            self._seg_n += m
        if self._tags + 2 > len(self._tag_start):
            grown = np.zeros(2 * len(self._tag_start), dtype=np.int64)
            grown[:self._tags + 1] = self._tag_start[:self._tags + 1]
            self._tag_start = grown
        self._tags += 1
        self._tag_start[self._tags] = self._seg_n

    def _candidates(self, qx, qy, level):
        """The segments of the cuts that may have cleared the points (qx, qy) down to the level: the
        pieces that own the low grid cells right around each point (3 x 3 cells), and the pieces after
        each of them for one tool diameter along its path (a cell belongs to the first piece that reached
        it, but the point may have been swept by one a little further on). Arrays p0, p1 (S, 3) and the
        cutter of each segment; None when there are none."""
        c = self.cell
        nx = self.nx
        jx = np.minimum(np.maximum(((qx - self.xmin) / c).astype(int), 1), nx - 2)
        jy = np.minimum(np.maximum(((qy - self.ymin) / c).astype(int), 1), self.ny - 2)
        k = self._off9[:, None] + (jy * nx + jx)            # (9, points)
        own = self.owner.ravel().take(k)
        low = self.h.ravel().take(k) <= level + ENGAGE_TOL
        first = set(own[low & (own >= 0)].tolist())         # (few: a set is quicker than np.unique)
        if not first:
            return None
        ahead = int(math.ceil(2.0 * self.r / self.seg_len)) + 1
        tags = set()
        for tag in first:
            tags.update(range(tag, min(tag + ahead, self._rec_count) + 1))
        if not tags:
            return None
        tags = np.array(sorted(tags), dtype=np.int64)
        ts = self._tag_start
        done = tags[tags < self._tags]
        p0 = p1 = None
        if len(done):
            st, en = ts[done], ts[done + 1]
            cnt = en - st
            tot = int(cnt.sum())
            if tot:
                idx = np.repeat(st - np.cumsum(np.concatenate(([0], cnt[:-1]))), cnt) + np.arange(tot)
                p0, p1 = self._seg_p0[idx], self._seg_p1[idx]
                ci = self._seg_cut[idx]
        if self._cur_seg and (tags == self._rec_count).any():
            a = np.array([q[0] for q in self._cur_seg], dtype=float)
            b = np.array([q[1] for q in self._cur_seg], dtype=float)
            cc = np.full(len(a), self._cutter_index(self.cutter), dtype=np.int32)
            if p0 is None:
                p0, p1, ci = a, b, cc
            else:
                p0, p1, ci = np.concatenate((p0, a)), np.concatenate((p1, b)), np.concatenate((ci, cc))
        if p0 is None:
            return None
        return p0, p1, ci

    def _cleared(self, qx, qy, level, cand):
        """For points (qx, qy): did an earlier cut sweep over them at or below the level?"""
        p0, p1, ci = cand
        dx, dy = p1[:, 0] - p0[:, 0], p1[:, 1] - p0[:, 1]
        l2 = np.maximum(dx * dx + dy * dy, 1e-12)
        t = ((qx[:, None] - p0[None, :, 0]) * dx[None, :] + (qy[:, None] - p0[None, :, 1]) * dy[None, :]) / l2
        t = np.minimum(np.maximum(t, 0.0), 1.0)
        ex = qx[:, None] - (p0[None, :, 0] + t * dx[None, :])
        ey = qy[:, None] - (p0[None, :, 1] + t * dy[None, :])
        dist = np.sqrt(ex * ex + ey * ey)
        zt = p0[None, :, 2] + t * (p1[None, :, 2] - p0[None, :, 2])
        bottom = np.full(dist.shape, np.inf)
        ids = sorted(set(ci.tolist()))
        if len(ids) == 1:
            groups = [(self._cutters[int(ids[0])], slice(None))]
        else:
            groups = [(self._cutters[int(i)], np.nonzero(ci == i)[0]) for i in ids]
        for cu, cols in groups:
            d = dist[:, cols]
            b = zt[:, cols] + (0.0 if cu.flat else cu.height(d))
            bottom[:, cols] = np.where(d <= cu.radius, b, np.inf)
        return bottom.min(axis=1) <= level + ENGAGE_TOL

    def _grid_state(self, qx, qy, level):
        """For points (qx, qy), from the grid alone: (cleared, solid). cleared: the four cell centres
        around the point are at or below the level; solid: the 3 x 3 cells around it all stand above it.
        Points that are neither lie near a wall and need the exact test."""
        c = self.cell
        lim = level + ENGAGE_TOL
        flat = self.h.ravel()
        nx = self.nx
        ix = np.minimum(np.maximum(((qx - self.xmin) / c - 0.5).astype(int), 0), nx - 2)
        iy = np.minimum(np.maximum(((qy - self.ymin) / c - 0.5).astype(int), 0), self.ny - 2)
        k = iy * nx + ix
        hi4 = flat.take(self._off4[:, None] + k).max(axis=0)
        jx = np.minimum(np.maximum(((qx - self.xmin) / c).astype(int), 1), nx - 2)
        jy = np.minimum(np.maximum(((qy - self.ymin) / c).astype(int), 1), self.ny - 2)
        lo9 = flat.take(self._off9[:, None] + (jy * nx + jx)).min(axis=0)
        # outside the stock there is no material (the edge cells would otherwise be read again out there)
        out = ((qx < self.xmin) | (qx > self.xmin + nx * c) | (qy < self.ymin) | (qy > self.ymin + self.ny * c))
        return (hi4 <= lim) | out, (lo9 > lim) & ~out

    def _ahead_level(self, level, rise, fwd):
        """The height a point fwd mm ahead is tested at: where the tool will be when it gets there. Going
        down, no lower than the end of the move (the ramp stops there; the tool's bottom is level after)."""
        lv = level + rise * fwd
        if rise < 0.0:
            lv = np.maximum(lv, level - (self.pos_z_now - self._move_low))
        return lv

    def _ring(self, x, y, d, n, r, level, rise=0.0):
        """Material on the leading half of a circle of radius r around (x, y) at the level: (radial, ae).
        radial = the largest share of the feed direction that points into the material (u . d over the
        points in material, 0..1), ae = the width of the material across the direction of travel. None
        when there is no material on it. Points across the width are tested; where the material starts or
        ends it looks closer (to a small part of the width). rise: how much the tool climbs per mm it
        moves on (a ramp; < 0 going down): a point ahead is tested at the height the tool will have when it
        gets there, so material the tool climbs over does not count and material it sinks into does."""

        def material(s, state=None):         # state: what _grid_state says there, when already known
            fwd = np.sqrt(np.maximum(r * r - s * s, 0.0))
            qx = x + fwd * d[0] + s * n[0]
            qy = y + fwd * d[1] + s * n[1]
            lv = self._ahead_level(level, rise, fwd) if rise != 0.0 else level
            cleared, solid = state if state is not None else self._grid_state(qx, qy, lv)
            out = solid.copy()
            near = ~(cleared | solid)
            if near.any():
                lvn = lv[near] if rise != 0.0 else level
                cand = self._candidates(qx[near], qy[near], lvn)
                out[near] = True if cand is None else ~self._cleared(qx[near], qy[near], lvn, cand)
            return out

        N = ENGAGE_SAMPLES
        s = r * (-1.0 + (2.0 * np.arange(N) + 1.0) / N)
        fwd = np.sqrt(np.maximum(r * r - s * s, 0.0))
        cleared, solid = self._grid_state(x + fwd * d[0] + s * n[0], y + fwd * d[1] + s * n[1],
                                          self._ahead_level(level, rise, fwd) if rise != 0.0 else level)
        if not cleared.any() and solid[N // 2 - 1:N // 2 + 1].all():
            self._spans = [(-r, r)]
            return 1.0, 2.0 * r          # material right across the tool (a slot): no need to look closer
        e = material(s, (cleared, solid))
        if not e.any():
            return None
        bounds = []                 # s where the material starts or ends, in order
        flips = np.nonzero(e[1:] != e[:-1])[0]
        if len(flips):
            F = ENGAGE_FINE
            fs = (s[flips, None] + (s[flips + 1] - s[flips])[:, None]
                  * (np.arange(1, F + 1) / (F + 1.0))[None, :])
            fe = material(fs.ravel()).reshape(fs.shape)
            for k, i in enumerate(flips):
                seq = np.concatenate(([e[i]], fe[k], [e[i + 1]]))
                ss = np.concatenate(([s[i]], fs[k], [s[i + 1]]))
                j = int(np.nonzero(seq[1:] != seq[:-1])[0][0])
                bounds.append(0.5 * (ss[j] + ss[j + 1]))
        edges = [-r] + bounds + [r]
        state = bool(e[0])
        spans = []
        for k in range(len(edges) - 1):
            if state:
                spans.append((edges[k], edges[k + 1]))
            state = not state
        if not spans:
            return None
        self._spans = spans          # where the material is across the tool (s > 0: on the left)
        ae = spans[-1][1] - spans[0][0]
        if any(s0 <= 0.0 <= s1 for s0, s1 in spans):
            return 1.0, ae
        near = min(min(abs(s0), abs(s1)) for s0, s1 in spans)
        return math.sqrt(max(0.0, 1.0 - (near / r) ** 2)), ae

    def _outline(self, ap):
        """Points up the tool's outline from the tip to ap (side view): (radius, height, normal_out, normal_down)
        arrays, ENGAGE_3D_ALONG of them evenly along it. The normal points out of the tool: (out, down) parts."""
        cu, R = self.cutter, self.r
        prof = getattr(cu, "_outline", None)
        if prof is None:
            rs = np.linspace(0.0, R, 257)
            hs = cu.height(rs)
            seg = np.hypot(np.diff(rs), np.diff(hs))
            cu._outline = prof = (rs, hs, np.concatenate(([0.0], np.cumsum(seg))))
        rs, hs, arc = prof
        top = float(hs[-1])
        if ap > top:                                   # the straight side above the rounded part
            rs = np.append(rs, R)
            hs = np.append(hs, ap)
            arc = np.append(arc, arc[-1] + (ap - top))
        L = float(np.interp(ap, hs, arc)) if ap < hs[-1] else float(arc[-1])
        u = np.linspace(0.0, L, ENGAGE_3D_ALONG)       # tip to the top of the cut, both ends included
        r = np.interp(u, arc, rs)
        h = np.interp(u, arc, hs)
        du = 1e-3 * max(L, 1e-3)
        dr = np.interp(u + du, arc, rs) - np.interp(u - du, arc, rs)
        dh = np.interp(u + du, arc, hs) - np.interp(u - du, arc, hs)
        nn = np.hypot(dr, dh)
        nn[nn == 0] = 1.0
        return r, h, dh / nn, dr / nn

    def _surface3d(self, a, b, ap, n):
        """A rounded or pointed tool (ball, bull nose, chamfer). Points all over its surface, from
        the tip up to ap and all around, that face the way the tool moves in 3D (also down or up), are tested
        for material; engage = the largest share of the 3D direction pointing out of the tool's surface into
        the material there (the chip thickness over the chip load: a ball cutting with its tip, near a flat
        floor, cuts thin chips; one diving down a wall cuts with its lower front). From the best point it
        looks closer, towards the edge of the material. ae = the width of the material across the direction
        of travel. None when there is no material on the facing surface."""
        vx, vy, vz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        vl = math.sqrt(vx * vx + vy * vy + vz * vz)
        if vl < 1e-9:
            return None
        vx, vy, vz = vx / vl, vy / vl, vz / vl
        r, h, nout, ndown = self._outline(max(ap, 1e-3))
        J = ENGAGE_3D_AROUND
        th = 2.0 * math.pi * (np.arange(J) + 0.5) / J
        x, y, z = b

        def facing(rr, hh, no, nd, t):
            c, s_ = np.cos(t), np.sin(t)
            return no * (c * vx + s_ * vy) - nd * vz, x + rr * c, y + rr * s_, z + hh

        def material(qx, qy, lv):
            cleared, solid = self._grid_state(qx, qy, lv)
            out = solid.copy()
            near = ~(cleared | solid)
            if near.any():
                cand = self._candidates(qx[near], qy[near], lv[near])
                out[near] = True if cand is None else ~self._cleared(qx[near], qy[near], lv[near], cand)
            return out

        R_, T_ = np.meshgrid(np.arange(len(r)), np.arange(J), indexing="ij")
        R_, T_ = R_.ravel(), T_.ravel()
        f, qx, qy, qz = facing(r[R_], h[R_], nout[R_], ndown[R_], th[T_])
        lead = f > 1e-6
        if not lead.any():
            return None
        eng = np.zeros(len(f), dtype=bool)
        eng[lead] = material(qx[lead], qy[lead], qz[lead])
        if not eng.any():
            return None
        top = float(qz[eng].max() - z)              # how high up the tool the material it cuts reaches
        # ae: the width of the material across the direction of travel, at each height up the tool; the widest
        across = ((qx - x) * n[0] + (qy - y) * n[1]).reshape(len(r), J)
        rows = eng.reshape(len(r), J)
        hi = np.where(rows, across, -np.inf).max(axis=1)
        lo = np.where(rows, across, np.inf).min(axis=1)
        ok = rows.any(axis=1)
        width = np.where(ok, hi - lo, -1.0)
        iw = int(np.argmax(width))
        ae = float(width[iw])
        # on that height, look closer at both edges of the material: fine steps towards the next point
        # around, both sides, all tested at once
        ts, base = [], []
        step = 2.0 * math.pi / J
        for pick in (np.argmax, np.argmin):
            vals = np.where(rows[iw], across[iw], -np.inf if pick is np.argmax else np.inf)
            j0 = int(pick(vals))
            ts.append(th[j0] + np.concatenate((np.linspace(-step, step, 2 * ENGAGE_3D_FINE + 1),)))
        tt = np.concatenate(ts)
        one = np.ones(len(tt))
        ff, px, py, pz = facing(r[iw] * one, h[iw] * one, nout[iw] * one, ndown[iw] * one, tt)
        lead = ff > 1e-6
        if lead.any():
            got = material(px[lead], py[lead], pz[lead])
            if got.any():
                ac = ((px[lead] - x) * n[0] + (py[lead] - y) * n[1])[got]
                edges = [max(float(hi[iw]), float(ac.max())), min(float(lo[iw]), float(ac.min()))]
                ae = max(ae, edges[0] - edges[1])
        k = int(np.argmax(np.where(eng, f, -1.0)))
        best = float(f[k])
        i0, j0 = k // J, k % J
        # look closer around the best point: a fine grid one step either way, along and around (the best
        # spot is often a corner of the material, where its top meets the edge of the previous pass)
        F = ENGAGE_3D_FINE
        idx = np.arange(len(r), dtype=float)
        ii = np.clip(i0 + np.linspace(-1.0, 1.0, F), 0.0, len(r) - 1.0)
        tt = th[j0] + np.linspace(-1.0, 1.0, F) * (2.0 * math.pi / J)
        II, TT = np.meshgrid(ii, tt, indexing="ij")
        II, TT = II.ravel(), TT.ravel()
        ff, px, py, pz = facing(np.interp(II, idx, r), np.interp(II, idx, h), np.interp(II, idx, nout),
                                np.interp(II, idx, ndown), TT)
        better = ff > best
        if better.any():
            got = material(px[better], py[better], pz[better])
            if got.any():
                best = float(ff[better][got].max())
        return best, ae, top

    def _engagement(self, a, b):
        """How the tool meets the material when it moves from a to b, before that part is cut: (engage,
        ae, ap) or None (a straight-down move, or no material near). ap = from the tool tip up to the
        highest material in the tool's circle. The edge is tested for material on its leading half:
        a flat end mill at its side, at the tip's height; a rounded or pointed tool at three heights up
        the cut (ap x 0.95, 0.5 and 0.15), each on its own radius. engage = the chip thickness over the chip
        load: the share of the feed that points into the material (round the tool) times the share of the
        edge that faces sideways there (1 on a straight side; r / R on a ball: thinner chips near the
        tip). ae = the widest the material is across the direction of travel."""
        self._spans = None
        mx, my = b[0] - a[0], b[1] - a[1]
        L = math.hypot(mx, my)
        if L < 1e-6:
            return None
        d = (mx / L, my / L)
        n = (-d[1], d[0])
        x, y, z = b
        rise = (b[2] - a[2]) / L                # a ramp: the tool climbs (or sinks, < 0) this much per mm
        if not self.cutter.flat:
            # a rounded or pointed tool following a 3D surface: its edge is tested where it touches now
            # (the heights up the cut already follow its shape); the ramp rule is for a flat bottom
            rise = 0.0
        self.pos_z_now = b[2]                   # (a ring's level is above the tip: _ahead_level keeps the offset)
        R = self.r
        c = self.cell
        # ap: how far the material on the front half of the tool's circle at b stands above the tool, each
        # point against the height the tool will have when it gets there (a ramp: the tag the tool climbs
        # over does not count; going down, the depth it sinks into does). When the circle shows none, it
        # looks half a cell wider than the tool: a sliver thinner than a cell is still found (and kept only
        # when the edge test below finds it).
        Rw = R + 0.5 * c
        ix0 = max(0, int(math.floor((x - Rw - self.xmin) / c)))
        ix1 = min(self.nx, int(math.ceil((x + Rw - self.xmin) / c)) + 1)
        iy0 = max(0, int(math.floor((y - Rw - self.ymin) / c)))
        iy1 = min(self.ny, int(math.ceil((y + Rw - self.ymin) / c)) + 1)
        if ix0 >= ix1 or iy0 >= iy1:
            return None
        sub = self.h[iy0:iy1, ix0:ix1]
        ddx = self.xs[None, ix0:ix1] - x
        ddy = self.ys[iy0:iy1, None] - y
        dist2 = ddx * ddx + ddy * ddy
        fwd = ddx * d[0] + ddy * d[1]
        front = fwd >= -0.5 * c
        above = sub - (self._ahead_level(z, rise, np.maximum(fwd, 0.0)) if rise != 0.0 else z)
        inside = (dist2 <= R * R) & front
        ap = float(above[inside].max()) if inside.any() else 0.0
        widened = ap <= ENGAGE_TOL
        if widened:
            wide = (dist2 <= Rw * Rw) & front
            if not wide.any() or float(above[wide].max()) <= ENGAGE_TOL:
                if self.cutter.flat:
                    return None
                # a rounded tool diving down a slope cuts with its underside and its side, not with the
                # front half of its circle: look all round; the 3D test sees which part really cuts, and
                # ap is then how high up the tool that material reaches
                allc = dist2 <= Rw * Rw
                full = float((sub - z)[allc].max()) if allc.any() else 0.0
                if full <= ENGAGE_TOL:
                    return None
                got = self._surface3d(a, b, full, n)
                if got is None:
                    return None
                return got[0], got[1], got[2]
            ap = float(above[wide].max())
        cu = self.cutter
        if cu.flat:
            rings = [(R, z, 1.0)]
        else:
            got = self._surface3d(a, b, ap, n)
            if got is None:
                if widened:
                    self._wall_only = True
                    return None
                return 0.0, 0.0, ap
            return got[0], got[1], ap
        engage, ae, found = 0.0, 0.0, False
        for r, level, side in rings:
            got = self._ring(x, y, d, n, r, level, rise)
            if got is None:
                continue
            found = True
            engage = max(engage, got[0] * side)
            ae = max(ae, got[1])
        if not found:
            # nothing at the edge. Found only by the wider look: that was the wall beside the tool (the
            # top of the slot it runs in), not a sliver: nothing (tried again a few times, see run)
            if widened:
                self._wall_only = True
                return None
            return 0.0, 0.0, ap
        return engage, ae, ap

    def _arc_edge(self, name, params, start, b):
        """The chip thickness factor of an arc move (edge_factor) at point b, from the material the
        last measurement found across a flat tool. 1 on a line, for a rounded tool or when unknown."""
        spans = getattr(self, "_spans", None)
        if not spans or not self.cutter.flat or not (name in ARC_CW or name in ARC_CCW):
            return 1.0
        cx, cy = start[0] + params.get("I", 0.0), start[1] + params.get("J", 0.0)
        rp = math.hypot(b[0] - cx, b[1] - cy)
        # the centre is on the left of the motion on G3 (counterclockwise), on the right on G2; the spans are
        # measured with s > 0 on the left, so "away from the centre" is -s on G3 and +s on G2
        sign = -1.0 if name in ARC_CCW else 1.0
        away = [tuple(sorted((sign * s0, sign * s1))) for s0, s1 in spans]
        return edge_factor(away, self.r, rp)

    def _cut_piece(self, a, b):
        """Move the tool from a to b, stamping often enough to leave no gaps."""
        vol = 0.0
        if self._last_stamp is None or _dist(self._last_stamp, a) > 1e-9:
            vol += self._stamp(*a)
        step = max(self.cell, TOP_STEP) if self.cutter.has_top else self.cell
        n = max(1, int(math.ceil(_dist(a, b) / step)))
        for k in range(1, n + 1):
            vol += self._stamp(*_lerp(a, b, k / n))
        self._work += n * stamp_cost(self.r, self.cell)
        self._last_stamp = b
        return vol

    # ---- run a list of G-code style commands ---------------------------
    def _check_rapid(self, op_name, a, b, cmd_index=-1):
        """Record a rapid move and test whether the tool would cut material
        on the way (it must not: rapids run through air)."""
        rap = Rapid(op_name, tuple(a), tuple(b), rec_index=self._rec_count,
                    cmd_index=cmd_index)
        if min(a[2], b[2]) < self.top_z:        # above the stock: no check
            step = max(self.cell, 0.5 * self.r)
            n = max(1, int(math.ceil(_dist(a, b) / step)))
            for k in range(n + 1):
                p = _lerp(a, b, k / n)
                v = self._stamp(p[0], p[1], p[2], modify=False,
                                shrink=max(HIT_MARGIN, self.cell))
                if v > rap.hit_volume:
                    rap.hit_volume, rap.hit_point = v, p
            if rap.hit:
                rap.bite, rap.bite_floor = self._bite(rap.hit_point)
        self.rapids.append(rap)

    def _check_body(self, x, y, z, op_name, cmd_index):
        """Does the holder or shank run into the stock with the tip at (x, y, z)? Skipped at once while
        the body's lowest point is above the highest the stock can be (its top): nearly every spot."""
        b = self.body
        if b is None or z + b.zmin >= self.top_z - BODY_TOL:
            return
        self.body_checks += 1
        c, R = self.cell, b.rmax
        stride = max(1, int(round(BODY_CELL / c)))
        ix0 = max(0, int(math.floor((x - R - self.xmin) / c)))
        ix1 = min(self.nx, int(math.ceil((x + R - self.xmin) / c)) + 1)
        iy0 = max(0, int(math.floor((y - R - self.ymin) / c)))
        iy1 = min(self.ny, int(math.ceil((y + R - self.ymin) / c)) + 1)
        if ix0 >= ix1 or iy0 >= iy1:
            return
        sub = self.h[iy0:iy1:stride, ix0:ix1:stride]
        dx2 = (self.xs[ix0:ix1:stride] - x) ** 2
        dy2 = (self.ys[iy0:iy1:stride] - y) ** 2
        d = np.sqrt(dy2[:, None] + dx2[None, :])
        under, shank = b.underside(d)
        pen = sub - (z + under)
        k = int(np.argmax(pen))
        worst = float(pen.flat[k])
        if worst > BODY_TOL:
            self.body_hits.append(BodyHit(op_name, self._rec_count, (x, y, z), worst,
                                          "shank" if shank.flat[k] else "holder", cmd_index))

    def _bite(self, p):
        """How far the tool edge reaches into material at p: the largest
        amount we can shrink the tool radius by and still cut something."""
        if self._stamp(p[0], p[1], p[2], modify=False,
                       shrink=self.r * 0.95) > HIT_VOLUME_MIN:
            return self.r, True              # even the middle of the tool cuts
        lo, hi = 0.0, self.r * 0.95
        for _ in range(14):
            mid = (lo + hi) / 2.0
            if self._stamp(p[0], p[1], p[2], modify=False, shrink=mid) > HIT_VOLUME_MIN:
                lo = mid
            else:
                hi = mid
        return lo, False

    def set_cutter(self, cutter):
        self.cutter = cutter
        self.r = cutter.radius

    def run(self, *args, **kwargs):
        """run_steps in one go: returns the records."""
        return finish(self.run_steps(*args, **kwargs))

    def run_steps(self, commands, op_name="", cutter=None, info=None, body=None, cut_h=0.0, index_of=None):
        """Cut a list of commands, a little at a time: a generator that yields where it is (the number of the
        command, with a fraction) and returns the records.
        body: the holder / shank of this tool (a Body) to check against the stock, or None.
        cut_h: its cutting edge height (mm): cutting material above it is reported (0 = no check).
        index_of: for commands expanded from others (drilling cycles): the number of the command
        each one comes from, so pieces, rapids and hits point to the operation's own commands."""
        if cutter is not None:
            self.set_cutter(cutter)
        self.cut_h = float(cut_h or 0.0)
        self.body = body if body is not None and not body.empty else None
        records = []
        cur = {"pts": [], "len": 0.0, "vol": 0.0, "feed": None, "c0": -1, "c1": -1, "segs": [],
               "eng": None, "tried": False, "walls": 0, "edge": 1.0}

        def flush():
            if len(cur["pts"]) >= 2:
                eng = cur["eng"] or (-1.0, -1.0, -1.0)
                records.append(Record(op_name, list(cur["pts"]), cur["len"],
                                      cur["vol"], cur["feed"] or 0.0,
                                      self.cutter, info if info is not None else {},
                                      cur["c0"], cur["c1"], list(cur["segs"]),
                                      ap=eng[2], ae=eng[1], engage=eng[0], edge=cur["edge"]))
                self._keep_segments()
                self._rec_count += 1
                self.cur_rec = self._rec_count - 1
                if self._rec_count % self.snap_every == 0:
                    self._take_snapshot(self.cur_rec)
            cur["pts"], cur["len"], cur["vol"], cur["feed"] = [], 0.0, 0.0, None
            cur["c0"], cur["c1"] = -1, -1
            cur["segs"] = []
            cur["eng"] = None
            cur["tried"] = False
            cur["walls"] = 0
            cur["edge"] = 1.0
            self._cur_seg = []

        self._axis, self._neck_cells = [], []
        for k_cmd, (name, params) in enumerate(commands):
            cmd_i = index_of[k_cmd] if index_of is not None else k_cmd
            self._cur_cmd = cmd_i
            if not name.startswith("G"):
                continue                      # comments, M-codes: ignore

            p = self.pos or (0.0, 0.0, 0.0)
            new = (params.get("X", p[0]), params.get("Y", p[1]),
                   params.get("Z", p[2]))

            if name in RAPID or self.pos is None:
                flush()
                if self.pos is not None and new != p:
                    self._check_rapid(op_name, p, new, cmd_i)
                self.pos = new
                self._last_stamp = None
                yield k_cmd
                continue

            if "F" in params:
                self.feed = params["F"]       # G0's F is ignored on purpose

            if name in LINE:
                pts = line_points(p, new, self.seg_len)
            elif name in ARC_CW or name in ARC_CCW:
                pts = arc_points(p, new, params.get("I", 0.0),
                                 params.get("J", 0.0), name in ARC_CCW,
                                 self.seg_len)
            else:
                self.pos = new
                continue

            self._move_low = min(q[2] for q in pts)   # a ramp going down ends here: no deeper
            for k_pt, (a, b) in enumerate(zip(pts[:-1], pts[1:])):
                yield k_cmd + k_pt / len(pts)
                if cur["feed"] is not None and cur["feed"] != self.feed:
                    flush()
                length = _dist(a, b)
                self._tag = self._rec_count
                self._deep_worst = 0.0
                # measured once per piece: at its first part that meets material (a piece is about
                # seg_len long; Adaptive's tiny moves would otherwise be measured one by one)
                self._wall_only = False
                m = (self._engagement(a, b) if MEASURE_ENGAGEMENT and not cur["tried"] else None)
                if self._wall_only:
                    cur["walls"] += 1           # only the wall beside the tool: try again, a few times
                    if cur["walls"] >= ENGAGE_WALL_TRIES:
                        cur["tried"] = True
                vol = self._cut_piece(a, b)
                self._cur_seg.append((tuple(a), tuple(b)))
                if m is not None:
                    # Kept when it found material at the edge (a sliver thinner than a cell removes no grid
                    # volume but is cut). Going down, the edge is tested where the tool will be: kept only
                    # once the move really removes something. A rounded tool that found nothing tries again
                    # on the next moves (Adaptive's first tiny step may just miss), a few times.
                    down = b[2] < a[2] - 1e-9
                    if m[0] > 0.0 and (not down or vol > ENGAGE_DOWN_VOL):
                        cur["eng"] = m
                        cur["tried"] = True     # one full measurement per piece
                        cur["edge"] = self._arc_edge(name, params, p, b)
                    elif m[0] <= 0.0 and self.cutter.flat:
                        if vol > (ENGAGE_DOWN_VOL if down else 0.0):
                            cur["eng"] = m          # removes something but no edge touches: 0
                            cur["tried"] = True
                        elif not down:
                            cur["tried"] = True
                    elif m[0] <= 0.0:
                        cur["walls"] += 1
                        if cur["walls"] >= ENGAGE_WALL_TRIES:
                            cur["tried"] = True
                            if vol > (ENGAGE_DOWN_VOL if down else 0.0):
                                # a rounded tool diving down that still sees nothing: not measured
                                # (chip thickness = chip load), not 0
                                cur["eng"] = (-1.0, -1.0, m[2]) if down and not self.cutter.flat else m
                if self._deep_worst > DEEP_TOL:
                    self.deep_hits.append(DeepHit(op_name, self._rec_count, self._deep_point,
                                                  self._deep_worst, cmd_index=cmd_i))
                self._check_body(b[0], b[1], b[2], op_name, cmd_i)
                if not cur["pts"]:
                    cur["pts"] = [a]
                    cur["feed"] = self.feed
                    cur["c0"] = cmd_i
                cur["c1"] = cmd_i
                cur["segs"].append(cmd_i)
                cur["pts"].append(b)
                cur["len"] += length
                cur["vol"] += vol
                if cur["len"] >= self.seg_len:
                    flush()
            if ONE_PIECE_PER_COMMAND:
                flush()                   # the next command starts a new piece
            self.pos = new

        flush()
        self._neck_finish(op_name)
        return records

    def _neck_finish(self, op_name):
        """How far the thread mill's neck went into the material, per piece. A spot the neck cut is
        measured to the nearest place of the tool along the whole operation (its path, every TOP_STEP): the neck
        reached neck radius - that distance into it. Measured per stamp it would read too little (each place only
        shaves a thin crescent at the front of the neck). Less than one cell is the grid, not the neck."""
        cells, axis = self._neck_cells, self._axis
        self._axis, self._neck_cells = [], []
        if not cells:
            return
        ax = np.array([(p[0], p[1]) for p in axis])
        rn = self.cutter.neck_radius
        worst = {}
        for cx, cy, tag in cells:
            near = np.nonzero((np.abs(ax[:, 0] - cx.mean()) < rn + 1.0) & (np.abs(ax[:, 1] - cy.mean()) < rn + 1.0))[0]
            dd = np.hypot(cx[:, None] - ax[near, 0][None, :], cy[:, None] - ax[near, 1][None, :])
            k = dd.min(axis=0).argmin()           # the place closest to the material
            bite = rn - float(dd.min())
            if bite > worst.get(tag, (0.0,))[0]:
                worst[tag] = (bite, axis[near[k]])
        for tag in sorted(worst):
            bite, (x, y, z, _t, cmd) = worst[tag]
            if bite > self.cell:
                self.neck_hits.append(DeepHit(op_name, tag, (x, y, z), bite, part="neck", cmd_index=cmd))


    # ---- replay: jump to any moment ------------------------------------
    def _take_snapshot(self, rec_no):
        tiles = [(key, t[0].shape[0], t[2], zlib.compress(t[0].tobytes() + t[1].tobytes(), 1))
                 for key, t in self.tiles.items()]
        self.snapshots.append((rec_no, zlib.compress(self.h.astype(np.float32).tobytes(), 1),
                               zlib.compress(self.owner.tobytes(), 1), tiles, self._work))
        while len(self.snapshots) > self.max_snaps and len(self.snapshots) > 2:
            # never the first one (nothing cut yet) or the last one
            work = [sn[4] for sn in self.snapshots]
            gaps = [work[k + 1] - work[k - 1] for k in range(1, len(work) - 1)]
            del self.snapshots[1 + gaps.index(min(gaps))]

    def _restore_tiles(self, sn):
        self.tiles = {}
        self.layered = None
        tiles = sn[3] if len(sn) > 3 else []
        if not tiles:
            return
        self.layered = np.zeros((self.ny, self.nx), dtype=bool)
        for (ty, tx), K, used, packed in tiles:
            arr = np.frombuffer(zlib.decompress(packed), dtype=np.float32).reshape(2, K, TILE, TILE)
            self.tiles[(ty, tx)] = [arr[0].copy(), arr[1].copy(), used]
            self.layered[ty * TILE:ty * TILE + TILE, tx * TILE:tx * TILE + TILE] = True

    def snapshot_arrays(self, sn):
        """A saved copy, unpacked: (heights, owners) as grids."""
        h = np.frombuffer(zlib.decompress(sn[1]), dtype=np.float32).reshape(self.ny, self.nx)
        own = np.frombuffer(zlib.decompress(sn[2]), dtype=np.int32).reshape(self.ny, self.nx)
        return h, own

    def take_dirty(self):
        """Rows (y0, y1) changed since the last call, or None. Resets."""
        if self._dy0 is None:
            return None
        d = (self._dy0, self._dy1)
        self._dy0 = self._dy1 = None
        return d

    def mark_all_dirty(self):
        self._dy0, self._dy1 = 0, self.ny

    def apply_record(self, rec, tag):
        """Cut one already-known piece of path again (used by the replay)."""
        self._tag = tag
        self._last_stamp = None
        if rec.cutter is not None:
            self.set_cutter(rec.cutter)
        for a, b in zip(rec.points[:-1], rec.points[1:]):
            self._cut_piece(a, b)

    def goto_record(self, records, i):
        """Make the stock look like it does right after record number i
        (-1 = nothing cut yet). A small step forward cuts the pieces in between; going
        backward, or a jump forward past a saved copy, starts from the nearest saved copy."""
        i = max(-1, min(len(records) - 1, i))
        best = max((sn for sn in self.snapshots if sn[0] <= i),
                   key=lambda sn: sn[0])
        if i < self.cur_rec or best[0] - self.cur_rec >= JUMP_MIN:
            self.h[:], self.owner[:] = self.snapshot_arrays(best)
            self._restore_tiles(best)
            self.cur_rec = best[0]
            self.mark_all_dirty()
        while self.cur_rec < i:
            k = self.cur_rec + 1
            self.apply_record(records[k], k)
            self.cur_rec = k


# =====================================================================
#  SELF-TEST: made-up jobs where we know the right answer in advance
# =====================================================================
def _check(label, got, expected, tol):
    err = abs(got - expected) / expected * 100
    ok = err <= tol
    print("%-4s %-46s got %9.3f  expected %9.3f  (%.2f%% off)" %
          ("OK" if ok else "FAIL", label, got, expected, err))
    return ok


def self_test():
    results = []
    D = 3.175
    R = D / 2
    FEED = 500.0   # mm/min

    def new_sim():
        return HeightGridSim(0, 0, 40, 40, 6.0, D)

    # Test 1: straight slot, 1 mm deep, full tool width in the cut.
    sim = new_sim()
    recs = sim.run([("G0", {"X": 10, "Y": 20, "Z": 8}),
                    ("G1", {"Z": 5, "F": FEED}),
                    ("G1", {"X": 30, "F": FEED})])
    mid = [r for r in recs if 15 < r.points[0][0] < 25]
    eng = sum(r.engagement for r in mid) / len(mid)
    rr = sum(r.removal_rate for r in mid) / len(mid)
    results.append(_check("1. slot: engagement (width x depth, mm2)",
                          eng, D * 1.0, 1.5))
    results.append(_check("1. slot: removal rate (mm3/min)",
                          rr, D * 1.0 * FEED, 1.5))
    total = sum(r.volume for r in recs)
    results.append(_check("1. slot: total volume (mm3)", total,
                          math.pi * R * R + 20 * D, 1.5))

    # Test 2: second pass shifted 1.0 mm sideways -> only 1.0 mm of new width.
    sim = new_sim()
    recs = sim.run([("G0", {"X": 10, "Y": 20, "Z": 8}),
                    ("G1", {"Z": 5, "F": FEED}),
                    ("G1", {"X": 30, "F": FEED}),
                    ("G0", {"Z": 8}),
                    ("G0", {"X": 10, "Y": 21}),
                    ("G1", {"Z": 5, "F": FEED}),
                    ("G1", {"X": 30, "F": FEED})])
    second = [r for r in recs if r.points[0][1] > 20.5
              and 15 < r.points[0][0] < 25]
    eng = sum(r.engagement for r in second) / len(second)
    results.append(_check("2. second pass: engagement (mm2)", eng, 1.0, 2.5))

    # Test 3: full circle (G3) radius 5, 1 mm deep -> a ring was removed.
    sim = new_sim()
    recs = sim.run([("G0", {"X": 25, "Y": 20, "Z": 8}),
                    ("G1", {"Z": 5, "F": FEED}),
                    ("G3", {"X": 25, "Y": 20, "I": -5, "J": 0, "F": FEED})])
    total = sum(r.volume for r in recs)
    results.append(_check("3. full circle: total volume (mm3)", total,
                          math.pi * 4 * 5 * R * 1.0, 1.5))

    # Test 4: arc direction. G3 east->west goes via north, G2 via south.
    ccw = arc_points((25, 20, 0), (15, 20, 0), -5, 0, True, 0.5)
    cw = arc_points((25, 20, 0), (15, 20, 0), -5, 0, False, 0.5)
    top = max(ccw, key=lambda q: q[1])
    bottom = min(cw, key=lambda q: q[1])
    ok = abs(top[1] - 25) < 0.01 and abs(bottom[1] - 15) < 0.01
    print("%-4s 4. arc direction (G3 via north, G2 via south)" %
          ("OK" if ok else "FAIL"))
    results.append(ok)

    # Test 5: helix going down must stay inside the circle and remove >0.
    sim = new_sim()
    recs = sim.run([("G0", {"X": 23, "Y": 20, "Z": 8}),
                    ("G1", {"Z": 6, "F": FEED}),
                    ("G3", {"X": 23, "Y": 20, "Z": 5, "I": -3, "J": 0,
                            "F": FEED})])
    total = sum(r.volume for r in recs)
    limit = math.pi * (3 + R) ** 2 * 1.0
    ok = 0 < total < limit
    print("%-4s 5. helix: removed %.2f mm3 (must be 0 .. %.1f)" %
          ("OK" if ok else "FAIL", total, limit))
    results.append(ok)

    # Test 7: replay. Going to a moment by replaying must give the same
    # stock as the original run had at that moment.
    sim_a = HeightGridSim(0, 0, 40, 40, 6.0, D, snap_every=1, max_snaps=10 ** 9)
    cmds = [("G0", {"X": 10, "Y": 20, "Z": 8}),
            ("G1", {"Z": 5, "F": FEED}), ("G1", {"X": 30, "F": FEED}),
            ("G0", {"Z": 8}), ("G0", {"X": 10, "Y": 21}),
            ("G1", {"Z": 5, "F": FEED}), ("G1", {"X": 30, "F": FEED}),
            ("G0", {"X": 25, "Y": 10, "Z": 8}), ("G1", {"Z": 4.5, "F": FEED}),
            ("G3", {"X": 25, "Y": 10, "I": -4, "J": 0, "F": FEED})]
    recs = sim_a.run(cmds)
    mid = len(recs) // 2
    ref = [sn for sn in sim_a.snapshots if sn[0] == mid][0]
    sim_b = HeightGridSim(0, 0, 40, 40, 6.0, D)
    sim_b.goto_record(recs, mid)                     # forward from the start
    ref = (ref[0],) + sim_a.snapshot_arrays(ref)
    same_h = float(np.abs(sim_b.h - ref[1]).max()) < 1e-5
    same_owner = float((sim_b.owner == ref[2]).mean()) > 0.9999
    sim_a.goto_record(recs, len(recs) - 1)
    sim_a.goto_record(recs, mid)                     # backward via a copy
    same_back = float(np.abs(sim_a.h - ref[1]).max()) < 1e-5
    sim_a.goto_record(recs, -1)
    empty = float(np.abs(sim_a.h - 6.0).max()) < 1e-9 and bool((sim_a.owner == -1).all())
    ok = same_h and same_owner and same_back and empty
    print("%-4s 7. replay matches the original run (%s %s %s %s)" %
          ("OK" if ok else "FAIL", same_h, same_owner, same_back, empty))
    results.append(ok)

    # Test 7b: a long jump forward starts from a saved copy (few pieces cut again) and gives the same stock.
    sim_b = HeightGridSim(0, 0, 40, 40, 6.0, D, snap_every=16)
    recs = sim_b.run([("G0", {"X": 5, "Y": 5, "Z": 8}), ("G1", {"Z": 5, "F": FEED})]
                     + [("G1", {"X": 35 if k % 2 == 0 else 5, "Y": 5 + 3 * k, "F": FEED}) for k in range(6)])
    end_h, end_owner = sim_b.h.copy(), sim_b.owner.copy()
    sim_b.goto_record(recs, -1)
    n_cut, plain = [0], sim_b.apply_record

    def counted(rec, tag):
        n_cut[0] += 1
        plain(rec, tag)
    sim_b.apply_record = counted
    sim_b.goto_record(recs, len(recs) - 1)
    ok = (len(recs) > JUMP_MIN + 16 and n_cut[0] < 16 and float(np.abs(sim_b.h - end_h).max()) < 1e-5
          and bool((sim_b.owner == end_owner).all()))
    print("%-4s 7b. a jump forward uses a saved copy (%d of %d pieces cut again)" %
          ("OK" if ok else "FAIL", n_cut[0], len(recs)))
    results.append(ok)

    # Test 7c: never more than max_snaps saved copies; the first (nothing cut) and the last stay, the big tool's
    # copies are kept closer together than the small tool's, and jumping still gives the right stock.
    sim_b = HeightGridSim(0, 0, 40, 40, 6.0, D, snap_every=4, max_snaps=12)
    zigzag = [("G1", {"X": 35 if k % 2 == 0 else 5, "Y": 5 + 3 * k, "F": FEED}) for k in range(6)]
    recs = sim_b.run([("G0", {"X": 5, "Y": 5, "Z": 8}), ("G1", {"Z": 5, "F": FEED})] + zigzag,
                     cutter=Cutter(20.0, "bull", corner_radius=0.2))
    n_big = len(recs)
    recs += sim_b.run([("G0", {"X": 5, "Y": 5, "Z": 8}), ("G1", {"Z": 4, "F": FEED})] + zigzag, cutter=Cutter(2.0))
    end_h = sim_b.h.copy()
    at = [sn[0] for sn in sim_b.snapshots]
    big = sum(1 for k in at if 0 <= k < n_big)
    sim_b.goto_record(recs, n_big // 2)
    sim_b.goto_record(recs, len(recs) - 1)
    ok = (len(at) == 12 and at[0] == -1 and at == sorted(at) and at[-1] >= len(recs) - 4
          and big > 2 * (len(at) - 1 - big) and float(np.abs(sim_b.h - end_h).max()) < 1e-5)
    print("%-4s 7c. at most 12 saved copies (%d: %d for the big tool, %d for the small one)" %
          ("OK" if ok else "FAIL", len(at), big, len(at) - 1 - big))
    results.append(ok)

    # Test 8: the "changed rows" report must cover every cell that changed.
    sim = new_sim()
    recs = sim.run([("G0", {"X": 10, "Y": 10, "Z": 8}),
                    ("G1", {"Z": 5, "F": FEED}), ("G1", {"X": 30, "F": FEED}),
                    ("G1", {"Y": 25, "F": FEED}), ("G1", {"X": 10, "F": FEED})])
    sim.goto_record(recs, len(recs) // 3)
    sim.take_dirty()
    before = sim.h.copy()
    sim.goto_record(recs, 2 * len(recs) // 3)
    d = sim.take_dirty()
    rows = np.nonzero((sim.h != before).any(axis=1))[0]
    ok = d is not None and rows.size > 0 and d[0] <= rows.min() and rows.max() < d[1]
    ok = ok and (d[1] - d[0]) < sim.ny
    print("%-4s 8. changed-rows report covers all changes (rows %s, report %s)" %
          ("OK" if ok else "FAIL", (int(rows.min()), int(rows.max())), d))
    results.append(ok)

    # ---- tool shapes: a slot cut with each shape, compared with the area
    #      we can work out by hand ------------------------------------------
    def slot_engagement(cutter, depth, cell=0.1, y=20, x0=10, x1=30):
        s = HeightGridSim(0, 0, 40, 40, 6.0, cutter.diameter, cell=cell,
                          cutter=cutter)
        rr = s.run([("G0", {"X": x0, "Y": y, "Z": 8}),
                    ("G1", {"Z": 6 - depth, "F": FEED}),
                    ("G1", {"X": x1, "F": FEED})], cutter=cutter)
        m = [r for r in rr if 15 < r.points[0][0] < 25]
        return sum(r.engagement for r in m) / len(m)

    def segment(rho, d):
        """Area of a circular segment of depth d in a circle of radius rho."""
        return rho * rho * math.acos((rho - d) / rho) - (rho - d) * math.sqrt(2 * rho * d - d * d)

    # Test 9: ball nose D=6, 1 mm deep
    ball = Cutter(6.0, "ball")
    results.append(_check("9. ball nose slot: engagement (mm2)",
                          slot_engagement(ball, 1.0), segment(3.0, 1.0), 2.0))

    # Test 10: bull nose D=6, corner radius 1.5, 0.5 mm deep
    bull = Cutter(6.0, "bull", corner_radius=1.5)
    # flat middle (3.0 wide) plus one full circle segment: each corner
    # contributes only the half of the segment that lies outside the flat part
    expected = 3.0 * 0.5 + segment(1.5, 0.5)
    results.append(_check("10. bull nose slot: engagement (mm2)",
                          slot_engagement(bull, 0.5), expected, 2.0))

    # Test 11: V-bit, 90 deg included angle, tip 0.2 mm, 1 mm deep
    vbit = Cutter(10.0, "cone", tip_diameter=0.2, half_angle_deg=45.0)
    results.append(_check("11. V-bit slot: engagement (mm2)",
                          slot_engagement(vbit, 1.0), (0.2 + 2.2) / 2 * 1.0, 2.0))

    # Test 12: tapered ball nose (ball radius 0.5, half angle 10 deg)
    tb = Cutter(6.0, "taper_ball", ball_radius=0.5, half_angle_deg=10.0)
    rt = 0.5 * math.cos(math.radians(10))
    cont = abs(float(tb.height(np.array([rt - 1e-6]))[0]) -
               float(tb.height(np.array([rt + 1e-6]))[0])) < 1e-4
    print("%-4s 12a. tapered ball: sphere and cone meet without a jump" %
          ("OK" if cont else "FAIL"))
    results.append(cont)
    results.append(_check("12b. tapered ball tip 0.1 mm deep (mm2)",
                          slot_engagement(tb, 0.1, cell=0.02, x0=10, x1=30),
                          segment(0.5, 0.1), 3.0))
    # deeper: into the cone part. Work out the area by fine integration.
    rs = np.linspace(0, 3.0, 600001)
    hh = tb.height(rs)
    expected = 2 * float(np.trapezoid(np.maximum(0.8 - hh, 0), rs)) \
        if hasattr(np, "trapezoid") else 2 * float(np.trapz(np.maximum(0.8 - hh, 0), rs))
    results.append(_check("12c. tapered ball 0.8 mm deep (mm2)",
                          slot_engagement(tb, 0.8, cell=0.02, x0=10, x1=30),
                          expected, 3.0))

    # Test 13: a measured profile (table) gives the same result as the formula
    radii = np.linspace(0, 3.0, 61)
    tab = Cutter(6.0, "table", table=(radii, ball.height(radii)))
    results.append(_check("13. measured-profile tool = ball nose (mm2)",
                          slot_engagement(tab, 1.0), segment(3.0, 1.0), 2.0))

    # Test 14: replay is exact when the tool changes between operations
    sim_a = HeightGridSim(0, 0, 40, 40, 6.0, D, snap_every=1, max_snaps=10 ** 9)
    ops = [([("G0", {"X": 10, "Y": 20, "Z": 8}), ("G1", {"Z": 5, "F": FEED}),
             ("G1", {"X": 30, "F": FEED})], Cutter(D)),
           ([("G0", {"Z": 8}), ("G0", {"X": 10, "Y": 26}),
             ("G1", {"Z": 4.5, "F": FEED}), ("G1", {"X": 30, "F": FEED})], ball),
           ([("G0", {"Z": 8}), ("G0", {"X": 10, "Y": 12}),
             ("G1", {"Z": 4.8, "F": FEED}), ("G1", {"X": 30, "F": FEED})], vbit)]
    recs = []
    for cmds, cut in ops:
        recs += sim_a.run(cmds, "op", cutter=cut)
    mid = len(recs) * 2 // 3
    ref = [sn for sn in sim_a.snapshots if sn[0] == mid][0]
    sim_b = HeightGridSim(0, 0, 40, 40, 6.0, D)
    sim_b.goto_record(recs, mid)
    ref = (ref[0],) + sim_a.snapshot_arrays(ref)
    ok = float(np.abs(sim_b.h - ref[1]).max()) < 1e-5
    ok = ok and float((sim_b.owner == ref[2]).mean()) > 0.9999
    print("%-4s 14. replay is exact with different tools per operation" %
          ("OK" if ok else "FAIL"))
    results.append(ok)

    # ---- the edge runs faster than the tool centre inside a hole, slower round a boss ----
    r_, rp_ = 2.0, 1.1
    inside = edge_factor([(r_ - 0.6, r_)], r_, rp_)       # an M6 thread with a 4 mm thread mill
    outside = edge_factor([(-r_, -r_ + 1.0)], r_, 5.8)    # round an M10 boss
    straight = edge_factor([(0.0, r_)], r_, 1e6)
    ok = 2.0 < inside < (r_ + rp_) / rp_ + 1e-9 and 0.5 < outside < 1.0 and abs(straight - 1.0) < 1e-3
    print("%-4s 14c. edge factor: inside a hole %.2f (at most D/(D-d) %.2f), round a boss %.2f, straight %.3f"
          % ("OK" if ok else "FAIL", inside, (r_ + rp_) / rp_, outside, straight))
    results.append(ok)
    # a circle inside a hole the tool bored itself: the arc pieces get a factor above 1, lines keep 1
    s = HeightGridSim(0, 0, 40, 40, 6.0, D)
    rp_ = D / 4.0
    recs = s.run([("G0", {"X": 20, "Y": 20, "Z": 8}), ("G1", {"Z": 5, "F": FEED}),
                  ("G1", {"X": 20 + rp_, "F": FEED}),
                  ("G3", {"X": 20 + rp_, "Y": 20, "I": -rp_, "J": 0.0, "F": FEED})])
    arcs = [rc for rc in recs if any(k == 3 for k in rc.seg_cmds) and rc.engage > 0]
    ok = bool(arcs) and all(rc.edge > 1.2 for rc in arcs) and all(rc.edge == 1.0 for rc in recs if rc not in arcs)
    print("%-4s 14d. circle inside a hole: %d arc pieces, edge factor %.2f..%.2f" % (
        "OK" if ok else "FAIL", len(arcs), min((rc.edge for rc in arcs), default=0),
        max((rc.edge for rc in arcs), default=0)))
    results.append(ok)

    # Test 14e: a thread mill's V head grooves a wall and leaves the material above the groove (layers);
    # the replay goes back and forth over it
    tm = Cutter(4.0, "thread", half_angle_deg=30.0, neck_radius=1.4, crest=0.1)
    sim_a = HeightGridSim(0, 0, 30, 20, 10.0, 4.0, cutter=Cutter(6.0, "flat"), snap_every=8)
    wall = [("G0", {"X": -5, "Y": 13, "Z": 12}), ("G1", {"Z": 0, "F": FEED}), ("G1", {"X": 35, "F": FEED}),
            ("G0", {"Z": 12})]
    recs = sim_a.run(wall)
    depth = 0.5                                             # the head 0.5 mm into the wall at y = 10
    groove = [("G0", {"X": -5, "Y": 10 + 2.0 - depth, "Z": 3.0}), ("G1", {"X": 35, "F": FEED}), ("G0", {"Z": 12})]
    recs += sim_a.run(groove, cutter=tm)
    v_groove = sum(r.volume for r in recs if r.cutter is tm)
    by_hand = (depth * depth * math.tan(math.radians(30)) + 0.1 * depth) * 30
    pieces = sim_a.layers_at(15, 9.75)
    ok = abs(v_groove - by_hand) < 0.06 * by_hand and len(pieces) == 2 and abs(float(sim_a.h[97, 150]) - 10.0) < 1e-6
    sim_b = HeightGridSim(0, 0, 30, 20, 10.0, 4.0, cutter=Cutter(6.0, "flat"))
    sim_a.goto_record(recs, -1)
    ok = ok and len(sim_a.layers_at(15, 9.75)) == 1          # back to the start: no layers
    sim_a.goto_record(recs, len(recs) - 1)
    ok = ok and sim_a.layers_at(15, 9.75) == pieces          # forward again: the same groove
    sim_b.goto_record(recs, len(recs) - 1)
    ok = ok and sim_b.layers_at(15, 9.75) == pieces and np.array_equal(sim_a.h, sim_b.h)
    print("%-4s 14e. thread mill V head: groove %.2f mm3 (by hand %.2f), pieces at the wall %s, replay ok" % (
        "OK" if ok else "FAIL", v_groove, by_hand, [(round(a_, 2), round(b_, 2)) for a_, b_ in pieces]))
    results.append(ok)

    # Test 14g: drawing the groove: the surface is the lowest piece's top, the piece above it is boxes
    # (a top at the wall's top, a bottom at the groove's top, and a side toward the groove)
    sim_a.goto_record(recs, len(recs) - 1)
    quads, normals, owners = sim_a.layer_quads()
    fl = sim_a.floor_heights()
    iy, ix = int((9.75 - sim_a.ymin) / sim_a.cell), int((15 - sim_a.xmin) / sim_a.cell)
    tops = quads[normals[:, 2] > 0.5][:, :, 2]
    bots = quads[normals[:, 2] < -0.5][:, :, 2]
    toward = int((normals[:, 1] > 0.5).sum())                # sides facing the cut-away side (at higher y)
    ok = (len(quads) > 0 and abs(float(fl[iy, ix]) - pieces[0][1]) < 1e-4 and abs(float(sim_a.h[iy, ix]) - 10.0) < 1e-4
          and np.allclose(tops, 10.0) and bool((bots > 3.0).all() and (bots < 10.0).all()) and toward > 0
          and bool((owners >= 0).all()))
    print("%-4s 14g. groove drawn: %d faces (%d facing the groove), the surface at %.2f under the piece %s"
          % ("OK" if ok else "FAIL", len(quads), toward, float(fl[iy, ix]), pieces[-1]))
    results.append(ok)

    # Test 14f: the groove above stays within the head (no neck warning); 1.0 mm into the wall the
    # 0.6 mm deep head's neck reaches 0.4 mm into it
    ok = not sim_a.neck_hits
    sim_c = HeightGridSim(0, 0, 30, 20, 10.0, 4.0, cutter=Cutter(6.0, "flat"))
    sim_c.run(wall)
    sim_c.run([("G0", {"X": -5, "Y": 11.0, "Z": 3.0}), ("G1", {"X": 35, "F": FEED}), ("G0", {"Z": 12})], cutter=tm)
    worst = max((h_.depth for h_ in sim_c.neck_hits), default=0.0)
    ok = ok and abs(worst - 0.4) < 0.1 and all(h_.part == "neck" for h_ in sim_c.neck_hits)
    print("%-4s 14f. thread mill neck: none in the shallow groove, %.2f mm into the wall in the deep one (by hand 0.40)"
          % ("OK" if ok else "FAIL", worst))
    results.append(ok)

    # ---- rapid moves must run through air --------------------------------
    def rapid_hits(cmds_before, rapid_cmds, cutter=None):
        s = HeightGridSim(0, 0, 40, 40, 6.0, D, cutter=cutter)
        s.run(cmds_before + rapid_cmds)
        return [r for r in s.rapids if r.hit], s

    slot = [("G0", {"X": 10, "Y": 20, "Z": 8}), ("G1", {"Z": 5, "F": FEED}),
            ("G1", {"X": 30, "F": FEED}), ("G0", {"Z": 8})]
    # Test 15: rapids above the stock never hit
    hits, s = rapid_hits(slot, [("G0", {"X": 10, "Y": 30, "Z": 8})])
    ok = not hits
    print("%-4s 15a. rapid above the stock does not hit" % ("OK" if ok else "FAIL"))
    results.append(ok)
    # a rapid through uncut stock hits, and the hit point is inside it
    hits, s = rapid_hits(slot, [("G0", {"X": 10, "Y": 30, "Z": 3}), ("G0", {"X": 30, "Y": 30})])
    # (the move down to z=3 and the horizontal move at z=3 both run through stock)
    flat_hit = [h for h in hits if h.p0[2] == 3 and h.p1[2] == 3]
    ok = len(flat_hit) == 1 and flat_hit[0].hit_point is not None and abs(flat_hit[0].hit_point[2] - 3) < 1e-9
    print("%-4s 15b. rapid through uncut stock is flagged (%d hits)" % ("OK" if ok else "FAIL", len(hits)))
    results.append(ok)
    # a plunge at rapid speed into material
    hits, s = rapid_hits(slot, [("G0", {"X": 20, "Y": 30, "Z": 8}), ("G0", {"Z": 2})])
    ok = len(hits) == 1
    print("%-4s 15c. rapid plunge into material is flagged" % ("OK" if ok else "FAIL"))
    results.append(ok)
    # travelling along the already cut slot at its floor is fine ...
    hits, s = rapid_hits(slot, [("G0", {"X": 10, "Y": 20, "Z": 5.0}), ("G0", {"X": 30})])
    ok = not hits
    print("%-4s 15d. rapid along a cleared slot is fine" % ("OK" if ok else "FAIL"))
    results.append(ok)
    # ... but 1 mm to the side it touches the wall, and lower than the floor cuts
    hits, s = rapid_hits(slot, [("G0", {"X": 10, "Y": 21.5, "Z": 5.0}), ("G0", {"X": 30})])
    ok1 = any(h.p0[2] == 5.0 and h.p1[2] == 5.0 for h in hits)
    hits, s = rapid_hits(slot, [("G0", {"X": 10, "Y": 20, "Z": 4.9}), ("G0", {"X": 30})])
    ok2 = any(h.p0[2] == 4.9 and h.p1[2] == 4.9 for h in hits)
    print("%-4s 15e. rapid beside / below a slot hits the wall or floor" % ("OK" if ok1 and ok2 else "FAIL"))
    results.append(ok1 and ok2)
    # the rapid knows how many cutting pieces came before it
    s2 = HeightGridSim(0, 0, 40, 40, 6.0, D)
    rr = s2.run(slot + [("G0", {"X": 10, "Y": 30, "Z": 8})])
    ok = s2.rapids[-1].rec_index == len(rr) and len(s2.rapids) >= 2
    print("%-4s 15f. rapid remembers its place in the program (%d pieces before)" %
          ("OK" if ok else "FAIL", s2.rapids[-1].rec_index))
    results.append(ok)
    # checking rapids must not change the stock
    s3 = HeightGridSim(0, 0, 40, 40, 6.0, D)
    s3.run(slot[:3])
    before = s3.h.copy()
    s3.run([("G0", {"X": 10, "Y": 30, "Z": 3}), ("G0", {"X": 30, "Y": 30})])
    ok = float(np.abs(s3.h - before).max()) == 0.0
    print("%-4s 15g. checking a rapid leaves the stock untouched" % ("OK" if ok else "FAIL"))
    results.append(ok)
    # speed: 3000 rapids that run low through cleared air
    import time as _t
    s4 = HeightGridSim(0, 0, 40, 40, 6.0, D)
    cm = [("G0", {"X": 5, "Y": 5, "Z": 8}), ("G1", {"Z": 0.0, "F": FEED}), ("G1", {"X": 35, "F": FEED})]
    for k in range(3000):
        cm.append(("G0", {"X": 5 + (k % 30), "Y": 5, "Z": 0.0}))
    t0 = _t.time()
    s4.run(cm)
    dt = _t.time() - t0
    ok = dt < 20
    print("%-4s 15h. 3000 low rapids checked in %.1f s" % ("OK" if ok else "FAIL", dt))
    results.append(ok)

    # ---- violation stretches ------------------------------------------------
    import types as _types

    def fake(op, val_len=0.5, dz=0.0, tool="T1"):
        return _types.SimpleNamespace(op=op, time_min=0.01, length=val_len,
                                      info={"label": tool},
                                      points=[(0, 0, 0), (val_len, 0, dz)])
    recs_v = [fake("A")] * 4 + [fake("A")] * 3 + [fake("A")] + [fake("A")] * 3 + [fake("B")] * 3 + [fake("A", 0.5, 0.4)]
    #          0..3 over     4..6 low      7 over   8..10 low         11..13 B           14 ramp
    vals = [5, 6, 7, 6,   1, 1, 1,   9,   1, 1, 1,   9, 9, 1,   8]
    vv = find_violations(recs_v, vals, 4.0, gap=2)
    ok = len(vv) == 4
    ok = ok and (vv[0].i0, vv[0].i1, vv[0].over_pieces, vv[0].peak_index) == (0, 3, 4, 2)
    ok = ok and abs(vv[0].ratio - 7 / 4.0) < 1e-9 and abs(vv[0].seconds - 0.04 * 60) < 1e-6
    ok = ok and (vv[1].i0, vv[1].i1) == (7, 7)               # gap of 3 pieces: separate
    ok = ok and (vv[2].op, vv[2].i0, vv[2].i1) == ("B", 11, 12)   # other operation: separate
    ok = ok and vv[3].kind == "ramp/plunge" and vv[0].kind == "cut"
    print("%-4s 16a. violation stretches are grouped, split and measured" % ("OK" if ok else "FAIL"))
    results.append(ok)
    vv2 = find_violations(recs_v, vals, 4.0, gap=3)           # gap of 3 now joins 0..3 with 7
    ok = len(vv2) >= 1 and (vv2[0].i0, vv2[0].i1) == (0, 7) and vv2[0].pieces == 8 and vv2[0].over_pieces == 5
    print("%-4s 16b. pieces close together join into one stretch" % ("OK" if ok else "FAIL"))
    results.append(ok)
    ok = find_violations(recs_v, vals, 100.0) == []
    print("%-4s 16c. nothing over the limit gives an empty list" % ("OK" if ok else "FAIL"))
    results.append(ok)

    # a rapid that only brushes a wall is not a collision; one that bites into it is
    slot_b = [("G0", {"X": 10, "Y": 20, "Z": 8}), ("G1", {"Z": 5, "F": FEED}),
              ("G1", {"X": 30, "F": FEED}), ("G0", {"Z": 8})]
    # slot wall is at y = 20 + 1.5875 = 21.5875. Tool centre at y offset d overlaps the wall by d + 1.5875 - 1.5875 ... =
    # overlap = (offset + radius) - 1.5875 -> offset 0.04 brushes by 0.04 mm, offset 0.6 bites 0.6 mm
    brush, _ = rapid_hits(slot_b, [("G0", {"X": 10, "Y": 20.04, "Z": 8}), ("G0", {"Z": 5.0}), ("G0", {"X": 30})])
    bite, _ = rapid_hits(slot_b, [("G0", {"X": 10, "Y": 20.6, "Z": 8}), ("G0", {"Z": 5.0}), ("G0", {"X": 30})])
    ok = not [h for h in brush if h.p0[2] == 5.0 and h.p1[2] == 5.0] and \
         [h for h in bite if h.p0[2] == 5.0 and h.p1[2] == 5.0]
    print("%-4s 15i. brushing a wall by 0.04 mm is ignored, biting 0.6 mm is flagged" % ("OK" if ok else "FAIL"))
    results.append(bool(ok))
    # the rapid knows which command it came from
    s5 = HeightGridSim(0, 0, 40, 40, 6.0, D)
    s5.run(slot_b + [("G0", {"X": 10, "Y": 30, "Z": 3})])
    ok = s5.rapids[-1].cmd_index == 4
    print("%-4s 15j. a rapid remembers its command number (%d)" % ("OK" if ok else "FAIL", s5.rapids[-1].cmd_index))
    results.append(ok)

    # a cutting piece remembers which commands it comes from
    s6 = HeightGridSim(0, 0, 40, 40, 6.0, D)
    cmds6 = [("G0", {"X": 5, "Y": 20, "Z": 8}),            # 0
             ("G1", {"Z": 5.5, "F": FEED}),                 # 1
             ("G1", {"X": 15, "F": FEED}),                  # 2: 10 mm, many pieces
             ("G1", {"X": 15.1, "F": FEED}),                # 3: tiny
             ("G1", {"X": 15.2, "F": FEED}),                # 4: tiny
             ("G0", {"Z": 8}),                              # 5
             ("G1", {"X": 25, "Y": 20, "Z": 5.5, "F": FEED})]  # 6 (after a rapid: new piece)
    recs6 = s6.run(cmds6)
    first_ok = recs6[0].cmd_first == 1
    order_ok = all(a.cmd_last <= b.cmd_first or a.cmd_last <= b.cmd_last
                   for a, b in zip(recs6[:-1], recs6[1:])) and \
        all(r.cmd_first <= r.cmd_last and r.cmd_first >= 0 for r in recs6)
    long_ok = any(r.cmd_first == 2 and r.cmd_last == 2 for r in recs6)
    merged = [r for r in recs6 if r.cmd_first <= 3 <= r.cmd_last and r.cmd_last >= 4]
    last_ok = recs6[-1].cmd_first == 6 and recs6[-1].cmd_last == 6
    ok = first_ok and order_ok and long_ok and bool(merged) and last_ok
    print("%-4s 15m. pieces remember their commands (first %s, long move alone %s, tiny moves merged %s, after a rapid %s)"
          % ("OK" if ok else "FAIL", first_ok, long_ok, bool(merged), last_ok))
    results.append(bool(ok))

    # how far a rapid bites into the material
    bite_hits, _ = rapid_hits(slot_b, [("G0", {"X": 10, "Y": 20.6, "Z": 8}), ("G0", {"Z": 5.0}), ("G0", {"X": 30})])
    side = [h for h in bite_hits if h.p0[2] == 5.0 and h.p1[2] == 5.0][0]
    ok = abs(side.bite - 0.6) < 0.15 and not side.bite_floor
    print("%-4s 15k. a rapid biting 0.6 mm into a wall reports about 0.6 mm (%.2f)" % ("OK" if ok else "FAIL", side.bite))
    results.append(ok)
    plunge_hits, _ = rapid_hits(slot_b, [("G0", {"X": 20, "Y": 30, "Z": 8}), ("G0", {"Z": 2})])
    ok = plunge_hits and plunge_hits[0].bite_floor
    print("%-4s 15l. a plunge into material is reported as tip below the surface" % ("OK" if ok else "FAIL"))
    results.append(bool(ok))

    # Test 17: how the tool meets the material, against cuts with a known stepover. The grid
    # alone (removed volume / depth) was up to 29% off on a 0.1 mm grid and 40% on 0.2 mm.
    def side_cut(ae, cell, angle=0.0, cutter=None, depth=1.0):
        """A first pass, then a second one ae to its side, both depth deep; the middle pieces of the
        second pass (the ends are left out)."""
        a = math.radians(angle)
        dd, nn = (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))
        cut = cutter or Cutter(4.0)
        sim = HeightGridSim(0, 0, 60, 60, 0.0, cut.diameter, cell=cell, cutter=cut)

        def cmds(shift):
            p0 = (30 - 20 * dd[0] + shift * nn[0], 30 - 20 * dd[1] + shift * nn[1])
            p1 = (30 + 20 * dd[0] + shift * nn[0], 30 + 20 * dd[1] + shift * nn[1])
            return [("G0", {"X": p0[0], "Y": p0[1], "Z": 5}), ("G1", {"Z": -depth, "F": FEED}),
                    ("G1", {"X": p1[0], "Y": p1[1], "F": FEED}), ("G0", {"Z": 5})]
        sim.run(cmds(0.0))
        recs = [r for r in sim.run(cmds(ae)) if r.engage > 0 and abs(r.points[0][2] + depth) < 1e-9]
        return recs[5:-5]

    def thin(ae, D=4.0):
        return 1.0 if ae >= D / 2 else 2.0 * math.sqrt(ae / D * (1.0 - ae / D))

    for ae, cell, ang in ((0.15, 0.1, 0.0), (0.45, 0.2, 30.0), (0.08, 0.2, 0.0), (1.33, 0.1, 63.0)):
        mid = side_cut(ae, cell, ang)
        worst = max(mid, key=lambda r: abs(r.engage - thin(ae)))
        results.append(_check("17. stepover %.2f, grid %.1f, %2.0f deg: chip thickness" % (ae, cell, ang),
                              worst.engage, thin(ae), 1.0))
        results.append(_check("17. stepover %.2f, grid %.1f, %2.0f deg: radial width" % (ae, cell, ang),
                              max(mid, key=lambda r: abs(r.ae - ae)).ae, ae, 1.0))
    slot = side_cut(4.0, 0.1)          # the second pass in fresh material: a full slot
    results.append(_check("17b. full slot: chip thickness = chip load", min(r.engage for r in slot), 1.0, 0.5))
    ball = side_cut(4.0, 0.1, cutter=Cutter(4.0, "ball"))   # ball nose slot 1 mm deep: thinner near the tip
    ball_h = math.sqrt(2.0 ** 2 - (2.0 - 1.0) ** 2) / 2.0      # the side at the top of the cut faces sideways most
    results.append(_check("17c. ball nose slot 1 mm deep: chip thickness", ball[len(ball) // 2].engage, ball_h, 1.0))
    results.append(_check("17c. ball nose slot: axial depth", ball[len(ball) // 2].ap, 1.0, 1.0))

    # 17d: ramps inside a slot 2 mm deep (like DressupTag over a tag). Climbing out of it at 45 degrees cuts
    # nothing: no axial depth (the slot's wall beside the tool is not material it cuts). Going down at 45
    # degrees into the next 0.3 mm: axial depth 0.3, not the depth the ramp would reach further on.
    sim = HeightGridSim(0, 0, 60, 60, 0.0, 4.0, cell=0.1, cutter=Cutter(4.0))
    sim.run([("G0", {"X": 10, "Y": 30, "Z": 5}), ("G1", {"Z": -2, "F": FEED}),
             ("G1", {"X": 50, "F": FEED}), ("G0", {"Z": 5})])
    up = sim.run([("G0", {"X": 20, "Y": 30, "Z": 5}), ("G1", {"Z": -2, "F": FEED}),
                  ("G1", {"X": 21.5, "Z": -0.5, "F": FEED}), ("G0", {"Z": 5})])
    climb = max((max(0.0, r.ap) for r in up if r.points[-1][2] > r.points[0][2] + 1e-6), default=0.0)
    ok = climb <= 0.05
    print("%-4s 17d. climbing a ramp in a slot: axial depth %.3f (expected 0)" % ("OK" if ok else "FAIL", climb))
    results.append(ok)
    down = sim.run([("G0", {"X": 30, "Y": 30, "Z": 5}), ("G1", {"Z": -2, "F": FEED}),
                    ("G1", {"X": 30.3, "Z": -2.3, "F": FEED}), ("G1", {"X": 45, "F": FEED}), ("G0", {"Z": 5})])
    ramp = [r for r in down if r.points[-1][2] < r.points[0][2] - 1e-6 and r.ap > 0]
    results.append(_check("17d. ramp 45 degrees down 0.3 mm: axial depth",
                          max((r.ap for r in ramp), default=0.0), 0.3, 5.0))

    # 17e: a ball nose D4, 1 mm deep (square to the surface), next to an earlier pass 0.6 mm
    # beside it: chip thickness / chip load = sqrt(r^2 - (r - stepover)^2) / R, r = the ball's radius at
    # the top of the cut (textbook formula, 0.655). The same on a 45 degree slope, the tool going down it
    # (going up, its straight shank also cuts and the true value is lower, 0.618): the measurement is in 3D.
    def ball_pass(tilt_deg):
        phi = math.radians(tilt_deg)
        cs, sn = math.cos(phi), math.sin(phi)
        sim = HeightGridSim(0, 0, 60, 60, 50.0, 4.0, cell=0.1, cutter=Cutter(4.0, "ball"))
        sim.h[:, :] = (-(sim.xs - 30.0) * math.tan(phi))[None, :] + 20.0

        def tip(t, yl):                 # local (along, across, 1 mm deep) to the world tool tip
            return 30.0 + t * cs + 1.0 * sn, 30.0 + yl, 20.0 - t * sn + 1.0 * cs - 2.0

        def one(yl):
            p0, p1 = tip(-15.0, yl), tip(15.0, yl)
            return [("G0", {"X": p0[0], "Y": p0[1], "Z": 45}), ("G1", {"Z": p0[2], "F": FEED}),
                    ("G1", {"X": p1[0], "Y": p1[1], "Z": p1[2], "F": FEED}), ("G0", {"Z": 45})]
        sim.run(one(-0.6))
        recs = [r for r in sim.run(one(0.0)) if abs(r.points[-1][0] - r.points[0][0]) > 1e-6]
        mid = recs[len(recs) // 4: 3 * len(recs) // 4]
        return sorted(r.engage for r in mid)[len(mid) // 2]
    rt = math.sqrt(2.0 ** 2 - 1.0 ** 2)
    want = math.sqrt(rt ** 2 - (rt - 0.6) ** 2) / 2.0
    results.append(_check("17e. ball 0.6 mm beside an earlier pass: chip thickness", ball_pass(0.0), want, 3.0))
    results.append(_check("17e. the same down a 45 degree slope: chip thickness", ball_pass(45.0), want, 3.0))

    # Test 6: speed with ~50 000 tiny moves (like the Adaptive operations).
    import time
    sim = new_sim()
    cmds = [("G0", {"X": 5, "Y": 5, "Z": 8}), ("G1", {"Z": 5.5, "F": FEED})]
    for k in range(50000):
        a = k * 0.002
        cmds.append(("G1", {"X": 20 + (3 + a * 0.01) * math.cos(a * 4),
                            "Y": 20 + (3 + a * 0.01) * math.sin(a * 4),
                            "F": FEED}))
    t0 = time.time()
    recs = sim.run(cmds)
    dt = time.time() - t0
    ok = dt < 60
    print("%-4s 6. speed: 50 000 tiny moves took %.1f s, %d records" %
          ("OK" if ok else "FAIL", dt, len(recs)))
    results.append(ok)

    print()
    print("ALL TESTS PASSED" if all(results) else "SOME TESTS FAILED")
    return all(results)


if __name__ == "__main__":
    self_test()
