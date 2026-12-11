"""Local data for an area: GIS files a user holds (a council's culvert records, a local defence survey) added to the
model. A GeoJSON, GeoPackage or zipped shapefile is read layer by layer; each layer is recognised as culverts (lines
along watercourses, with sizes where its fields give them) or defences (lines with a crest level), checked
(coordinates, whether it lies in the area, missing values) and, once the user confirms, saved under the area's
local/ folder. build_mesh then uses them: local culverts replace OpenStreetMap ones they overlap, and local
defences join the national ones. Everything added keeps the name of the file it came from.
"""
import json, shutil
from pathlib import Path

MAX_UPLOAD = 200_000_000
KINDS = ("culverts", "defences", "both", "ignore")   # both: features with a crest level are defences, the rest culverts
CREST_FIELDS = ("crest", "crest_level", "crestlevel", "crest_lvl", "cl", "effective_cl", "level", "top_level", "height_aod")
SIZE_FIELDS = {"diameter": ("diameter", "dia", "diam", "size"), "width": ("width", "w"), "height": ("height", "h")}


def _field(fields, names):
    low = {f.lower(): f for f in fields}
    return next((low[n] for n in names if n in low), None)


def _metres(v):
    """A size in metres: values over 20 are taken to be millimetres."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if v <= 0: return None
    return v / 1000 if v > 20 else v


def _epsg(L):
    """The layer's EPSG code, taking British National Grid where a GeoJSON without a CRS (read as WGS84) plainly
    holds grid coordinates."""
    if L["epsg"] == 4326 and any(r["geom"] is not None and abs(r["geom"].bounds[0]) > 180 for r in L["rows"][:20]):
        return 27700, "No coordinate system given and the coordinates are British National Grid: taken as such."
    if L["epsg"] is None: return 27700, "No coordinate system given: taken as British National Grid."
    return L["epsg"], None


def guess(layer):
    """culverts, defences or ignore, from the layer's geometry, name and fields."""
    if layer["kind"] != "line": return "ignore"
    n = layer["name"].lower()
    if any(w in n for w in ("defen", "wall", "embank", "levee", "bund")): return "defences"
    if _field(layer["fields"], CREST_FIELDS): return "both"            # crest levels on some features: those are defences
    return "culverts"


def check(A, src, work):
    """Read the file and report each layer: what it looks like, how many features fall in the area, and problems."""
    import sewer
    from shapely.geometry import Polygon
    from shapely.ops import transform as sh_tf
    from pyproj import Transformer
    path = sewer.unpack(src, work) if Path(src).suffix.lower() == ".zip" else Path(src)
    poly = Polygon(A["poly_bng"]); out = []
    for L in sewer.read_layers(path):
        issues = []
        if L["epsg"] == -1:
            out.append(dict(name=L["name"], geometry=L["kind"], kind="ignore", count=len(L["rows"]), inside=0, fields=L["fields"],
                            issues=["Its coordinate system can't be identified, so it can't be placed."])); continue
        epsg, note = _epsg(L)
        if note: issues.append(note)
        tf = (lambda g: g) if epsg == 27700 else (lambda g, t=Transformer.from_crs(epsg, 27700, always_xy=True).transform: sh_tf(t, g))
        geoms = [tf(r["geom"]) for r in L["rows"] if r["geom"] is not None]
        inside = sum(1 for g in geoms if g.intersects(poly))
        kind = guess(L); crest = _field(L["fields"], CREST_FIELDS)
        if kind == "defences" and not crest: issues.append("No crest level field found: defences need one (in m AOD).")
        if kind == "both": issues.append(f"Features with a {crest} value are taken as defences, the rest as culverts.")
        if kind == "culverts" and not any(_field(L["fields"], v) for v in SIZE_FIELDS.values()):
            issues.append("No size fields found: sizes will be estimated, as for other culverts, until you enter them.")
        if geoms and not inside: issues.append("None of its features fall inside the area.")
        out.append(dict(name=L["name"], geometry=L["kind"], kind=kind, count=len(L["rows"]), inside=inside, fields=L["fields"],
                        crest_field=crest, issues=issues))
    return out


def save(A, src, work, choices, file_name):
    """Add the chosen layers (name -> culverts | defences | ignore) to the area's local data."""
    import sewer
    from shapely.geometry import Polygon, mapping
    from shapely.ops import transform as sh_tf
    from pyproj import Transformer
    path = sewer.unpack(src, work) if Path(src).suffix.lower() == ".zip" else Path(src)
    poly = Polygon(A["poly_bng"]); d = Path(A["dir"]) / "local"; d.mkdir(exist_ok=True)
    added = {}
    for L in sewer.read_layers(path):
        choice = choices.get(L["name"], "ignore")
        if choice not in ("culverts", "defences", "both") or L["epsg"] == -1: continue
        epsg, _ = _epsg(L)
        tf = (lambda g: g) if epsg == 27700 else (lambda g, t=Transformer.from_crs(epsg, 27700, always_xy=True).transform: sh_tf(t, g))
        crest = _field(L["fields"], CREST_FIELDS); size = {k: _field(L["fields"], v) for k, v in SIZE_FIELDS.items()}
        name_f = _field(L["fields"], ("name", "watercourse", "site_name", "asset_name", "id"))
        store = {k: json.loads((d / f"{k}.json").read_text()) if (d / f"{k}.json").exists() else [] for k in ("culverts", "defences")}
        for k, r in enumerate(L["rows"]):
            if r["geom"] is None: continue
            try: cl = float(r.get(crest)) if crest else None
            except (TypeError, ValueError): cl = None
            kind = choice if choice != "both" else ("defences" if cl is not None else "culverts")
            if kind == "defences" and cl is None: continue                           # a defence without a crest is left out
            g = tf(r["geom"])
            for part in getattr(g, "geoms", [g]):
                if part.geom_type != "LineString" or not part.intersects(poly): continue
                have = store[kind]
                item = dict(id=f"l{len(have)}", file=file_name, layer=L["name"], pts=[[round(x, 2), round(y, 2)] for x, y in part.coords],
                            name=str(r.get(name_f) or f"{L['name']} {k + 1}") if name_f else f"{L['name']} {k + 1}")
                if kind == "defences": item["crest"] = cl
                else: item["size"] = {s: _metres(r.get(f_)) for s, f_ in size.items() if f_ and _metres(r.get(f_))}
                have.append(item); added[kind] = added.get(kind, 0) + 1
        for k_, v in store.items(): (d / f"{k_}.json").write_text(json.dumps(v))
    return added


def listing(A):
    """What local data the area holds, by file."""
    d = Path(A["dir"]) / "local"; out = {}
    for kind in ("culverts", "defences"):
        f = d / f"{kind}.json"
        for it in (json.loads(f.read_text()) if f.exists() else []):
            out.setdefault(it["file"], {}).setdefault(kind, 0); out[it["file"]][kind] += 1
    return [dict(file=k, **v) for k, v in out.items()]


def remove(A, file_name):
    d = Path(A["dir"]) / "local"
    for kind in ("culverts", "defences"):
        f = d / f"{kind}.json"
        if f.exists(): f.write_text(json.dumps([it for it in json.loads(f.read_text()) if it["file"] != file_name]))


def load(A, kind):
    f = Path(A["dir"]) / "local" / f"{kind}.json"
    return json.loads(f.read_text()) if f.exists() else []
