"""A synthetic free-flowing valley: the preset area with its terrain replaced by a straight-graded river channel
(6 m wide, 1 m banks unless set) on a gently sloping floodplain along the OpenStreetMap river line."""
import json, shutil, copy, numpy as np, rasterio, shapely, areas
from pathlib import Path
from shapely.geometry import LineString
from shapely.ops import linemerge, unary_union
from pyproj import Transformer
def make(dst, bank=1.0, width=6.0):
    base = areas.load("jesmond-vale"); d = Path(dst); shutil.copytree(base["dir"], d)
    A = copy.deepcopy(base); A["dir"] = str(d)
    tf = Transformer.from_crs(4326, 27700, always_xy=True).transform
    lines = []
    for e in json.loads((d / "data" / "osm.json").read_text())["elements"]:
        tg = e.get("tags", {})
        if e["type"] == "way" and e.get("geometry") and tg.get("waterway") in ("river", "stream") and tg.get("tunnel") is None:
            xs, ys = tf([p["lon"] for p in e["geometry"]], [p["lat"] for p in e["geometry"]]); lines.append(LineString(list(zip(xs, ys))))
    ml = linemerge(unary_union(lines)); river = max(getattr(ml, "geoms", [ml]), key=lambda g: g.length)
    with rasterio.open(d / "data" / "dtm.tif") as ds:
        prof = ds.profile; T = ds.transform; h, w = ds.shape
    jj, ii = np.mgrid[0:h, 0:w]; xs, ys = rasterio.transform.xy(T, jj.ravel(), ii.ravel()); pts = shapely.points(np.array(xs), np.array(ys))
    s = shapely.line_locate_point(river, pts); dist = shapely.distance(river, pts)
    if river.coords[0][1] < river.coords[-1][1]: s = river.length - s          # bed falls the way the river flows (south)
    bed = 30.0 - 0.004 * s                                                     # 0.4 % gradient
    hw = width / 2                                                               # channel half-width (m)
    z = bed + np.clip(dist / hw, 0, 1) * bank + np.maximum(dist - hw, 0) * 0.03     # channel, banks, 3 % valley sides
    prof.update(dtype="float32")
    with rasterio.open(d / "data" / "dtm.tif", "w", **prof) as o: o.write(z.reshape(h, w).astype("float32"), 1)
    for f in (d / "cache").glob("*"): f.unlink()
    areas.build_mesh(A)
    return A, river
if __name__ == "__main__":  # pragma: no cover
    import sys, time; t = time.time(); A, r = make(sys.argv[1]); print("built", round(time.time() - t), "s, river", round(r.length), "m")
