"""Pitched roofs for the 3D scene and the 3D export.

Geometry adapted from OpenGeoWorld (apps/web/src/roofs.js, (c) Joan Perez / Urban Geo Analytics, MIT licence,
https://github.com/perezjoan/opengeoworld). A roof is the lower envelope of a few planes (one per roof face):
    height(p) = eaves + min_k f_k(p),   f_k linear in the footprint plane (east, north).
That covers flat (no planes), skillion (1), gabled (2) and hipped (one per edge of a convex footprint, or the four
sides of its oriented bounding box). Each face is the part of the footprint where its plane is the lowest: a convex
clip by half-planes, so faces are exact planar polygons. Walls take their top from the same function, so gable ends
are real triangular walls.

Added here: the shape, ridge direction, eaves height and rise are fitted to the LiDAR surface model where there is
one (least squares, with outliers such as chimneys and overhanging trees dropped), instead of guessed.
"""
import math
import numpy as np

SHAPES = ("flat", "gabled", "hipped", "skillion")


# ---------------------------------------------------------------- 2D helpers
def polygon_area(r):
    a = 0.0
    for i in range(len(r)):
        p, q = r[i], r[(i + 1) % len(r)]
        a += p[0] * q[1] - q[0] * p[1]
    return a / 2


def _cross(o, a, b):
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def convex_hull(points):
    pts = sorted(map(tuple, points))
    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= 0: lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= 0: upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def oriented_box(ring):
    """Minimum-area oriented bounding box: dict(o centre, u long axis, v short axis, L, W, area, hull_area), L >= W."""
    hull = convex_hull(ring)
    best = None
    for i in range(len(hull)):
        ex, ey = hull[(i + 1) % len(hull)][0] - hull[i][0], hull[(i + 1) % len(hull)][1] - hull[i][1]
        ln = math.hypot(ex, ey)
        if ln < 1e-6: continue
        u = (ex / ln, ey / ln); v = (-u[1], u[0])
        xs = [p[0] * u[0] + p[1] * u[1] for p in hull]; ys = [p[0] * v[0] + p[1] * v[1] for p in hull]
        area = (max(xs) - min(xs)) * (max(ys) - min(ys))
        if best is None or area < best[0]: best = (area, u, v, min(xs), max(xs), min(ys), max(ys))
    if best is None: return None
    area, u, v, x0, x1, y0, y1 = best
    if x1 - x0 < y1 - y0:                                   # long axis = u
        u, v = v, (-u[0], -u[1]); x0, x1, y0, y1 = y0, y1, -x1, -x0
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    return dict(o=(u[0] * cx + v[0] * cy, u[1] * cx + v[1] * cy), u=u, v=v, L=x1 - x0, W=y1 - y0, area=area,
                hull_area=abs(polygon_area(hull)))


def _clip_half(poly, f):
    """Clip a polygon by the half-plane f(p) <= 0, f = (a, b, c): a*e + b*n + c."""
    val = lambda p: f[0] * p[0] + f[1] * p[1] + f[2]
    out = []
    for i in range(len(poly)):
        p, q = poly[i], poly[(i + 1) % len(poly)]
        vp, vq = val(p), val(q)
        if vp <= 1e-9: out.append(p)
        if (vp <= 1e-9) != (vq <= 1e-9):
            t = vp / (vp - vq); out.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))
    return out


def _dist_fn(n, p0, s):
    """Linear function = s * (distance from the line through p0 with inward unit normal n)."""
    return (n[0] * s, n[1] * s, -(n[0] * p0[0] + n[1] * p0[1]) * s)


def _ev(f, p):
    return f[0] * p[0] + f[1] * p[1] + f[2]


