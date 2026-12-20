# Cammi - part_compare.py
# The simulated stock compared with the part (the job's model). Each spot of the height grid gets the
# part's top height (its surface rasterized onto the same 0.1 mm grid), and the stock's height at a moment of the job
# is compared with it: cut into the part (a gouge), material still on it (uncut), or within the tolerance.
#
# Horizontal tolerance: the stock is exact at each spot's centre (a spot is cut when the tool
# reaches its centre), so the part is compared at the centre too, but next to a wall within WALL_REACH: a spot is a
# gouge only if the stock is below the LOWEST part height within WALL_REACH of its centre, and uncut only if above the
# HIGHEST (where the part's height changes within one spot, it is read again at the four corners of a square
# WALL_REACH round the centre). A wall cut more than about WALL_REACH too far shows; a tool path along the outline
# or the 0.01 mm the tessellation is off does not. (The spot and its 8 neighbours alone missed a wall cut
# 0.1-0.15 mm too far.) Without the mesh (PartCompare(part_h) alone) the 8 neighbours are used.
# Spots outside the part's outline are not compared (stock around the part, tabs, fixture margin).
# Spots last cut by a thread mill are marked THREAD and left out of the counts: the part model has a plain hole or
# boss there, the stock has the thread form. Likewise spots last cut by a chamfer / deburr operation are EDGE (an
# edge break the model does not have; not a gouge; a chamfer cut too deep is then not seen).
#
# Data only (numpy); the FreeCAD part (tessellating the model) is part_heights_from_job. Self-test:
#   python cammi/part_compare.py

import numpy as np

TOLERANCE = 0.05          # mm: a gouge / uncut must be more than this
WALL_REACH = 0.02         # mm: next to a wall the part is read this far round each spot's centre
DEFLECTION = 0.01         # mm: how closely the model's curved surfaces are followed when tessellated
CHUNK = 4000000           # spots worked on at once while rasterizing (memory)

OUTSIDE, OK, GOUGE, UNCUT, THREAD, EDGE = 0, 1, 2, 3, 4, 5
NAMES = {OUTSIDE: "outside the part", OK: "within tolerance", GOUGE: "gouge", UNCUT: "uncut", THREAD: "thread",
         EDGE: "edge break"}
EDGE_KINDS = ("Deburr",)  # FreeCAD operation types that break edges on purpose (data_builder.op_kinds)


