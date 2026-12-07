"""Roof geometry and fitting roofs to a surface model (roofs.py)."""
import math
import numpy as np
import pytest

import roofs


def rect(L, W, ang=0.0, cx=0.0, cy=0.0):
    c, s = math.cos(ang), math.sin(ang)
    pts = [(-L / 2, -W / 2), (L / 2, -W / 2), (L / 2, W / 2), (-L / 2, W / 2)]   # CCW
    return [(cx + x * c - y * s, cy + x * s + y * c) for x, y in pts]


def pixels(ring, inset=1.0):
    """Pixel centres (1 m) inside a ring, at least `inset` from its edge."""
    from shapely.geometry import Polygon, Point
    poly = Polygon(ring).buffer(-inset)
    x0, y0, x1, y1 = Polygon(ring).bounds
    pts = [(x + 0.5, y + 0.5) for x in range(math.floor(x0), math.ceil(x1)) for y in range(math.floor(y0), math.ceil(y1))
           if poly.contains(Point(x + 0.5, y + 0.5))]
    return np.array(pts)


def test_gabled_faces_cover_footprint_and_reach_rise():
    ring = rect(10, 6)
    r = roofs.make_roof(ring, "gabled", 3.0)
    assert r.kind == "gabled" and len(r.faces) == 2
    assert sum(abs(roofs.polygon_area(p)) for p, _ in r.faces) == pytest.approx(60, abs=1e-6)
    assert r.height_at((0, 0)) == pytest.approx(3.0)                  # ridge along the long axis
    assert r.height_at((0, -3)) == pytest.approx(0.0)                 # eaves
    top = r.wall_top((-5, -3), (-5, 3))                               # gable end: a triangle
    assert max(h for _, h in top) == pytest.approx(3.0)


def test_across_puts_the_ridge_on_the_short_axis():
    r = roofs.make_roof(rect(10, 6), "gabled", 3.0, across=True)
    assert r.height_at((0, 0)) == pytest.approx(3.0)
    assert r.height_at((-5, 0)) == pytest.approx(0.0, abs=1e-9)       # eaves now on the short sides
    assert r.height_at((0, -3)) == pytest.approx(3.0)


def test_hipped_highest_point_is_the_rise():
    r = roofs.make_roof(rect(12, 8), "hipped", 2.5)
    assert r.kind == "hipped"
    assert max(r.height_at(p) for poly, _ in r.faces for p in poly) == pytest.approx(2.5)


def test_flat_for_courtyards_narrow_and_irregular_footprints():
    assert roofs.make_roof(rect(10, 6), "gabled", 3.0, holes=[rect(2, 2)]).kind == "flat"
    assert roofs.make_roof(rect(10, 2), "gabled", 3.0).kind == "flat"
    u_shape = [(0, 0), (20, 0), (20, 20), (15, 20), (15, 5), (5, 5), (5, 20), (0, 20)]
    assert roofs.make_roof(u_shape, "gabled", 3.0).kind == "flat"


@pytest.mark.parametrize("across", [False, True])
def test_fit_recovers_a_gabled_roof_and_its_direction(across):
    ring = rect(14, 7, ang=0.4, cx=100, cy=50)
    truth = roofs.make_roof(ring, "gabled", 3.2, across=across)
    pts = pixels(ring)
    rng = np.random.default_rng(1)
    z = 5.5 + truth.heights(pts) + rng.normal(0, 0.1, len(pts))
    z[:3] += 2.0                                                       # a chimney
    eaves, roof = roofs.fit(ring, pts, z)
    assert roof.kind == "gabled"
    assert eaves == pytest.approx(5.5, abs=0.25) and roof.rise == pytest.approx(3.2, abs=0.25)
    assert roof.height_at(np.mean(ring, axis=0)) == pytest.approx(3.2, abs=0.3)          # ridge over the centre
    # the ridge direction: compare with the truth away from the centre
    p = (ring[0][0] * 0.25 + ring[2][0] * 0.75, ring[0][1] * 0.25 + ring[2][1] * 0.75)
    assert roof.height_at(p) == pytest.approx(truth.height_at(p), abs=0.3)


def test_fit_recovers_a_hipped_roof():
    ring = rect(11, 9, ang=-0.3)
    pts = pixels(ring)
    z = 4.8 + roofs.make_roof(ring, "hipped", 2.6).heights(pts) + np.random.default_rng(3).normal(0, 0.08, len(pts))
    eaves, roof = roofs.fit(ring, pts, z)
    assert roof.kind == "hipped" and roof.rise == pytest.approx(2.6, abs=0.3) and eaves == pytest.approx(4.8, abs=0.3)