# ---------------------------------------------------------------- roof
class Roof:
    """kind, rise (m above the eaves), fns (planes), faces [(poly, fn or None)]; height_at(p), wall_top(p0, p1)."""

    def __init__(self, kind, rise, fns, faces):
        self.kind, self.rise, self.fns, self.faces = kind, rise, fns, faces
        self.tilt = None                      # (a, b, ox, oy): eaves rising a per metre east, b per metre north of o

    def set_tilt(self, a, b, o, min_slope=0.01):
        """Let the whole roof slope along the building (stepped terraces on hills); ignored when nearly level."""
        self.tilt = (float(a), float(b), float(o[0]), float(o[1])) if math.hypot(a, b) >= min_slope else None

    def _lift(self, p):
        if not self.tilt: return 0.0
        a, b, ox, oy = self.tilt
        return a * (p[0] - ox) + b * (p[1] - oy)

    def height_at(self, p):
        """Height above the eaves at the box centre (negative where a sloping roof runs downhill)."""
        h = max(0.0, min(_ev(f, p) for f in self.fns)) if self.fns else 0.0
        return h + self._lift(p)

    def heights(self, pts):
        """Vectorised height_at for an (n, 2) array."""
        h = np.maximum(0.0, (pts @ np.array(self.fns)[:, :2].T + np.array(self.fns)[:, 2]).min(axis=1)) if self.fns else np.zeros(len(pts))
        if self.tilt:
            a, b, ox, oy = self.tilt; h = h + a * (pts[:, 0] - ox) + b * (pts[:, 1] - oy)
        return h

    def wall_top(self, p0, p1):
        """Roof height along a wall p0 -> p1: piecewise linear, breakpoints where two planes cross. [(t, h)]."""
        ts = {0.0, 1.0}
        for i in range(len(self.fns)):
            for j in range(i + 1, len(self.fns)):
                a0 = _ev(self.fns[i], p0) - _ev(self.fns[j], p0); a1 = _ev(self.fns[i], p1) - _ev(self.fns[j], p1)
                if (a0 > 0) != (a1 > 0) and abs(a0 - a1) > 1e-9:
                    t = a0 / (a0 - a1)
                    if 1e-4 < t < 1 - 1e-4: ts.add(t)
        return [(t, self.height_at((p0[0] + t * (p1[0] - p0[0]), p0[1] + t * (p1[1] - p0[1])))) for t in sorted(ts)]


def _halfplane(f, bounds):
    """The part of a square around `bounds` where f(p) <= 0, as a shapely Polygon (possibly empty)."""
    from shapely.geometry import Polygon
    x0, y0, x1, y1 = bounds; pad = max(x1 - x0, y1 - y0) + 10
    sq = [(x0 - pad, y0 - pad), (x1 + pad, y0 - pad), (x1 + pad, y1 + pad), (x0 - pad, y1 + pad)]
    c = _clip_half(sq, f)
    return Polygon(c) if len(c) >= 3 else Polygon()


def _rings(geom):
    return [list(g.exterior.coords)[:-1] for g in getattr(geom, "geoms", [geom])
            if g.geom_type == "Polygon" and not g.is_empty and g.area > 0.05]


def _faces(outer, fns):
    """Roof faces: where each plane is the lowest and above the eaves, plus a flat part at eaves level where all
    planes are below it (e.g. rear offshoots of a terrace under a ridge fitted to the main block)."""
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    P = Polygon(outer)
    if not P.is_valid: P = P.buffer(0)
    bd = P.bounds; faces = []
    for k, fk in enumerate(fns):
        reg = P.intersection(_halfplane((-fk[0], -fk[1], -fk[2]), bd))          # f_k >= 0
        for j, fj in enumerate(fns):
            if j == k or reg.is_empty: continue
            reg = reg.intersection(_halfplane((fk[0] - fj[0], fk[1] - fj[1], fk[2] - fj[2]), bd))
        faces += [(r, fk) for r in _rings(reg)]
    below = P.intersection(unary_union([_halfplane(f, bd) for f in fns])) if fns else P
    faces += [(r, None) for r in _rings(below)]
    return faces


def flat_roof(outer):
    return Roof("flat", 0.0, [], [(list(outer), None)])