def rasterize(points, triangles, x0, y0, cell, nx, ny, mask=None):
    """The top height of a triangle mesh at each spot's centre ((ny, nx) float32; -inf where no triangle).
    points (n, 3), triangles (m, 3) indices, wound counter-clockwise seen from outside (as a solid's tessellation):
    the top of a solid is always a face looking up, so faces looking down (and vertical ones) are skipped. If no
    face looks up (the winding the other way round), all are used. mask ((ny, nx) bool): only these spots are
    worked out (the rest stay -inf)."""
    top = np.full(ny * nx, -np.inf, dtype=np.float64)
    if len(triangles) == 0:
        return top.reshape(ny, nx).astype(np.float32)
    P = np.asarray(points, dtype=np.float64)
    T = np.asarray(triangles, dtype=np.int64)
    a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
    # signed area in plan; vertical triangles (zero area) cover no spot centre
    area = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    keep = area > 1e-12
    if not keep.any():
        keep = np.abs(area) > 1e-12
    a, b, c, area = a[keep], b[keep], c[keep], area[keep]
    # the plane of each triangle: z = a_z + gx (x - a_x) + gy (y - a_y)
    nrm = np.cross(b - a, c - a)
    gx, gy = -nrm[:, 0] / nrm[:, 2], -nrm[:, 1] / nrm[:, 2]
    # row by row (a long thin triangle's bounding box covers many more spots than it does): the rows of spot
    # centres each triangle crosses, centre = origin + (i + 0.5) cell
    ylo = np.minimum(np.minimum(a[:, 1], b[:, 1]), c[:, 1])
    yhi = np.maximum(np.maximum(a[:, 1], b[:, 1]), c[:, 1])
    iy0 = np.clip(np.ceil((ylo - y0) / cell - 0.5 - 1e-9), 0, ny).astype(np.int64)
    iy1 = np.clip(np.floor((yhi - y0) / cell - 0.5 + 1e-9), -1, ny - 1).astype(np.int64)
    nr = np.maximum(iy1 - iy0 + 1, 0)
    tri = np.repeat(np.arange(len(nr)), nr)
    iy = iy0[tri] + (np.arange(int(nr.sum())) - np.repeat(np.cumsum(nr) - nr, nr))
    if mask is not None:
        rows = mask.any(axis=1)
        sel = rows[iy]
        tri, iy = tri[sel], iy[sel]
    y = y0 + (iy + 0.5) * cell
    # where the row crosses the triangle: between the lowest and highest crossing of its three edges
    xmin = np.full(len(tri), np.inf)
    xmax = np.full(len(tri), -np.inf)
    for P, Q in ((a, b), (b, c), (c, a)):
        py, qy, px, qx = P[tri, 1], Q[tri, 1], P[tri, 0], Q[tri, 0]
        ok = (np.minimum(py, qy) <= y + 1e-9) & (np.maximum(py, qy) >= y - 1e-9) & (py != qy)
        x = np.where(ok, px + (y - py) * (qx - px) / np.where(py != qy, qy - py, 1.0), np.nan)
        xmin = np.where(ok, np.minimum(xmin, x), xmin)
        xmax = np.where(ok, np.maximum(xmax, x), xmax)
    good = np.isfinite(xmin) & np.isfinite(xmax)
    jx0 = np.clip(np.ceil((np.where(good, xmin, 0.0) - x0) / cell - 0.5 - 1e-9), 0, nx).astype(np.int64)
    jx1 = np.clip(np.floor((np.where(good, xmax, 0.0) - x0) / cell - 0.5 + 1e-9), -1, nx - 1).astype(np.int64)
    span = np.where(good, np.maximum(jx1 - jx0 + 1, 0), 0)
    has = span > 0
    tri, iy, y, jx0, span = tri[has], iy[has], y[has], jx0[has], span[has]
    ends = np.cumsum(span)
    start = 0
    while start < len(span):
        base = ends[start - 1] if start else 0
        stop = max(int(np.searchsorted(ends, base + CHUNK, side="right")), start + 1)
        cnt = span[start:stop]
        row = np.repeat(np.arange(start, stop), cnt)
        ix = jx0[row] + (np.arange(int(cnt.sum())) - np.repeat(np.cumsum(cnt) - cnt, cnt))
        if mask is not None:
            sel = mask[iy[row], ix]
            row, ix = row[sel], ix[sel]
        t = tri[row]
        px = x0 + (ix + 0.5) * cell
        z = a[t, 2] + gx[t] * (px - a[t, 0]) + gy[t] * (y[row] - a[t, 1])
        # the highest z per spot: write in rising order of z (the last write of a spot wins), then keep the
        # higher of this chunk and what earlier chunks found (np.maximum.at is ten times slower)
        idx = iy[row] * nx + ix
        order = np.argsort(z, kind="stable")
        part = np.full(ny * nx, -np.inf)
        part[idx[order]] = z[order]
        np.maximum(top, part, out=top)
        start = stop
    return top.reshape(ny, nx).astype(np.float32)


def compare_from_job(job, sim, tolerance=TOLERANCE, deflection=DEFLECTION):
    """A PartCompare for the job's model on the simulation grid, with the fine check next to walls; None when the
    job has no model with a shape."""
    mesh = part_mesh_from_job(job, deflection)
    if mesh is None:
        return None
    P, T = mesh
    grid = (sim.xmin, sim.ymin, sim.cell, sim.nx, sim.ny)
    part_h = rasterize(P, T, *grid)

    def sample(dx, dy, mask):
        x0, y0, cell, nx, ny = grid
        return rasterize(P, T, x0 + dx, y0 + dy, cell, nx, ny, mask=mask)
    return PartCompare(part_h, tolerance, sample=sample)


def part_heights_from_job(job, sim, deflection=DEFLECTION):
    """The part's top height per spot of the simulation grid ((ny, nx) float32, -inf outside the part), from the
    job's model objects (their placed shapes), tessellated to `deflection`."""
    mesh = part_mesh_from_job(job, deflection)
    if mesh is None:
        return None
    return rasterize(mesh[0], mesh[1], sim.xmin, sim.ymin, sim.cell, sim.nx, sim.ny)


