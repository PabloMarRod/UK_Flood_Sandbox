"""3D export of a run: the scene as glTF (GLB) plus a 3D Tiles 1.1 tileset that places it on the globe.

Contents (true scale, no exaggeration): terrain on the model grid with the land-cover texture, buildings with their
roofs (roofs.py), defences up to their crest, and the water surface at the deepest point of the run coloured by
depth. Trees and imported IFC models are not included.

Coordinates. The GLB is local: x east and z south along British National Grid axes, y up, in metres from an origin
at the area's centre, heights relative to a reference level in m AOD (all recorded in the README and in the GLB's
asset extras). tileset.json places that frame on the WGS84 globe: the origin is converted with the same pyproj
transformation the app uses for its maps, its height from m AOD to the ellipsoid with the Ordnance Survey's OSGM15
geoid (ODN in Great Britain, Belfast datum in Northern Ireland), and the grid axes are rotated and scaled by the
grid convergence and scale factor at the origin. Earth curvature is not applied inside the model: about 8 cm at
1 km from the origin. Idea and tileset layout after OpenGeoWorld's export.js (Joan Perez, MIT licence), which uses
the coarser EGM96 geoid.
"""
import base64, io, json, math, shutil, struct, time, zipfile
from pathlib import Path
import numpy as np

GRIDS = {"odn": "uk_os_OSGM15_GB.tif", "belfast": "uk_os_OSGM15_Belfast.tif"}
DEPTH = [(0.02, (120, 185, 228)), (0.1, (96, 172, 222)), (0.3, (66, 160, 206)), (0.6, (24, 108, 170)),
         (1.0, (12, 68, 128)), (1.8, (8, 36, 78))]                 # as the 3D view (bluer than the map when lit)


def _alpha(d):
    """Shallow water fades out, as in the 3D view: 0.25 at 2 cm, 0.9 from 10 cm."""
    return 0.25 + 0.65 * np.clip((d - 0.02) / 0.08, 0, 1)


def _ramp(v):
    xs = [s for s, _ in DEPTH]; cs = np.array([c for _, c in DEPTH], float)
    return np.stack([np.interp(v, xs, cs[:, k]) for k in range(3)], -1)


def _b64(s, T):
    return np.frombuffer(base64.b64decode(s), T)


# ---------------------------------------------------------------- geometry
def _terrain(sc, off):
    import trimesh
    from PIL import Image
    NX, NY, H = sc["NX"], sc["NY"], sc["H"]
    hts = _b64(sc["heights"], np.float32).reshape(NY + 1, NX + 1).astype(float)
    inside = _b64(sc["inside"], np.uint8).reshape(NY, NX).astype(bool)
    jj, ii = np.mgrid[0:NY + 1, 0:NX + 1]
    v = np.c_[(ii * H).ravel() - off[0], np.nan_to_num(hts, nan=np.nanmedian(hts)).ravel() - off[2], (jj * H).ravel() - off[1]]
    gw, gh = sc["ground_size"][0] * sc["ground_res"], sc["ground_size"][1] * sc["ground_res"]
    uv = np.c_[(ii * H).ravel() / gw, 1 - (jj * H).ravel() / gh]
    j, i = np.nonzero(inside); a = j * (NX + 1) + i; b, c = a + 1, a + NX + 1
    f = np.r_[np.c_[a, c, b], np.c_[b, c, c + 1]]
    img = Image.open(io.BytesIO(base64.b64decode(sc["ground"].split(",", 1)[1]))).convert("RGB")
    mat = trimesh.visual.material.PBRMaterial(name="ground", baseColorTexture=img, metallicFactor=0.0, roughnessFactor=1.0)
    m = trimesh.Trimesh(v, f, process=False, visual=trimesh.visual.TextureVisuals(uv=uv, material=mat))
    m.remove_unreferenced_vertices()
    return m, hts