def make_roof(outer, shape, rise, holes=(), min_fill=0.8, across=False, flip=False, ridge=None):
    """Build the roof of one building.
    outer: CCW ring [(e, n)...] in metres; shape: 'flat' | 'gabled' | 'hipped' | 'pyramidal' | 'skillion' | 'auto';
    rise: roof height above the eaves (m); across: gabled ridge along the short side of the footprint (terraced
    houses), skillion falling along the long side; flip: skillion falling the other way.
    ridge: (t, w) for a gabled roof whose ridge is not on the footprint's centre line: the ridge at offset t from the
    box centre across the ridge direction, eaves at t - w and t + w. This fits terraces with rear offshoots and other
    footprints that aren't box-like, which otherwise get flat roofs."""
    outer = [tuple(p) for p in outer]
    if shape == "flat" or holes or not rise > 0.3: return flat_roof(outer)
    box = oriented_box(outer)
    if not box or box["W"] < 3: return flat_roof(outer)
    area = abs(polygon_area(outer))
    convex = area / max(box["hull_area"], 1e-9) > 0.97
    rectish = area / max(box["area"], 1e-9) > min_fill
    if not convex and not rectish and not (ridge and shape == "gabled"): return flat_roof(outer)
    kind = shape
    if kind == "auto": kind = "gabled" if box["L"] / box["W"] >= 1.8 else "hipped"
    if kind == "pyramidal": kind = "hipped"
    if kind not in ("gabled", "hipped", "skillion"): kind = "hipped"      # dome, mansard ... drawn as hipped
    o, u, v, L, W = box["o"], box["u"], box["v"], box["L"], box["W"]
    if across and kind in ("gabled", "skillion"):                        # swap the roles of the two axes
        u, v, L, W = v, (-u[0], -u[1]), W, L
    neg = lambda a: (-a[0], -a[1])
    at = lambda x, y: (o[0] + u[0] * x + v[0] * y, o[1] + u[1] * x + v[1] * y)
    if kind == "gabled" and ridge:
        t, w = ridge; rise = min(rise, w * 1.4, 12.0)
        s = rise / w
        fns = [_dist_fn(v, at(0, t - w), s), _dist_fn(neg(v), at(0, t + w), s)]
        faces = _faces(outer, fns)
        return Roof("gabled", rise, fns, faces) if any(fn for _, fn in faces) else flat_roof(outer)
    rise = min(rise, W * 0.7, 12.0)                                      # no needle roofs
    if kind == "skillion":
        fns = [_dist_fn(neg(v), at(0, W / 2), rise / W)] if flip else [_dist_fn(v, at(0, -W / 2), rise / W)]
    elif kind == "gabled":
        s = rise / (W / 2)
        fns = [_dist_fn(v, at(0, -W / 2), s), _dist_fn(neg(v), at(0, W / 2), s)]
    elif convex and len(outer) <= 16:                                    # hipped on the real footprint: a plane per edge
        fns = []
        for i in range(len(outer)):
            p, q = outer[i], outer[(i + 1) % len(outer)]
            ln = math.hypot(q[0] - p[0], q[1] - p[1])
            if ln < 0.3: continue
            fns.append(_dist_fn((-(q[1] - p[1]) / ln, (q[0] - p[0]) / ln), p, 1.0))   # inward normal of a CCW ring
    else:
        fns = [_dist_fn(v, at(0, -W / 2), 1.0), _dist_fn(neg(v), at(0, W / 2), 1.0),
               _dist_fn(u, at(-L / 2, 0), 1.0), _dist_fn(neg(u), at(L / 2, 0), 1.0)]

    faces = _faces(outer, fns)
    if kind == "hipped":                                                  # scale so the highest point is at `rise`
        top = max((_ev(fn, p) for poly, fn in faces if fn for p in poly), default=0.0)
        if top < 0.5: return flat_roof(outer)
        s = rise / top
        fns = [(f[0] * s, f[1] * s, f[2] * s) for f in fns]
        faces = [(p, fn and (fn[0] * s, fn[1] * s, fn[2] * s)) for p, fn in faces]
    if not any(fn for _, fn in faces): return flat_roof(outer)
    return Roof(kind, rise, fns, faces)


# ---------------------------------------------------------------- fitting to the surface model
MAX_SLOPE = 0.2           # steepest roof-line slope along a building fitted (stepped terraces on hills)
MIN_TILT_LENGTH = 15.0    # buildings shorter than this keep level eaves


def _lsq(cols, z):
    """Least squares z ~ cols, refitted once without outliers (chimneys, dormers, trees). (coef, residuals)."""
    A = np.column_stack(cols)
    keep = np.ones(len(z), bool)
    for _ in range(2):
        c, *_ = np.linalg.lstsq(A[keep], z[keep], rcond=None)
        res = z - A @ c
        mad = np.median(np.abs(res[keep] - np.median(res[keep]))) * 1.4826 + 0.05
        nk = np.abs(res) < 2.5 * mad
        if nk.sum() < max(6, A.shape[1] + 2): break
        keep = nk
    return c, z - A @ c


