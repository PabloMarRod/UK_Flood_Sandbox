"""Open-edge outflow boundaries in drawn areas land on the outer side of each rim cell.

The engine numbers a triangle's edges by the vertex opposite them (edge 0 faces vertex 0, and so on), so a wrong
entry in build_mesh's side table puts a boundary on a cell's internal diagonal (no water leaves) or on an edge shared
with a neighbour (the 2D water balance breaks). The engine accepts both without a warning. The preset terrain is
replaced by a dome, so the ground falls away on all four sides and every side gets outflow edges."""
import copy, json, re, shutil
from pathlib import Path
import numpy as np
import pytest
import rasterio
import areas, core


@pytest.fixture(scope="module")
def dome(tmp_path_factory):
    base = areas.load("jesmond-vale"); d = tmp_path_factory.mktemp("dome") / "area"; shutil.copytree(base["dir"], d)
    A = copy.deepcopy(base); A["dir"] = str(d)
    A["features"] = dict(river_inflow=False, culvert=False, auto_outflow=True)
    x0, y0 = min(x for x, _ in A["poly_bng"]), min(y for _, y in A["poly_bng"])
    x1, y1 = max(x for x, _ in A["poly_bng"]), max(y for _, y in A["poly_bng"])
    m = 50                          # the preset terrain stops at its north edge: leave ground beyond every side
    A["poly_bng"] = [[x0 + m, y0 + m], [x1 - m, y0 + m], [x1 - m, y1 - m], [x0 + m, y1 - m], [x0 + m, y0 + m]]
    with rasterio.open(d / "data" / "dtm.tif") as ds:
        prof = ds.profile; T = ds.transform; h, w = ds.shape
    jj, ii = np.mgrid[0:h, 0:w]
    xs, ys = rasterio.transform.xy(T, jj.ravel(), ii.ravel())
    xs, ys = np.asarray(xs), np.asarray(ys)
    z = 60.0 - 0.02 * np.hypot(xs - xs.mean(), ys - ys.mean())            # 2 % fall in every direction
    prof.update(dtype="float32")
    with rasterio.open(d / "data" / "dtm.tif", "w", **prof) as o:
        o.write(z.reshape(h, w).astype("float32"), 1)
    for f in (d / "cache").glob("*"): f.unlink()
    meta = areas.build_mesh(A)
    return A, meta


def _mesh(A):
    lines = (Path(A["dir"]) / "cache" / "mesh_block.txt").read_text().split("\n")
    v0, t0 = lines.index("[2D_VERTICES]"), lines.index("[2D_TRIANGLES]")
    V = np.array([[float(x) for x in l.split()[:2]] for l in lines[v0 + 1:t0] if l.strip()])
    T = np.array([[int(x) for x in l.split()[:3]] for l in lines[t0 + 1:] if l.strip() and not l.startswith("[")])
    return V, T


def test_outflow_edges_face_out_of_the_area(dome):
    A, meta = dome
    out = meta["outflow"]
    assert out, "the dome should open outflow edges"
    V, T = _mesh(A)
    keep = np.load(Path(A["dir"]) / "cache" / "mesh.npz")["keep"]
    H, X0, Y1 = A["H"], A["X0"], A["Y1"]
    faces = set()
    for k, e, _ in out:
        p = V[T[k]]
        a, b = p[(e + 1) % 3], p[(e + 2) % 3]                             # the edge opposite vertex e
        d = b - a; n = np.array([d[1], -d[0]]) / np.hypot(*d)
        mid = (a + b) / 2
        if np.dot(mid - p.mean(axis=0), n) < 0: n = -n                    # point away from the triangle
        assert np.isclose(abs(n[0]) + abs(n[1]), 1.0), f"triangle {k} edge {e} is a diagonal"
        x, y = mid + n * H / 2                                            # centre of the cell beyond the edge
        j, i = int((Y1 - y) // H), int((x - X0) // H)
        inside = 0 <= j < keep.shape[0] and 0 <= i < keep.shape[1] and keep[j, i]
        assert not inside, f"triangle {k} edge {e} is shared with a model cell"
        faces.add((int(round(n[0])), int(round(n[1]))))
    assert faces == {(1, 0), (-1, 0), (0, 1), (0, -1)}                    # all four sides open on a dome


@pytest.mark.engine
def test_water_leaves_through_outflow_edges(dome, tmp_path, monkeypatch):
    A, _ = dome
    q, _ = core.validate(A, dict(depth=30, duration=30, profile="centre", sim=0.5, inflow="base", base_q=0))
    inp = tmp_path / "m.inp"; core.write_inp(A, q, inp, "m.h5")
    import openswmm.engine as eng
    monkeypatch.chdir(tmp_path)
    eng.run_with_callback(str(inp), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
    rpt = (tmp_path / "m.rpt").read_text()
    sec = rpt.split("2D Surface Routing Continuity")[1]
    val = lambda key: float(re.search(re.escape(key) + r"[ .]*\s+(-?[\d.]+)", sec).group(1))
    assert val("Boundary Outflow") > 0.05 * val("Rainfall Inflow")      # water runs off the dome's rim
    assert abs(val("Continuity Error (%)")) < 0.5