def part_mesh_from_job(job, deflection=DEFLECTION):
    """The job's model objects (their placed shapes) as one triangle mesh (points, triangles), or None."""
    pts, tris = [], []
    off = 0
    for obj in list(getattr(job.Model, "Group", [])):
        shape = getattr(obj, "Shape", None)
        if shape is None or shape.isNull():
            continue
        p, f = shape.tessellate(deflection)
        if not f:
            continue
        pts.append(np.array([(v.x, v.y, v.z) for v in p], dtype=np.float64))
        tris.append(np.asarray(f, dtype=np.int64) + off)
        off += len(p)
    if not pts:
        return None
    return np.concatenate(pts), np.concatenate(tris)


def _neighbourhood(a, fn, fill):
    """fn (np.minimum / np.maximum) of each spot and its 8 neighbours; outside the grid counts as fill."""
    p = np.pad(a, 1, constant_values=fill)
    out = p[1:-1, 1:-1].copy()
    ny, nx = a.shape
    for dy in (0, 1, 2):
        for dx in (0, 1, 2):
            if dy == 1 and dx == 1:
                continue
            out = fn(out, p[dy:dy + ny, dx:dx + nx])
    return out


class PartCompare:
    """The part's heights, ready to compare any state of the stock with: the lowest and highest part height that
    counts at each spot (lo / hi) are worked out once. sample(dx, dy, mask): the part's heights at the centres moved
    by (dx, dy), for the masked spots (compare_from_job); without it the spot and its 8 neighbours count."""

    def __init__(self, part_h, tolerance=TOLERANCE, sample=None, reach=WALL_REACH):
        self.part_h = part_h
        self.tolerance = float(tolerance)
        self.inside = np.isfinite(part_h)
        lo3 = _neighbourhood(part_h, np.minimum, -np.inf)            # -inf next to the outline
        hi_src = np.where(self.inside, part_h, -np.inf)
        hi3 = _neighbourhood(hi_src, np.maximum, -np.inf)
        self.n_wall = 0
        if sample is None:
            self.lo, self.hi = lo3, hi3
            return
        # where the part's height changes within one spot (walls, the outline, steep slopes): read it again at the
        # corners of a square `reach` round the centre (a straight wall crossing the square leaves a corner on each
        # side); elsewhere the centre's own height
        with np.errstate(invalid="ignore"):
            wall = self.inside & ~(hi3 - lo3 <= self.tolerance)
        self.n_wall = int(wall.sum())
        self.lo = np.where(self.inside, part_h, -np.inf).astype(np.float32)
        self.hi = self.lo.copy()
        if self.n_wall:
            lo, hi = self.lo[wall], self.hi[wall]
            for dx, dy in ((-reach, -reach), (reach, -reach), (-reach, reach), (reach, reach)):
                z = sample(dx, dy, wall)[wall]
                lo = np.minimum(lo, z)                                # outside the part (-inf): never a gouge
                hi = np.where(np.isfinite(z), np.maximum(hi, z), hi)
            self.lo[wall], self.hi[wall] = lo, hi

    def classify(self, h, thread=None, edge=None, view=None):
        """Per spot OUTSIDE / OK / GOUGE / UNCUT / THREAD / EDGE (uint8) and how far off (mm: negative = into the
        part, positive = material left; 0 where within tolerance or not compared). h: the stock heights; thread /
        edge: spots last cut by a thread mill / an edge break operation (bool) or None. view = (off, f, i0, i1):
        h is every f-th spot from off (the stock view's display grid), rows i0..i1 of it."""
        tol = self.tolerance
        ins, lo, hi = self.inside, self.lo, self.hi
        if view is not None:
            off, f, i0, i1 = view
            ins, lo, hi = (a[off::f, off::f][i0:i1] for a in (ins, lo, hi))
        cls = np.full(h.shape, OUTSIDE, dtype=np.uint8)
        dev = np.zeros(h.shape, dtype=np.float32)
        gouge = ins & (h < lo - tol)
        uncut = ins & (h > hi + tol)
        cls[ins] = OK
        cls[gouge] = GOUGE
        cls[uncut] = UNCUT
        dev[gouge] = (h - lo)[gouge]
        dev[uncut] = (h - hi)[uncut]
        for mask, kind in ((thread, THREAD), (edge, EDGE)):
            if mask is not None:
                t = ins & mask & (cls != OK)
                cls[t] = kind
                dev[t] = 0.0
        return cls, dev

    def counts(self, cls):
        return {NAMES[k]: int((cls == k).sum()) for k in NAMES}