def _robust_rms(res):
    """RMS of residuals without outliers (as the fits drop them), so roofs are compared on the same footing."""
    keep = np.abs(res - np.median(res)) < 2.5 * (np.median(np.abs(res - np.median(res))) * 1.4826 + 0.05)
    rr = res[keep] if keep.sum() >= 6 else res
    return float(np.sqrt(np.mean(rr ** 2)))


def _fit_cols(g, tl, z, tilt):
    """z ~ e + r*g (+ s*tl when tilt; tl = distance along the building): (e, r, s). The slope term is dropped if it
    comes out implausible."""
    n = len(z); cols = [np.ones(n)] + ([g] if g is not None else [])
    if tilt:
        c, _ = _lsq(cols + [tl], z)
        if abs(c[-1]) <= MAX_SLOPE:
            return float(c[0]), float(c[1]) if g is not None else 0.0, float(c[-1])
    c, _ = _lsq(cols, z)
    return float(c[0]), float(c[1]) if g is not None else 0.0, 0.0


def _ridge_search(outer, pts, z, across, tilt=False, wmax=8.0, step=0.5):
    """Best gabled ridge (t, w) along one axis of the box; (rms, t, w) or None. Interior pixels only fix the ridge
    height and the pitch, so one eaves line is held on a wall of the footprint (the front, or the back when the
    offshoots are in front) and the half-width w is searched, by least squares (with a slope along the building
    when `tilt`)."""
    box = oriented_box(outer)
    if not box: return None
    a = (-box["u"][0], -box["u"][1]) if across else box["v"]          # the axis make_roof slopes along
    o = np.array(box["o"]); ring = np.array(outer)
    xy = pts - o
    tl = xy @ np.array(box["u"])                                    # along the building, for the slope term
    tp = xy @ np.array(a); tr = (ring - o) @ np.array(a)
    lo, hi = tr.min(), tr.max()
    half = (hi - lo) / 2
    ws = np.unique(np.r_[np.arange(1.5, min(wmax, half) + 1e-9, step), [half] if half <= wmax else []])
    if not len(ws): return None
    T, Wd = np.r_[lo + ws, hi - ws], np.r_[ws, ws]
    G0 = np.maximum(0.0, 1 - np.abs(tp[None, :] - T[:, None]) / Wd[:, None])    # combos x pixels
    keep = np.ones(len(z), bool)
    for _ in range(2):                                              # second pass without outliers (chimneys ...)
        G, zz = G0[:, keep], z[keep]
        cols = [np.ones_like(G), G] + ([np.broadcast_to(tl[keep], G.shape)] if tilt else [])
        A = np.stack(cols, axis=2)                                  # combos x pixels x params
        M = np.einsum("kpi,kpj->kij", A, A) + np.eye(A.shape[2]) * 1e-9
        c = np.linalg.solve(M, np.einsum("kpi,p->ki", A, zz)[..., None])[..., 0]
        pred = np.einsum("kpi,ki->kp", A, c)
        rms = np.sqrt(np.mean((zz[None, :] - pred) ** 2, axis=1))
        r = c[:, 1]; cover = (G > 0).mean(axis=1)
        ok = (cover >= 0.5) & (r >= 1.0) & (r <= np.minimum(1.4 * Wd, 12.0))
        if tilt: ok &= np.abs(c[:, 2]) <= MAX_SLOPE
        if not ok.any(): return None
        k = int(np.argmin(np.where(ok, rms, np.inf)))
        full = np.stack([np.ones(len(z)), G0[k]] + ([tl] if tilt else []), axis=1)
        res = z - full @ c[k]
        mad = np.median(np.abs(res - np.median(res))) * 1.4826 + 0.05
        keep = np.abs(res) < 2.5 * mad
        if keep.sum() < 8: break
    return float(rms[k]), float(T[k]), float(Wd[k])


def candidates(tag):
    """(shape, across, flip) options to try for an OpenStreetMap roof:shape tag (or none)."""
    tag = (tag or "").strip().lower()
    if tag == "flat": return [("flat", False, False)]
    if tag in ("gabled", "saltbox", "gambrel", "round"): return [("gabled", False, False), ("gabled", True, False)]
    if tag == "skillion": return [("skillion", a, f) for a in (False, True) for f in (False, True)]
    if tag: return [("hipped", False, False)]                            # hipped, pyramidal, half-hipped, mansard ...
    return [("gabled", False, False), ("gabled", True, False), ("hipped", False, False)]