def _tris(ring2d):
    """Triangles of a simple polygon in plan, as index triples into ring2d."""
    import shapely
    from shapely.geometry import Polygon
    poly = Polygon(ring2d)
    if not poly.is_valid or poly.area < 1e-6: return []
    idx = {(round(x, 6), round(y, 6)): k for k, (x, y) in enumerate(ring2d)}
    out = []
    for t in shapely.constrained_delaunay_triangles(poly).geoms:
        ks = [idx.get((round(x, 6), round(y, 6))) for x, y in t.exterior.coords[:3]]
        if None not in ks: out.append(ks)
    return out


def _buildings(sc, off):
    import trimesh
    V, F, C = [], [], []
    wall_c, roof_c = (205, 190, 172, 255), (128, 112, 104, 255)

    def add(pts, faces, col):
        n = sum(len(v) for v in V); V.append(np.asarray(pts, float)); F.append(np.asarray(faces, int) + n)
        C.append(np.tile(col, (len(pts), 1)))

    def walls(profile, base, top):                                  # profile: [(x, z, dh)] closed
        pts, fs = [], []
        for k in range(len(profile)):
            (x1, z1, h1), (x2, z2, h2) = profile[k], profile[(k + 1) % len(profile)]
            n = len(pts); pts += [(x1, base, z1), (x2, base, z2), (x2, top + h2, z2), (x1, top + h1, z1)]
            fs += [(n, n + 1, n + 2), (n, n + 2, n + 3)]
        add(pts, fs, wall_c)

    def cap(face, top):                                             # face: [(x, z, dh)]
        t = _tris([(x, z) for x, z, _ in face])
        if t: add([(x, top + h, z) for x, z, h in face], t, roof_c)

    for b in sc["buildings"]:
        base, top = b["b"], b["b"] + b["h"]
        if b.get("rf"):
            walls(b["wt"], base, top)
            for face in b["rf"]: cap(face, top)
        else:
            ring = [(x, z, 0.0) for x, z in b["p"]]
            walls(ring, base, top); cap(ring, top)
    if not V: return None
    v = np.concatenate(V); v[:, 0] -= off[0]; v[:, 1] -= off[2]; v[:, 2] -= off[1]
    return trimesh.Trimesh(v, np.concatenate(F), vertex_colors=np.concatenate(C), process=False)


def _defences(sc, off, hts):
    import trimesh
    H, NX, NY = sc["H"], sc["NX"], sc["NY"]
    g = lambda x, z: float(hts[min(max(int(round(z / H)), 0), NY), min(max(int(round(x / H)), 0), NX)])
    pts, fs = [], []
    for d in sc["defences"]:
        for k in range(len(d["l"]) - 1):
            (x1, z1), (x2, z2) = d["l"][k], d["l"][k + 1]
            g1, g2 = g(x1, z1), g(x2, z2); c1, c2 = max(d["z"], g1 + 0.3), max(d["z"], g2 + 0.3)
            n = len(pts); pts += [(x1, g1, z1), (x2, g2, z2), (x2, c2, z2), (x1, c1, z1)]
            fs += [(n, n + 1, n + 2), (n, n + 2, n + 3)]
    if not pts: return None
    v = np.array(pts, float); v[:, 0] -= off[0]; v[:, 1] -= off[2]; v[:, 2] -= off[1]
    return trimesh.Trimesh(v, fs, vertex_colors=np.tile((107, 63, 160, 255), (len(v), 1)), process=False)