def test_fit_keeps_flat_roofs_flat():
    ring = rect(30, 20)
    pts = pixels(ring)
    z = 9.0 + np.random.default_rng(2).normal(0, 0.15, len(pts))
    z[(pts[:, 0] > 5) & (pts[:, 0] < 9) & (pts[:, 1] > 2) & (pts[:, 1] < 6)] += 3.0   # plant room
    eaves, roof = roofs.fit(ring, pts, z)
    assert roof.kind == "flat" and eaves == pytest.approx(9.0, abs=0.2)


def test_fit_needs_enough_pixels():
    assert roofs.fit(rect(4, 3), np.zeros((3, 2)), np.ones(3) * 5) is None


def test_scene_payload_walls_and_faces():
    ring = rect(10, 6, cx=20, cy=-30)
    roof = roofs.make_roof(ring, "gabled", 3.0)
    out = roofs.to_scene(roof, ring, 6.0, 0, 0)
    assert out["rk"] == "gabled" and out["rr"] == 3.0
    assert len(out["wt"]) == 6                                         # 4 corners + 2 gable apexes
    assert max(h for _, _, h in out["wt"]) == pytest.approx(3.0)
    assert all(z == pytest.approx(-n, abs=0.01) for (x, z, _), (e, n) in zip(out["wt"][:1], ring[:1]))


def test_fit_terrace_with_rear_offshoots():
    """A terrace row (main block 40 x 8 m) with four rear offshoots: not box-like, so a centred roof would put the
    ridge over the yards. The fitted ridge sits over the main block, offshoots stay at eaves level."""
    ring = [(0, 0), (40, 0), (40, 8), (37, 8), (37, 14), (33, 14), (33, 8), (27, 8), (27, 14), (23, 14), (23, 8),
            (17, 8), (17, 14), (13, 14), (13, 8), (7, 8), (7, 14), (3, 14), (3, 8), (0, 8)]
    main = roofs.make_roof([(0, 0), (40, 0), (40, 8), (0, 8)], "gabled", 3.0)
    pts = pixels(ring)
    inmain = pts[:, 1] < 8
    z = np.where(inmain, 5.0 + main.heights(pts), 4.0) + np.random.default_rng(4).normal(0, 0.1, len(pts))
    eaves, roof = roofs.fit(ring, pts, z)
    assert roof.kind == "gabled"
    assert roof.height_at((20, 4)) == pytest.approx(3.0, abs=0.4)    # ridge along the middle of the main block
    assert roof.height_at((20, 0.2)) < 0.5 and roof.height_at((5, 12)) == 0.0
    assert any(fn is None for _, fn in roof.faces)                     # the offshoots' flat tops


def test_fit_terrace_on_a_hill_slopes_with_the_street():
    """A 60 m terrace whose roof line climbs 6 m along the street: the ridge and eaves follow the slope."""
    ring = rect(60, 9)
    pts = pixels(ring)
    truth = roofs.make_roof(ring, "gabled", 3.0); truth.set_tilt(0.1, 0.0, (0, 0))
    z = 6.0 + truth.heights(pts) + np.random.default_rng(5).normal(0, 0.1, len(pts))
    eaves, roof = roofs.fit(ring, pts, z)
    assert roof.kind == "gabled" and roof.tilt is not None
    assert roof.tilt[0] == pytest.approx(0.1, abs=0.01) and eaves == pytest.approx(6.0, abs=0.3)
    assert roof.height_at((25, 0)) == pytest.approx(5.5, abs=0.4)     # 2.5 m up the hill + 3 m ridge
    wt = roofs.to_scene(roof, ring, eaves, 0, 0)["wt"]
    assert min(h for *_, h in wt) == pytest.approx(-3.0, abs=0.4)     # eaves at the downhill end


def test_level_houses_get_no_slope():
    ring = rect(9, 7)                                                  # shorter than MIN_TILT_LENGTH
    pts = pixels(ring)
    z = 5.0 + roofs.make_roof(ring, "hipped", 2.5).heights(pts) + 0.3 * pts[:, 0] / 9
    _, roof = roofs.fit(ring, pts, z)
    assert roof.tilt is None


def test_sloping_flat_roof():
    ring = rect(40, 12)
    pts = pixels(ring)
    z = 8.0 + 0.08 * pts[:, 0] + np.random.default_rng(6).normal(0, 0.1, len(pts))
    eaves, roof = roofs.fit(ring, pts, z)
    assert roof.kind == "flat" and roof.tilt and roof.tilt[0] == pytest.approx(0.08, abs=0.01)
    out = roofs.to_scene(roof, ring, eaves, 0, 0)
    assert out["rk"] == "flat" and len(out["rf"]) == 1