def fit(outer, pts, z, tag=None, min_gain=0.7):
    """Pick the roof that best explains the surface model inside a footprint.
    outer: CCW ring (e, n); pts: (n, 2) pixel centres inside it, away from the edge; z: surface minus the
    building's base there. Returns (eaves, Roof) or None when there are too few pixels; eaves is at the centre of
    the footprint's box. A pitched roof is kept only if it cuts the RMS misfit of a flat roof by `min_gain` or better
    and its eaves and rise are plausible. Buildings at least MIN_TILT_LENGTH long may also slope along their length
    (terraces on hills), never across it (a cross slope is the roof's own pitch)."""
    if len(z) < 8: return None
    box = oriented_box(outer)
    if not box: return None
    o, u = box["o"], box["u"]
    tl = (pts - np.array(o)) @ np.array(u)                           # distance along the building
    tilt = box["L"] >= MIN_TILT_LENGTH
    e0, _, s0 = _fit_cols(None, tl, z, tilt)
    rms0 = _robust_rms(z - e0 - s0 * tl)
    flat = flat_roof(outer); flat.set_tilt(s0 * u[0], s0 * u[1], o)
    best = (rms0, e0, flat)
    for shape, across, flip in candidates(tag):
        if shape == "flat": continue
        ridge = None
        if shape == "gabled":                                            # where along the box is the ridge?
            got = _ridge_search(outer, pts, z, across, tilt)
            if got is None: continue
            ridge = got[1:]
        unit = make_roof(outer, shape, 1.0, across=across, flip=flip, ridge=ridge)
        if unit.kind == "flat": continue
        g = unit.heights(pts) / max(unit.rise, 1e-9)
        band = g > 0 if ridge else np.ones(len(g), bool)                 # offshoots don't set the main eaves
        if band.sum() < 8: continue
        e, r, sl = _fit_cols(g[band], tl[band], z[band], tilt)
        if r < 1.0 or e < 2.0: continue
        rms = _robust_rms(z - e - r * g - sl * tl)
        roof = make_roof(outer, shape, r, across=across, flip=flip, ridge=ridge)
        if roof.kind == "flat": continue
        roof.set_tilt(sl * u[0], sl * u[1], o)
        if abs(roof.rise - r) > 0.05:                                    # rise capped: refit the eaves for that rise
            e = float(np.median(z - roof.heights(pts)))
        if rms < best[0]: best = (rms, e, roof)
    if best[2].kind != "flat" and (not tag or tag.lower() != best[2].kind) and best[0] > min_gain * rms0:
        best = (rms0, e0, flat)                                          # not clearly better than flat
    return best[1], best[2]


def tag_rise(tags, W):
    """Roof height from OpenStreetMap tags (roof:height, else roof:levels), else a plausible pitch."""
    try:
        return float(str(tags.get("roof:height", "")).replace("m", "").strip())
    except ValueError:
        pass
    try:
        return float(tags.get("roof:levels")) * 2.5
    except (TypeError, ValueError):
        return min(4.0, W * 0.35)


def to_scene(roof, outer, eaves, X0, Y1):
    """Scene payload for a pitched roof (outer in BNG metres relative to (X0, Y1)): roof faces 'rf' as
    [[x, z, dh]...] and the wall-top profile 'wt' round the footprint as [[x, z, dh]...], dh above the eaves."""
    sc = lambda p: [round(p[0], 2), round(-p[1], 2)]
    rf = [[sc(p) + [round(roof.height_at(p), 2)] for p in poly] for poly, _ in roof.faces]
    wt = []
    for i in range(len(outer)):
        p0, p1 = outer[i], outer[(i + 1) % len(outer)]
        for t, h in roof.wall_top(p0, p1)[:-1]:
            p = (p0[0] + t * (p1[0] - p0[0]), p0[1] + t * (p1[1] - p0[1]))
            wt.append(sc(p) + [round(h, 2)])
    return dict(rf=rf, wt=wt, rk=roof.kind, rr=round(roof.rise, 2))