def _water(sc, off, hts, md):
    """Water surface at the deepest point of the run (as the 3D view draws a frame), coloured by depth."""
    import trimesh
    NX, NY, H = sc["NX"], sc["NY"], sc["H"]
    bed = (hts[:-1, :-1] + hts[:-1, 1:] + hts[1:, :-1] + hts[1:, 1:]) / 4
    wet = md >= 0.02
    if not wet.any(): return None
    s = np.where(wet, bed + md, 0.0)
    ssum, dsum, cnt = np.zeros_like(hts), np.zeros_like(hts), np.zeros_like(hts)
    for dj, di in ((0, 0), (0, 1), (1, 0), (1, 1)):
        ssum[dj:dj + NY, di:di + NX] += s; dsum[dj:dj + NY, di:di + NX] += np.where(wet, md, 0); cnt[dj:dj + NY, di:di + NX] += wet
    n = np.maximum(cnt, 1)
    lvl = np.where(cnt > 0, np.maximum(ssum / n, hts + 0.05), hts - 1)
    jj, ii = np.mgrid[0:NY + 1, 0:NX + 1]
    v = np.c_[(ii * H).ravel() - off[0], lvl.ravel() - off[2], (jj * H).ravel() - off[1]]
    j, i = np.nonzero(wet); a = j * (NX + 1) + i; b, c = a + 1, a + NX + 1
    dv = (dsum / n).ravel()
    col = np.c_[_ramp(dv), 255 * _alpha(dv)].round().astype(np.uint8)
    m = trimesh.Trimesh(v, np.r_[np.c_[a, c, b], np.c_[b, c, c + 1]], vertex_colors=col, process=False)
    m.remove_unreferenced_vertices()
    return m


def _finish_glb(data, extras, water_mesh_name="water"):
    """Every material double-sided (footprint rings come in either winding); water blended (alpha by depth); extras."""
    magic, ver, _ = struct.unpack_from("<III", data, 0)
    jlen, jtype = struct.unpack_from("<II", data, 12)
    js = json.loads(data[20:20 + jlen]); rest = data[20 + jlen:]
    mats = js.setdefault("materials", [])
    for mesh in js.get("meshes", []):                               # vertex-coloured meshes come without one
        for p in mesh["primitives"]:
            if "material" not in p:
                mats.append({"name": mesh.get("name", "mesh"), "pbrMetallicRoughness": {"metallicFactor": 0.0, "roughnessFactor": 1.0}})
                p["material"] = len(mats) - 1
    for m in mats: m["doubleSided"] = True
    for mesh in js.get("meshes", []):
        if mesh.get("name", "").startswith(water_mesh_name):
            for p in mesh["primitives"]:
                if "material" in p:
                    mat = js["materials"][p["material"]]; mat["alphaMode"] = "BLEND"
                    pbr = mat.setdefault("pbrMetallicRoughness", {}); pbr["baseColorFactor"] = [1, 1, 1, 1]   # alpha comes from the vertex colours
    js.setdefault("asset", {})["extras"] = extras
    jb = json.dumps(js, separators=(",", ":")).encode(); jb += b" " * (-len(jb) % 4)
    total = 12 + 8 + len(jb) + len(rest)
    return struct.pack("<III", magic, ver, total) + struct.pack("<II", len(jb), jtype) + jb + rest


# ---------------------------------------------------------------- placing it on the globe
def geoid_separation(lon, lat, datum="odn"):
    """Height of the ellipsoid above ODN (or the Belfast datum) at a point, metres, from OSGM15; None if the grid
    can't be had. The grid (1.5 MB) is downloaded once into PROJ's user data folder."""
    import pyproj, requests
    from pyproj import Transformer
    name = GRIDS[datum]
    d = Path(pyproj.datadir.get_user_data_dir(True)); f = d / name
    if not f.exists():
        try:
            import net  # noqa: F401  (user agent and system certificates)
        except Exception:
            pass
        try:
            r = requests.get(f"https://cdn.proj.org/{name}", timeout=120)
            if not (r.ok and r.content[:2] in (b"II", b"MM")): return None
            f.write_bytes(r.content)
        except Exception:
            return None
    t = Transformer.from_crs(f"EPSG:4258+{5701 if datum == 'odn' else 5732}", "EPSG:4937", always_xy=True)
    h = t.transform(lon, lat, 0.0)[2]
    return float(h) if math.isfinite(h) else None