# The stock view's colors: plain red / green / blue numbers 0..1. Uncut and gouge get darker the further
# off (up to SHADE_MM); the rest one color each. Outside the part: the raw stock's grey.
COLOR_OUTSIDE = (0.55, 0.58, 0.62)
COLOR_OK = (0.50, 0.74, 0.46)
COLOR_THREAD = (0.48, 0.37, 0.65)
COLOR_EDGE = (0.90, 0.63, 0.13)
GOUGE_LIGHT, GOUGE_DARK = (0.96, 0.55, 0.62), (0.75, 0.05, 0.18)
UNCUT_LIGHT, UNCUT_DARK = (0.62, 0.79, 0.88), (0.03, 0.27, 0.58)
SHADE_MM = 1.0


def colors_of(cls, dev):
    """(n, 3) float32 colors for classes and deviations (flat arrays)."""
    out = np.empty((cls.size, 3), dtype=np.float32)
    c, d = cls.ravel(), dev.ravel()
    for kind, col in ((OUTSIDE, COLOR_OUTSIDE), (OK, COLOR_OK), (THREAD, COLOR_THREAD), (EDGE, COLOR_EDGE)):
        out[c == kind] = col
    for kind, light, dark in ((GOUGE, GOUGE_LIGHT, GOUGE_DARK), (UNCUT, UNCUT_LIGHT, UNCUT_DARK)):
        m = c == kind
        if m.any():
            t = np.clip(np.abs(d[m]) / SHADE_MM, 0.0, 1.0)[:, None]
            out[m] = np.asarray(light) * (1.0 - t) + np.asarray(dark) * t
    return out


def record_flags(records, flag):
    """One bool per record, and a last False for the raw stock (owner -1 or past the end)."""
    return np.array([bool(flag(r)) for r in records] + [False], dtype=bool)


def flags_at(flags, owner):
    """The flag of the record that last cut each spot (owner: the stock's owner grid, or part of it)."""
    n = len(flags) - 1
    return flags[np.where((owner >= 0) & (owner < n), owner, n)]


def thread_flags(records):
    return record_flags(records, lambda r: getattr(r, "info", {}).get("approximate"))


def edge_flags(records, kinds):
    edge_ops = {label for label, kind in kinds.items() if kind in EDGE_KINDS}
    return record_flags(records, lambda r: r.op in edge_ops)


def label_areas(mask):
    """Connected areas of a bool grid (8 neighbours): (labels int32 grid, 0 = none; number of areas). By runs of
    spots along each row joined with the runs they touch in the row below (union-find over runs): the work goes
    with the number of runs, not of spots. (scipy's label is fast too, but importing scipy takes ~0.9 s.)"""
    ny, nx = mask.shape
    lab = np.zeros((ny, nx), dtype=np.int32)
    if not mask.any():
        return lab, 0
    p = np.zeros((ny, nx + 2), dtype=np.int8)
    p[:, 1:-1] = mask
    d = np.diff(p, axis=1)
    ry, rs = np.nonzero(d == 1)                # run starts (column), row by row in order
    _ry2, re = np.nonzero(d == -1)             # run ends (exclusive), same order
    n = len(ry)
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    row_first = np.searchsorted(ry, np.arange(ny + 1))
    for y in range(1, ny):
        a0, a1 = row_first[y - 1], row_first[y]          # runs of the row below
        b0, b1 = row_first[y], row_first[y + 1]          # runs of this row
        i, k = a0, b0
        while i < a1 and k < b1:
            # touching with 8 neighbours: [rs, re) of one within one spot of the other
            if rs[i] <= re[k] and rs[k] <= re[i]:
                ra, rb = find(i), find(k)
                if ra != rb:
                    parent[max(ra, rb)] = min(ra, rb)
            if re[i] < re[k]:
                i += 1
            else:
                k += 1
    roots = np.array([find(a) for a in range(n)])
    uniq, ids = np.unique(roots, return_inverse=True)
    ids = ids + 1
    for r in range(n):
        lab[ry[r], rs[r]:re[r]] = ids[r]
    return lab, len(uniq)


