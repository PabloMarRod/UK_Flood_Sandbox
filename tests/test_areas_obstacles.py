"""River Obstacles culverts: routed along the watercourse they sit on, and no longer cut as open channel."""
import json, copy, shutil
from pathlib import Path
import numpy as np
import areas
from pyproj import Transformer
from shapely.geometry import LineString


def test_river_obstacles_culvert_is_routed_along_its_watercourse(tmp_path):
    base = areas.load("jesmond-vale"); d = tmp_path / "a"; shutil.copytree(base["dir"], d)
    A = copy.deepcopy(base); A["dir"] = str(d); A["features"] = dict(A["features"], legacy_rivers=False)
    tf = Transformer.from_crs(4326, 27700, always_xy=True).transform
    ways = [e for e in json.loads((d / "data" / "osm.json").read_text())["elements"] if e["type"] == "way" and e.get("geometry")
            and e.get("tags", {}).get("waterway") in ("river", "stream") and not e["tags"].get("tunnel")]
    ln = max((LineString(list(zip(*tf([p["lon"] for p in w["geometry"]], [p["lat"] for p in w["geometry"]])))) for w in ways),
             key=lambda g: g.length)
    from shapely.geometry import Polygon
    inside = ln.intersection(Polygon(A["poly_bng"]).buffer(-30))
    ln = max(getattr(inside, "geoms", [inside]), key=lambda g: g.length)          # the part well inside the area
    p = ln.interpolate(0.5, normalized=True)
    (d / "data" / "obstacles.json").write_text(json.dumps([dict(id=1, x=p.x + 3, y=p.y, name="Test culvert", length=30)]))
    meta = areas.build_mesh(A)
    [c] = [c for c in meta["culvert_list"] if c["id"] == "ro1"]
    assert c["source"] == "EA River Obstacles" and abs(LineString(c["pts"]).length - 30) < 1
    m = np.load(d / "cache" / "mesh.npz"); H = A["H"]
    j, i = int((A["Y1"] - p.y) // H), int((p.x - A["X0"]) // H)
    assert not m["is_chan"][j, i]                                            # the culverted reach is not cut as channel
    (d / "data" / "obstacles.json").write_text(json.dumps([dict(id=2, x=p.x + 3, y=p.y, name="Short", length=None)]))
    meta = areas.build_mesh(A)
    [c] = [c for c in meta["culvert_list"] if c["id"] == "ro2"]
    assert abs(LineString(c["pts"]).length - areas.OBSTACLE_CULVERT_LEN) < 1   # no recorded length: the assumed one