def placement(E0, N0, h_aod, datum="odn"):
    """The tileset root transform (column-major 4x4) for a local frame at BNG (E0, N0), height h_aod: grid east,
    grid north, up. None if the geoid grid isn't available."""
    from pyproj import Transformer
    to_ll = Transformer.from_crs(27700, 4326, always_xy=True)
    to_xyz = Transformer.from_crs(4979, 4978, always_xy=True)
    lon, lat = to_ll.transform(E0, N0)
    sep = geoid_separation(lon, lat, datum)
    if sep is None: return None
    h = h_aod + sep
    O = np.array(to_xyz.transform(lon, lat, h))
    lo, la = math.radians(lon), math.radians(lat)
    east = np.array([-math.sin(lo), math.cos(lo), 0.0])
    north = np.array([-math.sin(la) * math.cos(lo), -math.sin(la) * math.sin(lo), math.cos(la)])
    up = np.array([math.cos(la) * math.cos(lo), math.cos(la) * math.sin(lo), math.sin(la)])

    def axis(dE, dN):                                               # one grid metre, as a horizontal ECEF vector
        P = np.array(to_xyz.transform(*to_ll.transform(E0 + dE, N0 + dN), h)) - O
        return (np.dot(P, east) * east + np.dot(P, north) * north) / 100.0

    ge, gn = axis(100, 0), axis(0, 100)
    M = [*ge, 0, *gn, 0, *up, 0, *O, 1]
    conv = math.degrees(math.atan2(np.dot(gn, east), np.dot(gn, north)))
    return dict(transform=[round(x, 9) if abs(x) < 10 else round(x, 4) for x in M], lon=lon, lat=lat, h_ellipsoid=h,
                geoid_separation=sep, grid_convergence_deg=conv, scale=1 / float(np.linalg.norm(ge)))


def tileset(glb_name, bounds, place, extras):
    """bounds: the GLB's [[xmin, ymin, zmin], [xmax, ymax, zmax]] (y up); the box is in the tileset's z-up frame."""
    (x0, y0, z0), (x1, y1, z1) = bounds
    hx, hy = max(abs(x0), abs(x1)), max(abs(z0), abs(z1))
    zc, hz = (y0 + y1) / 2, max((y1 - y0) / 2, 0.5)
    return dict(asset=dict(version="1.1", generator="UK Flood Sandbox"), geometricError=round(2 * max(hx, hy), 1),
                root=dict(transform=place["transform"], refine="REPLACE", geometricError=0,
                          boundingVolume=dict(box=[0, 0, round(zc, 2), round(hx, 2), 0, 0, 0, round(hy, 2), 0, 0, 0, round(hz, 2)]),
                          content=dict(uri=glb_name)),
                extras=extras)