def gouge_areas(cls, dev, owner):
    """The gouges as connected areas, deepest first: [dict(spots, depth (mm, > 0), worst (iy, ix),
    owners (the pieces that last cut its spots, an int array), width (spots: the area's spots over its longest side;
    a wall cut too far is a band about one spot wide however deep the wall is))]."""
    lab, n = label_areas(cls == GOUGE)
    if n == 0:
        return []
    idx = lab.ravel()
    sel = idx > 0
    ids, d, own = idx[sel], dev.ravel()[sel], owner.ravel()[sel]
    flat = np.nonzero(sel)[0]
    order = np.lexsort((d, ids))               # per area, deepest (most negative) first
    ids_o = ids[order]
    first = np.r_[True, ids_o[1:] != ids_o[:-1]]
    starts = np.nonzero(first)[0]
    ends = np.r_[starts[1:], len(ids_o)]
    nx = cls.shape[1]
    out = []
    for s0, s1 in zip(starts, ends):
        k = order[s0]
        f = flat[order[s0:s1]]
        fy, fx = f // nx, f % nx
        longest = max(int(fy.max() - fy.min()) + 1, int(fx.max() - fx.min()) + 1)
        out.append({"spots": int(s1 - s0), "depth": float(-d[k]), "worst": (int(flat[k] // nx), int(flat[k] % nx)),
                    "owners": np.unique(own[order[s0:s1]]), "width": (s1 - s0) / float(longest)})
    out.sort(key=lambda a: -a["depth"])
    return out


# ---- self-test -------------------------------------------------------------------------------------------
def _self_test():
    results = []
    # a box 10 x 10, top at 5, on a 0.1 grid of 20 x 20 mm starting at 0, made of two triangles on top and two at
    # the bottom (the sides are vertical: skipped)
    pts = [(5, 5, 5), (15, 5, 5), (15, 15, 5), (5, 15, 5), (5, 5, 0), (15, 5, 0), (15, 15, 0), (5, 15, 0)]
    tris = [(0, 1, 2), (0, 2, 3), (4, 6, 5), (4, 7, 6), (0, 1, 5), (0, 5, 4)]
    h = rasterize(pts, tris, 0.0, 0.0, 0.1, 200, 200)
    inside = np.isfinite(h)
    ok = abs(int(inside.sum()) - 100 * 100) <= 2 * 100 and np.allclose(h[inside], 5.0)
    print("%-4s 1. box top rasterized: %d spots (10 000 by hand), all at 5.0" % ("OK" if ok else "FAIL", inside.sum()))
    results.append(ok)
    # a ramp: z = x / 10 over x 0..10, the height at a centre follows it
    pts = [(0, 0, 0), (10, 0, 1), (10, 10, 1), (0, 10, 0)]
    r = rasterize(pts, [(0, 1, 2), (0, 2, 3)], 0.0, 0.0, 0.1, 100, 100)
    xs = (np.arange(100) + 0.5) * 0.1
    ok = np.allclose(r, (xs / 10.0)[None, :], atol=1e-5)
    print("%-4s 2. ramp heights follow the plane" % ("OK" if ok else "FAIL"))
    results.append(ok)
    # comparing: the stock cut exactly to the box's top (ok), one dip 0.3 deep (gouge), one bump 0.2 (uncut);
    # a tool path along the outline that takes one row of spots of the part (horizontal tolerance: no gouge)
    pc = PartCompare(h, 0.05)
    stock = np.where(inside, 5.0, 0.0).astype(np.float32)
    stock[100, 100] = 4.7
    stock[120, 120] = 5.2
    stock[50, 60:140] = 0.0                     # the first row inside the box's edge at y = 5.05
    cls, dev = pc.classify(stock)
    cnt = pc.counts(cls)
    ok = (cls[100, 100] == GOUGE and abs(dev[100, 100] + 0.3) < 1e-5 and cls[120, 120] == UNCUT
          and abs(dev[120, 120] - 0.2) < 1e-5 and cnt["gouge"] == 1 and cnt["uncut"] == 1)
    print("%-4s 3. compare: gouge %.2f, uncut %.2f, counts %s" % ("OK" if ok else "FAIL", dev[100, 100], dev[120, 120],
                                                                    cnt))
    results.append(ok)
    thread = np.zeros_like(inside)
    thread[100, 100] = True
    cls, dev = pc.classify(stock, thread)
    ok = cls[100, 100] == THREAD and pc.counts(cls)["gouge"] == 0
    cls, dev = pc.classify(stock, None, thread)
    ok = ok and cls[100, 100] == EDGE and pc.counts(cls)["gouge"] == 0
    print("%-4s 4. a gouge cut by a thread mill counts as thread, by a chamfer as edge break" % ("OK" if ok else "FAIL"))
    results.append(ok)
    # the fine check next to walls. The box's wall at y = 5.0: the first row of spots inside (centres at
    # 5.05, 0.05 inside) cut away shows as a gouge now; with the wall at 5.04 (0.01 inside) it does not
    for wall_y, want in ((5.0, True), (5.04, False)):
        pts = [(5, wall_y, 5), (15, wall_y, 5), (15, 15, 5), (5, 15, 5)]
        tri = [(0, 1, 2), (0, 2, 3)]
        hb = rasterize(pts, tri, 0.0, 0.0, 0.1, 200, 200)
        pcf = PartCompare(hb, 0.05, sample=lambda dx, dy, m, pts=pts: rasterize(pts, tri, dx, dy, 0.1, 200, 200, mask=m))
        st = np.where(np.isfinite(hb), 5.0, 0.0).astype(np.float32)
        st[50, 60:140] = 0.0
        cls, dev = pcf.classify(st)
        got = bool((cls[50, 60:140] == GOUGE).all())
        ok = got == want and int((cls == GOUGE).sum()) == (80 if want else 0)
        print("%-4s 5. wall at y %.2f, the row at 5.05 cut away: %s (want %s), %d spots read again near walls"
              % ("OK" if ok else "FAIL", wall_y, "gouge" if got else "no gouge", "gouge" if want else "no gouge",
                 pcf.n_wall))
        results.append(ok)
    # the mask: only the masked spots are worked out
    m = np.zeros((200, 200), dtype=bool)
    m[100, 100] = True
    hm = rasterize([(5, 5, 5), (15, 5, 5), (15, 15, 5), (5, 15, 5)], [(0, 1, 2), (0, 2, 3)], 0.0, 0.0, 0.1, 200, 200,
                   mask=m)
    ok = int(np.isfinite(hm).sum()) == 1 and hm[100, 100] == 5.0
    print("%-4s 6. rasterize with a mask: only the masked spot" % ("OK" if ok else "FAIL"))
    results.append(ok)
    # gouge areas: two separate dips, the deeper first, with the pieces that cut them
    cls = np.full((50, 50), OK, dtype=np.uint8)
    dev = np.zeros((50, 50), dtype=np.float32)
    own = np.zeros((50, 50), dtype=np.int32)
    cls[5:8, 5:8], dev[5:8, 5:8], own[5:8, 5:8] = GOUGE, -0.1, 3
    dev[6, 6] = -0.2
    cls[30:32, 40:45], dev[30:32, 40:45], own[30:32, 40:45] = GOUGE, -0.4, 7
    own[31, 44] = 8
    areas = gouge_areas(cls, dev, own)
    ok = (len(areas) == 2 and areas[0]["spots"] == 10 and abs(areas[0]["depth"] - 0.4) < 1e-6
          and list(areas[0]["owners"]) == [7, 8] and areas[1]["worst"] == (6, 6) and areas[1]["spots"] == 9)
    print("%-4s 7. gouge areas: %s" % ("OK" if ok else "FAIL", [(a["spots"], round(a["depth"], 2), a["worst"],
                                                               list(a["owners"])) for a in areas]))
    results.append(ok)
    print("ALL TESTS PASSED" if all(results) else "SOME TESTS FAILED")
    return all(results)


if __name__ == "__main__":
    _self_test()
