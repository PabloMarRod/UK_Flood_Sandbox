"""3D export (export3d.py): meshes, GLB tweaks and placing the model on the globe."""
import base64, json, struct
import numpy as np
import pytest

import export3d, roofs


def _scene():
    """A 30 x 20 m model on a 2 m grid, one flat and one gabled building, one defence."""
    NX, NY, H = 15, 10, 2.0
    hts = np.fromfunction(lambda j, i: 10 + 0.1 * i, (NY + 1, NX + 1)).astype(np.float32)
    ring = [(4, -4), (14, -4), (14, -10), (4, -10)]                       # (e, n) relative to X0, Y1, CCW
    roof = roofs.make_roof(ring, "gabled", 3.0)
    b2 = dict(p=[[e, -n] for e, n in ring], b=10.4, h=5.0, **roofs.to_scene(roof, ring, 5.0, 0, 0))
    b64 = lambda a: base64.b64encode(np.ascontiguousarray(a).tobytes()).decode()
    return dict(NX=NX, NY=NY, H=H, X0=426000.0, Y1=565300.0, heights=b64(hts), inside=b64(np.ones((NY, NX), np.uint8)),
                keep=b64(np.ones((NY, NX), np.uint8)), buildings=[dict(p=[[18, 12], [24, 12], [24, 16], [18, 16]], b=11.0, h=6.0), b2],
                defences=[dict(l=[[2, 18], [28, 18]], z=12.0, k="wall")], ground_size=[30, 20], ground_res=1), hts


def test_buildings_mesh_reaches_ridge_and_has_gable_walls():
    sc, _ = _scene()
    m = export3d._buildings(sc, (0.0, 0.0, 0.0))
    assert m is not None and len(m.faces) > 10
    assert m.vertices[:, 1].max() == pytest.approx(10.4 + 5.0 + 3.0, abs=1e-6)   # ridge of the gabled house
    assert m.vertices[:, 1].min() == pytest.approx(10.4)


def test_water_surface_only_where_wet_and_above_ground():
    sc, hts = _scene()
    md = np.zeros((sc["NY"], sc["NX"])); md[2:5, 3:6] = 0.5
    w = export3d._water(sc, (0.0, 0.0, 0.0), hts.astype(float), md)
    assert len(w.faces) == 2 * 9
    assert export3d._water(sc, (0.0, 0.0, 0.0), hts.astype(float), np.zeros_like(md)) is None


def test_glb_materials_double_sided_and_water_transparent():
    import trimesh
    s = trimesh.Scene()
    s.add_geometry(trimesh.creation.box(), geom_name="water", node_name="water")
    s.add_geometry(trimesh.creation.box(), geom_name="buildings", node_name="buildings")
    glb = export3d._finish_glb(s.export(file_type="glb"), {"area": "test"})
    n = struct.unpack_from("<I", glb, 12)[0]
    js = json.loads(glb[20:20 + n])
    assert struct.unpack_from("<I", glb, 8)[0] == len(glb)
    assert all(m["doubleSided"] for m in js["materials"]) and js["asset"]["extras"]["area"] == "test"
    water = next(m for m in js["meshes"] if m["name"].startswith("water"))
    assert js["materials"][water["primitives"][0]["material"]]["alphaMode"] == "BLEND"


def test_tileset_box_follows_model_bounds():
    ts = export3d.tileset("scene.glb", [[-100, -5, -80], [120, 25, 60]], dict(transform=list(np.eye(4).ravel())), {})
    box = ts["root"]["boundingVolume"]["box"]
    assert box[2] == 10 and box[3] == 120 and box[7] == 80 and box[11] == 15


def test_placement_puts_grid_points_where_pyproj_does():
    from pyproj import Transformer
    E0, N0, h = 426350.0, 565805.0, 38.0
    pl = export3d.placement(E0, N0, h, "odn")
    if pl is None: pytest.skip("OSGM15 geoid grid not available (offline)")
    assert 45 < pl["geoid_separation"] < 55                            # ellipsoid ~49 m above ODN in Newcastle
    M = np.array(pl["transform"]).reshape(4, 4).T                      # column-major
    to_ll, to_xyz = Transformer.from_crs(27700, 4326, always_xy=True), Transformer.from_crs(4979, 4978, always_xy=True)
    for dE, dN in ((500, 0), (0, 500), (-300, 400)):
        got = M @ np.array([dE, dN, 0.0, 1.0])
        want = np.array(to_xyz.transform(*to_ll.transform(E0 + dE, N0 + dN), pl["h_ellipsoid"]))
        up = M[:3, 2]
        horiz = (got[:3] - want) - np.dot(got[:3] - want, up) * up      # curvature shows up as height only
        assert np.linalg.norm(horiz) < 0.05


def test_shallow_water_is_bluer_and_fades():
    sc, hts = _scene()
    md = np.zeros((sc["NY"], sc["NX"])); md[2:4, 2:4] = 0.02; md[6:9, 8:11] = 0.6
    w = export3d._water(sc, (0.0, 0.0, 0.0), hts.astype(float), md)
    c = np.asarray(w.visual.vertex_colors)
    shallow, deep = c[c[:, 3].argmin()], c[c[:, 3].argmax()]
    assert shallow[3] < 100 and deep[3] >= 225                         # 0.25 vs 0.9 opacity
    assert shallow[2] - shallow[0] > 80                                # blue, not near-white
