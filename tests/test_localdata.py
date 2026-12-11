"""Local data: a user's GIS file of culverts and defences, checked, added and used when the model is built."""
import json, copy, shutil
from pathlib import Path
import areas, localdata, core
from shapely.geometry import Polygon


def _area(tmp_path):
    base = areas.load("jesmond-vale"); d = tmp_path / "a"; shutil.copytree(base["dir"], d)
    A = copy.deepcopy(base); A["dir"] = str(d); A["features"] = dict(A["features"], legacy_rivers=False); return A


def test_local_culverts_and_defences(tmp_path):
    A = _area(tmp_path); c = Polygon(A["poly_bng"]).centroid
    gj = lambda feats: dict(type="FeatureCollection", crs=dict(type="name", properties=dict(name="EPSG:27700")), features=feats)
    line = lambda pts, **p: dict(type="Feature", geometry=dict(type="LineString", coordinates=pts), properties=p)
    f = tmp_path / "council_culverts.geojson"
    f.write_text(json.dumps(gj([line([[c.x - 40, c.y], [c.x + 40, c.y]], NAME="Test burn culvert", DIAMETER=900),
                                line([[c.x - 40, c.y + 9e4], [c.x, c.y + 9e4]], NAME="Far away", DIAMETER=600)])))
    [L] = localdata.check(A, f, tmp_path / "w")
    assert L["kind"] == "culverts" and L["count"] == 2 and L["inside"] == 1
    added = localdata.save(A, f, tmp_path / "w", {L["name"]: "culverts"}, "council_culverts.geojson")
    assert added == {"culverts": 1}
    g = tmp_path / "flood_walls.geojson"
    g.write_text(json.dumps(gj([line([[c.x - 60, c.y + 30], [c.x + 60, c.y + 30]], crest_level=42.5)])))
    [D] = localdata.check(A, g, tmp_path / "w2")
    assert D["kind"] == "defences" and D["crest_field"] == "crest_level" and not D["issues"]
    localdata.save(A, g, tmp_path / "w2", {D["name"]: "defences"}, "flood_walls.geojson")
    meta = areas.build_mesh(A)
    [cv] = [x for x in meta["culvert_list"] if x["source"] == "your file council_culverts.geojson"]
    assert core.culvert_size(cv) == ("circular", 0.9, 0.9, "your file council_culverts.geojson")
    dl, avail = areas._defence_lines(A)
    assert avail and any(d["crest"] == 42.5 and d["kind"] == "From flood_walls.geojson" for d in dl)
    assert {x["file"] for x in localdata.listing(A)} == {"council_culverts.geojson", "flood_walls.geojson"}
    localdata.remove(A, "flood_walls.geojson")
    assert not any(d["kind"] == "From flood_walls.geojson" for d in areas._defence_lines(A)[0])


def test_a_mixed_layer_splits_by_crest_level(tmp_path):
    A = _area(tmp_path); c = Polygon(A["poly_bng"]).centroid
    f = tmp_path / "mixed.geojson"
    f.write_text(json.dumps(dict(type="FeatureCollection", features=[
        dict(type="Feature", geometry=dict(type="LineString", coordinates=[[c.x - 40, c.y], [c.x + 40, c.y]]), properties=dict(DIA=600)),
        dict(type="Feature", geometry=dict(type="LineString", coordinates=[[c.x - 60, c.y + 30], [c.x + 60, c.y + 30]]), properties=dict(crest_level=42.5))])))
    [L] = localdata.check(A, f, tmp_path / "w")
    assert L["kind"] == "both"
    assert localdata.save(A, f, tmp_path / "w", {L["name"]: "both"}, "mixed.geojson") == {"culverts": 1, "defences": 1}