# ---------------------------------------------------------------- the export
def model(run):
    import trimesh
    import export, scene as scene_mod
    res, q, A = export._load(run)
    f = Path(A["dir"]) / "cache" / "scene.json"
    sc = json.loads(f.read_text()) if f.exists() else None
    if not sc or sc.get("version", 0) < 4: sc = scene_mod.build_scene(A)
    c = res["cells"]
    if (c["NX"], c["NY"]) != (sc["NX"], sc["NY"]): raise ValueError("this run was made on an older model grid: rerun it")
    md = _b64(c["maxd_u8"], np.uint8).reshape(sc["NY"], sc["NX"]).astype(float) * 0.02
    keep = _b64(sc["keep"], np.uint8).reshape(sc["NY"], sc["NX"]).astype(bool); md[~keep] = 0
    Ec, Nc = export._centre(A)
    hts = _b64(sc["heights"], np.float32)
    h0 = round(float(np.nanmedian(hts)), 1)
    off = (Ec - sc["X0"], sc["Y1"] - Nc, h0)                        # scene (x, z, height) of the origin
    terr, hgrid = _terrain(sc, off)
    parts = {"terrain": terr, "buildings": _buildings(sc, off), "defences": _defences(sc, off, hgrid),
             "water": _water(sc, off, hgrid, md)}
    sc3 = trimesh.Scene()
    for name, m in parts.items():
        if m is not None: sc3.add_geometry(m, geom_name=name, node_name=name)
    datum = "belfast" if "Northern Ireland" in A.get("terrain_source", "") or "OSNI" in A.get("terrain_source", "") else "odn"
    extras = dict(area=A["name"], run=res.get("run", run.name), origin_bng=[round(Ec, 2), round(Nc, 2)],
                  origin_height_m=h0, height_datum="Belfast" if datum == "belfast" else "ODN (m AOD)",
                  axes="x = grid east, y = up, z = grid south (metres)",
                  water="deepest water during the run", roofs=sc.get("pitched_roofs"))
    glb = _finish_glb(sc3.export(file_type="glb"), extras)
    work = run / "model3d_export"
    if work.exists(): shutil.rmtree(work)
    work.mkdir()
    (work / "scene.glb").write_bytes(glb)
    place = placement(Ec, Nc, h0, datum)
    if place:
        (work / "tileset.json").write_text(json.dumps(tileset("scene.glb", sc3.bounds.tolist(), place, extras), indent=1))
        lon_s = f"{abs(place['lon']):.6f} {'W' if place['lon'] < 0 else 'E'}"
        where = (f"places scene.glb on the globe (3D Tiles 1.1). Origin {place['lat']:.6f} N, {lon_s},\n"
                 f"              ellipsoidal height {place['h_ellipsoid']:.2f} m (= {h0} m {'Belfast datum' if datum == 'belfast' else 'AOD'} + "
                 f"{place['geoid_separation']:.2f} m OSGM15 geoid separation).\n"
                 f"              Grid convergence ({place['grid_convergence_deg']:.3f} deg) and scale factor ({place['scale']:.6f}) applied.")
    else:
        where = ("not made: the OSGM15 geoid grid could not be downloaded from cdn.proj.org, and without it the\n"
                 "              model would sit about 50 m off the ground on the globe. Retry when online.")
    nb = len(sc["buildings"]); pr = sc.get("pitched_roofs") or {}
    (work / "README.txt").write_text(f"""UK Flood Sandbox: 3D export
Area: {A['name']}    Run: {res.get('run', run.name)}    Exported: {time.strftime('%Y-%m-%d %H:%M')}

scene.glb     glTF 2.0 binary, true scale (no exaggeration). Nodes: terrain (model grid, land-cover texture),
              buildings ({nb}; pitched roofs: {pr.get('lidar', 0)} fitted to LiDAR, {pr.get('osm', 0)} from
              OpenStreetMap tags), defences (up to their crest), water (deepest water during the run, coloured
              by depth). Trees and imported IFC models are not included.
              Local frame: x = grid east, y = up, z = grid south, metres from British National Grid
              E {Ec:.2f}, N {Nc:.2f}; heights relative to {h0} m {'(Belfast datum)' if datum == 'belfast' else 'AOD'}.
              Opens in Blender, Windows 3D Viewer, https://gltf-viewer.donmccurdy.com and similar.
tileset.json  {where}
              Open in CesiumJS (Cesium3DTileset.fromUrl), QGIS 3D (Layer > Add Layer > Add Cesium 3D Tiles
              Layer) or ArcGIS. Keep it next to scene.glb. Serve both over http for web viewers.
              Earth curvature isn't applied inside the model (about 8 cm at 1 km from the origin); horizontal
              placement uses the app's own British National Grid conversion, as its maps do.

Sources: terrain and roofs from national LiDAR; buildings (c) OpenStreetMap contributors (ODbL); geoid OSGM15
(c) Ordnance Survey. Indicative results from a simplified model.
""")
    out = run / "model3d_export.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f_ in sorted(work.iterdir()): z.write(f_, f"{run.name}_3d/{f_.name}")
    shutil.rmtree(work)
    return out
