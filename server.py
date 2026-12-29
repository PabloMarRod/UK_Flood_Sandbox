"""UK Flood Sandbox: local server.

    python server.py            then open http://localhost:8765
"""
import net  # noqa: F401  (network setup: user agent, certificates)
import json, re, shutil, subprocess, sys, threading, time, traceback, uuid, webbrowser
import presence, safeio
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path

PORT = 8765
ROOT = Path(__file__).parent
RUNS = ROOT / "runs"
MAX_JSON = 50_000_000          # bytes in a JSON request (video frames are the largest, a few hundred kB each)
_RID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def rid_ok(rid):
    """A run id names one folder in runs/: letters, digits, - and _ only, so a request can't reach outside it."""
    return bool(_RID.fullmatch(rid or ""))
JOB = {"kind": None, "id": None, "proc": None}   # one heavy job at a time: a run or an area preparation
LOCK = threading.Lock()


def start_bench():
    """Run the speed test as a background job (call with LOCK held)."""
    (RUNS / "_bench").mkdir(parents=True, exist_ok=True)
    safeio.write_json(RUNS / "_bench" / "status.json", {"state": "running", "progress": 0, "step": "Starting"})
    JOB.update(kind="bench", id="_bench", proc=subprocess.Popen([sys.executable, str(ROOT / "bench.py")], cwd=ROOT))


def auto_bench():
    """First start on this computer: measure it once, in the background, when nothing else is running."""
    time.sleep(8)
    if core.calibration().get("bench"): return
    with LOCK:
        if not busy(): start_bench()
SCENE_LOCK = threading.Lock()


def busy():
    return JOB["proc"] is not None and JOB["proc"].poll() is None


def latest_result(area_id):
    best = None
    for s in RUNS.glob("*/result.json"):
        try:
            p = json.loads((s.parent / "params.json").read_text())
        except Exception:
            continue
        if p.get("area") == area_id and (best is None or s.parent.name > best.parent.name):
            best = s
    return best


def _ll(coords):
    from pyproj import Transformer
    tf = Transformer.from_crs(27700, 4326, always_xy=True)
    return [[round(la, 7), round(lo, 7)] for lo, la in (tf.transform(x, y) for x, y in coords)]


def _bld_ring(A, k):
    from shapely import wkt
    bm = json.loads((Path(A["dir"]) / "cache" / "bld_meta.json").read_text())
    return list(wkt.loads(bm[k]["wkt"]).exterior.coords)


PRESENCE = presence.Presence()        # the browser tabs that have the app open (see presence.py)


def scenario_name(area, given):
    """The name a run is saved under: the one given, else the next 'Scenario NNN' for that area (001 first)."""
    given = " ".join(str(given or "").split())
    if given:
        return given[:80]
    top = 0
    for f in RUNS.glob("*/params.json"):
        try: q = json.loads(f.read_text())
        except (OSError, ValueError): continue
        m = re.fullmatch(r"Scenario (\d+)", str(q.get("name") or "")) if q.get("area") == area else None
        if m: top = max(top, int(m.group(1)))
    return f"Scenario {top + 1:03d}"


def job_running():
    """The kind of job running now, or None. Unlike api_current_kind() it changes nothing (that one stops the speed test)."""
    with LOCK:
        return JOB.get("kind") if busy() else None


def watch_presence(srv, clock=time.monotonic, interval=2.0):
    """Stop the server once its last browser tab has gone and no run or area preparation is in progress (with
    --stop-when-closed). The speed test is not waited for: it stops with the app and runs again on a later start."""
    while True:
        time.sleep(interval)
        kind = job_running()
        if PRESENCE.should_stop(clock(), busy=kind not in (None, "bench")):
            print("The last browser tab has closed: stopping.", flush=True)
            if kind == "bench":
                with LOCK:
                    try: JOB["proc"].kill()
                    except Exception: pass
            srv.shutdown()
            return True


def api_current_kind():
    """The kind of job still running (a run or an area preparation), else None: the model mustn't be rebuilt under
    it. JOB keeps the last job's kind after it ends, so ask whether its process is still alive. The speed test only
    measures the computer, so it gives way: it is stopped (and runs again on a later start, as it never finished)."""
    with LOCK:
        if not busy():
            return None
        if JOB.get("kind") == "bench":
            try:
                JOB["proc"].kill(); JOB["proc"].wait(timeout=10)
            except Exception:
                pass
            safeio.write_json(RUNS / "_bench" / "status.json", {"state": "cancelled", "progress": 0,
                                                                "step": "Stopped to change a building; it runs again on a later start"})
            JOB.update(kind=None, id=None, proc=None)
            return None
        return JOB.get("kind")


def busy_message(kind):
    return {"run": "A simulation is running: wait for it to finish, or cancel it, before changing buildings.",
            "area": "An area is being prepared: wait for it to finish before changing buildings."}.get(
        kind, "Wait for the running job to finish.")


def culvert_rows(A):
    """The area's culverts with the size each run will use and where that size comes from."""
    from shapely.geometry import LineString
    from pyproj import Transformer
    inv = Transformer.from_crs(27700, 4326, always_xy=True)
    rows = []
    for c in areas.mesh_meta(A).get("culvert_list", []):
        shp, w, h, src = core.culvert_size(c, A.get("culverts_user"))
        mid = LineString(c["pts"]).interpolate(0.5, normalized=True); lon, lat = inv.transform(mid.x, mid.y)
        rows.append(dict(id=c["id"], name=c["name"], waterway=c["waterway"], length=round(LineString(c["pts"]).length),
                         shape=shp, width=round(w, 2), height=round(h, 2), source=src, at=[round(lat, 6), round(lon, 6)],
                         found_in=c.get("source", "OpenStreetMap")))
    return rows



class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _status(self, path, kind, rid):
        st = safeio.read_json(path)
        with LOCK:
            mine = JOB["id"] == rid and JOB["kind"] == kind
            alive = mine and busy()
        if st is None:
            if mine and not alive:      # the job process ended without reporting
                return {"state": "error", "error": "The job stopped unexpectedly. See the console window for details."}
            return {"state": "starting", "progress": 0}
        if st["state"] not in ("done", "error") and mine and not alive:
            st = {"state": "error", "error": "The job stopped unexpectedly. See the console window for details."}
        if st["state"] in ("done", "error"):
            with LOCK:
                if JOB["id"] == rid and JOB["kind"] == kind:
                    JOB.update(kind=None, id=None, proc=None)
        return st

    def _from_this_app(self):
        """Only this app's own pages may use the server. A request naming another host (a DNS rebinding attack) or
        sent from another site's page (its Origin header) is refused, so a website open in the same browser can't
        start runs, upload files, delete areas or read results. Tools without an Origin header (curl, tests) pass."""
        port = self.server.server_address[1]
        hosts = {f"localhost:{port}", f"127.0.0.1:{port}", f"[::1]:{port}"}
        if (self.headers.get("Host") or "").lower() not in hosts:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin.lower() in {f"http://{h}" for h in hosts}

    def _refuse(self):
        self._send(403, {"error": "Requests are only accepted from this app's own page."})

    def do_GET(self):
        if not self._from_this_app(): return self._refuse()
        try:
            self._get()
        except Exception as e:
            traceback.print_exc()
            try: self._send(500, {"error": f"server error: {e}"})
            except Exception: pass

    def do_POST(self):
        if not self._from_this_app(): return self._refuse()
        try:
            self._post()
        except Exception as e:
            traceback.print_exc()
            try: self._send(500, {"error": f"server error: {e}"})
            except Exception: pass

    def _local_post(self, p):
        """Local data: /api/local/<area>/upload?name= (raw GIS file: layers found), /save ({choices}), /remove ({file})."""
        import localdata
        from urllib.parse import urlparse, parse_qs
        parts = p.strip("/").split("/")
        if len(parts) != 4:
            return self._send(404, {"error": "not found"})
        try:
            A = areas.load(parts[2])
        except ValueError as e:
            return self._send(404, {"error": str(e)})
        up = Path(A["dir"]) / "local_upload"; act = parts[3]; n = int(self.headers.get("Content-Length", 0))
        if act == "upload":
            if n > localdata.MAX_UPLOAD:
                return self._send(413, {"error": f"The file is larger than {localdata.MAX_UPLOAD // 1_000_000} MB."})
            name = Path(parse_qs(urlparse(self.path).query).get("name", ["data"])[0]).name; ext = Path(name).suffix.lower()
            if ext not in (".geojson", ".json", ".gpkg", ".zip"):
                return self._send(400, {"error": "Upload a GeoJSON, a GeoPackage (.gpkg) or a .zip holding shapefiles."})
            shutil.rmtree(up, ignore_errors=True); up.mkdir(parents=True)
            f = up / (Path(name).stem + (".geojson" if ext == ".json" else ext)); f.write_bytes(self.rfile.read(n))   # layer names follow it
            (up / "name.txt").write_text(name)
            try:
                return self._send(200, dict(name=name, layers=localdata.check(A, f, up / "x")))
            except Exception as e:
                return self._send(400, {"error": f"Couldn't read the file: {e}"})
        body = json.loads(self.rfile.read(n) or b"{}")
        if act in ("save", "remove") and (k_ := api_current_kind()):
            return self._send(409, {"error": busy_message(k_)})
        if act == "save":
            f = next((x for x in sorted(up.iterdir()) if x.is_file() and x.name != "name.txt"), None) if up.exists() else None
            if f is None:
                return self._send(400, {"error": "Upload the file again."})
            added = localdata.save(A, f, up / "x", body.get("choices") or {}, (up / "name.txt").read_text())
        elif act == "remove":
            localdata.remove(A, str(body.get("file", ""))); added = {}
        else:
            return self._send(404, {"error": "not found"})
        areas.build_mesh(A); (Path(A["dir"]) / "cache" / "scene.json").unlink(missing_ok=True)      # rebuilt with them
        return self._send(200, dict(added=added, files=localdata.listing(A)))

    def _sewer_post(self, p):
        """Drainage network import: /api/sewer/<area>/upload (raw file), /check (mapping, accepted fixes, save), /remove."""
        import sewer
        from urllib.parse import urlparse, parse_qs
        parts = p.strip("/").split("/")
        if len(parts) != 4:
            return self._send(404, {"error": "not found"})
        try:
            A = areas.load(parts[2])
        except ValueError as e:
            return self._send(404, {"error": str(e)})
        up = Path(A["dir"]) / "sewer_upload"; act = parts[3]
        n = int(self.headers.get("Content-Length", 0))
        if act == "upload":
            if n > sewer.MAX_UPLOAD:
                return self._send(413, {"error": f"The file is larger than {sewer.MAX_UPLOAD // 1_000_000} MB."})
            name = Path(parse_qs(urlparse(self.path).query).get("name", ["network"])[0]).name
            ext = Path(name).suffix.lower()
            if ext not in (".inp", ".gpkg", ".zip"):
                return self._send(400, {"error": "Upload a SWMM .inp file, a GeoPackage (.gpkg), or a .zip holding "
                                                 "shapefiles or an ArcGIS file geodatabase (.gdb)."})
            shutil.rmtree(up, ignore_errors=True); up.mkdir(parents=True)
            f = up / ("upload" + ext); f.write_bytes(self.rfile.read(n))
            (up / "name.txt").write_text(name)
            try:
                return self._send(200, dict(sewer.inspect(f, up / "x"), name=name))
            except Exception as e:
                return self._send(400, {"error": f"Couldn't read the file: {e}"})
        body = json.loads(self.rfile.read(n) or b"{}")
        if act == "remove":
            sewer.remove(A); return self._send(200, {"ok": True})
        if act == "check":
            f = next(iter(sorted(up.glob("upload.*"))), None) if up.exists() else None
            if f is None:
                return self._send(400, {"error": "Upload a file first."})
            try:
                r = sewer.check(f, body.get("mapping"), A, body.get("accept") or [], up / "x")
            except Exception as e:
                traceback.print_exc()
                return self._send(400, {"error": f"Couldn't read the network: {e}"})
            saved = False
            if body.get("save") and r["status"] == "ok":
                sewer.save(A, r, (up / "name.txt").read_text()); saved = True
            r.pop("network", None)
            return self._send(200, dict(r, saved=saved))
        return self._send(404, {"error": "not found"})

    def _ifc_post(self, p):
        """IFC or scanned buildings: /api/ifc/<area>/upload (raw .ifc, .las, .laz or .e57), /check, /save (rebuilds the
        model), /remove, /openings (doors and windows marked on a scan)."""
        import ifcbuilding, scanbuilding, sewer
        from urllib.parse import urlparse, parse_qs
        parts = p.strip("/").split("/")
        if len(parts) != 4:
            return self._send(404, {"error": "not found"})
        try:
            A = areas.load(parts[2])
        except ValueError as e:
            return self._send(404, {"error": str(e)})
        up = Path(A["dir"]) / "ifc_upload"; act = parts[3]; n = int(self.headers.get("Content-Length", 0))
        if act == "upload":
            if n > 400_000_000:
                return self._send(413, {"error": "The file is larger than 400 MB."})
            name = Path(parse_qs(urlparse(self.path).query).get("name", ["model.ifc"])[0]).name
            ext = Path(name).suffix.lower()
            if ext not in (".ifc",) + scanbuilding.POINT_FORMATS + scanbuilding.MESH_FORMATS:
                return self._send(400, {"error": "Upload an IFC model (.ifc), a point cloud (.las, .laz, .e57, .xyz, .pts, .csv) "
                                                 "or a mesh (.obj, .ply, .glb, .gltf)."})
            shutil.rmtree(up, ignore_errors=True); up.mkdir(parents=True)
            (up / ("model" + ext)).write_bytes(self.rfile.read(n)); (up / "name.txt").write_text(name)
            body = {}
        else:
            body = json.loads(self.rfile.read(n) or b"{}")
        if act == "survey":                       # a property survey: airbricks and walls
            try:
                b = ifcbuilding.set_survey(A, Path(str(body.get("id", ""))).name, body.get("airbricks"), body.get("walls"), body.get("drains"))
            except Exception as e:
                return self._send(400, {"error": f"Couldn't save the survey: {e}"})
            return self._send(200, b)
        if act == "openings":
            try:
                b = scanbuilding.set_openings(A, Path(str(body.get("id", ""))).name, body.get("openings") or [])
            except Exception as e:
                return self._send(400, {"error": f"Couldn't save the openings: {e}"})
            (Path(A["dir"]) / "cache" / "scene.json").unlink(missing_ok=True)   # the 3D view shows the marks
            return self._send(200, {"ok": True, "ffl": b["ffl"], "doors": len(b["doors"]), "windows": len(b["windows"])})
        if act == "remove":
            if (k_ := api_current_kind()):
                return self._send(409, {"error": busy_message(k_)})
            ifcbuilding.remove(A, str(body.get("id", "")))
            areas.build_mesh(A); (Path(A["dir"]) / "cache" / "scene.json").unlink(missing_ok=True)
            return self._send(200, {"ok": True})
        f = next((p_ for p_ in sorted(up.glob("model.*"))), None) if up.exists() else None
        if f is None:
            return self._send(400, {"error": "Upload a model or a scan first."})
        mod = ifcbuilding if f.suffix.lower() == ".ifc" else scanbuilding
        pl = body.get("placement"); ffl = body.get("ffl")
        if pl and "lat" in pl:                                       # centre dragged on the map -> the file's origin in BNG
            from pyproj import Transformer
            import math as _m
            E_, N_ = Transformer.from_crs(4326, 27700, always_xy=True).transform(float(pl["lng"]), float(pl["lat"]))
            if mod is scanbuilding:                                  # a scan is turned about its own centre
                pl = dict(E=E_, N=N_, rot=float(pl.get("rot", 0)))
            else:
                loc = ifcbuilding.read_local_centre(f); a_ = _m.radians(float(pl.get("rot", 0)))
                pl = dict(E=E_ - (loc[0] * _m.cos(a_) - loc[1] * _m.sin(a_)), N=N_ - (loc[0] * _m.sin(a_) + loc[1] * _m.cos(a_)), rot=float(pl.get("rot", 0)))
        try:
            r = mod.check(f, A, sewer.Ground(A), placement=pl, accepted=body.get("accept") or [],
                                  ffl_user=float(ffl) if ffl not in (None, "") else None)
        except Exception as e:
            traceback.print_exc(); return self._send(400, {"error": f"Couldn't read the model: {e}"})
        out = dict(status=r["status"], issues=r["issues"], name=(up / "name.txt").read_text(),
                   source="scan" if mod is scanbuilding else "ifc")
        prev = r.get("preview") or r.get("building")
        if prev:
            out["preview"] = dict(footprint=_ll(prev["footprint"]), ffl=prev["ffl"], ground_min=prev["ground_min"], area=prev["area"],
                                  doors=[dict(d, ll=_ll([[d["x"], d["y"]]])[0]) for d in prev["doors"]], storeys=prev["storeys"],
                                  spaces=len(prev["spaces"]), replaces=[_ll(_bld_ring(A, k)) for k in prev["replaces"]], rot=prev.get("rot", 0),
                                  centre=_ll([[sum(x for x, _ in prev["footprint"]) / len(prev["footprint"]),
                                               sum(y for _, y in prev["footprint"]) / len(prev["footprint"])]])[0])
        if r.get("local"):
            out["local"] = r["local"]
        if act == "save":
            if r["status"] != "ok":
                return self._send(400, dict(out, error="Resolve the issues first."))
            if (k_ := api_current_kind()):
                return self._send(409, {"error": busy_message(k_)})
            for old_id in r["building"].get("replaces_added", []):       # the user accepted replacing an added building
                ifcbuilding.remove(A, old_id)
            bid = mod.save(A, f, r, body.get("name") or out["name"].rsplit(".", 1)[0], placement=pl,
                                   ffl_user=float(ffl) if ffl not in (None, "") else None)
            areas.build_mesh(A); (Path(A["dir"]) / "cache" / "scene.json").unlink(missing_ok=True)
            return self._send(200, dict(out, saved=bid))
        return self._send(200, out)

    def _get(self):
        p = self.path.split("?")[0]
        if p.startswith("/api/ifcreport/"):
            import ifcbuilding
            _, _, _, rid, bid = p.split("/")[:5]
            rd = ROOT / "runs" / Path(rid).name
            try:
                A = areas.load(json.loads((rd / "params.json").read_text())["area"])
                return self._send(200, ifcbuilding.report(A, rd, Path(bid).name))
            except Exception as e:
                traceback.print_exc(); return self._send(400, {"error": str(e)})
        if p.startswith("/api/ifc/"):
            import ifcbuilding
            try:
                A = areas.load(p.rsplit("/", 1)[1])
            except ValueError as e:
                return self._send(404, {"error": str(e)})
            return self._send(200, [dict(id=b["id"], name=b.get("name"), ffl=b.get("ffl"), area=b.get("area"), source=b.get("source", "ifc"),
                                         doors=sum(1 for d in b.get("doors", []) if d.get("kind", "external") == "external"),
                                         spaces=len(b.get("spaces", [])), footprint=_ll(b["footprint"]),
                                         footprint_bng=[[round(x, 2), round(y, 2)] for x, y in b["footprint"]], survey=b.get("survey") or {},
                                         door_names=[d["name"] for d in b.get("doors", []) if d.get("kind", "external") == "external"],
                                         openings=[dict(kind=k_, x=o["x"], y=o["y"], sill=o["sill"], width=o.get("width"),
                                                        height=(o.get("height") if k_ == "door" else (o.get("top", o["sill"] + 1.2) - o["sill"])))
                                                   for k_, L_ in (("door", b.get("doors", [])), ("window", b.get("windows", [])))
                                                   for o in L_] if b.get("source") == "scan" else [])
                                    for b in ifcbuilding.load_all(A)])
        if p.startswith("/api/buildingsnear/"):                     # mapped outlines around a point, as a placement guide
            from urllib.parse import urlparse, parse_qs
            from shapely.geometry import Point
            from shapely import wkt
            from pyproj import Transformer
            q = parse_qs(urlparse(self.path).query)
            try:
                A = areas.load(p.rsplit("/", 1)[1])
                x, y = Transformer.from_crs(4326, 27700, always_xy=True).transform(float(q["lng"][0]), float(q["lat"][0]))
                bm = json.loads((Path(A["dir"]) / "cache" / "bld_meta.json").read_text())
            except Exception as e:
                return self._send(400, {"error": str(e)})
            c = Point(x, y).buffer(float(q.get("r", ["200"])[0]))
            return self._send(200, [_ll(list(g.exterior.coords)) for g in (wkt.loads(b["wkt"]) for b in bm if not b.get("ifc")) if g.intersects(c)][:400])
        if p.startswith("/api/buildingat/"):
            from urllib.parse import urlparse, parse_qs
            from shapely.geometry import Point
            from shapely import wkt
            from pyproj import Transformer
            q = parse_qs(urlparse(self.path).query)
            try:
                A = areas.load(p.rsplit("/", 1)[1])
                x, y = Transformer.from_crs(4326, 27700, always_xy=True).transform(float(q["lng"][0]), float(q["lat"][0]))
                bm = json.loads((Path(A["dir"]) / "cache" / "bld_meta.json").read_text())
            except Exception as e:
                return self._send(400, {"error": str(e)})
            for k, b in enumerate(bm):
                g = wkt.loads(b["wkt"])
                if g.contains(Point(x, y)):
                    c = g.centroid
                    return self._send(200, dict(index=k, area=b["area"], type=b["type"], name=b.get("name"), ifc=b.get("ifc"),
                                                ring=_ll(list(g.exterior.coords)), E=c.x, N=c.y))
            return self._send(200, {"none": True})
        if p.startswith("/api/sewer/"):
            import sewer
            try:
                A = areas.load(p.rsplit("/", 1)[1])
            except ValueError as e:
                return self._send(404, {"error": str(e)})
            return self._send(200, sewer.geojson(A) or {"none": True})
        if p == "/diagram.html":
            return self._send(200, (ROOT / "static" / "diagram.html").read_bytes(), "text/html; charset=utf-8")
        if p == "/presence.js":
            return self._send(200, (ROOT / "static" / "presence.js").read_bytes(), "application/javascript; charset=utf-8")
        if p == "/view3d.js":
            return self._send(200, (ROOT / "static" / "view3d.js").read_bytes(), "application/javascript; charset=utf-8")
        if p in ("/", "/index.html"):
            return self._send(200, (ROOT / "static" / "index.html").read_bytes(), "text/html; charset=utf-8")
        if p == "/api/areas":
            return self._send(200, {"areas": areas.listing(), "k": core.k_per_cell(), "max_cells": areas.MAX_CELLS, "hard_cells": areas.ceiling_cells(),
                                    "max_run_s": core.MAX_RUN_S})
        if p.startswith("/api/diagram/"):             # the water system diagram of a run: JSON, or /drawio to download
            import diagram
            parts = p.split("/"); rid = parts[3] if len(parts) > 3 else ""; run = RUNS / rid
            if not rid_ok(rid) or not (run / "result.json").exists():
                return self._send(404, {"error": "run not found"})
            try:
                d = diagram.build(run)
            except ValueError as ex:
                return self._send(400, {"error": str(ex)})
            if len(parts) > 4 and parts[4] == "drawio":
                body = diagram.drawio(d).encode()
                self.send_response(200); self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Disposition", f'attachment; filename="water diagram {rid}.drawio"')
                self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
            return self._send(200, d)
        if p.startswith("/api/local/"):               # the area's local data, by file
            import localdata
            try:
                return self._send(200, dict(files=localdata.listing(areas.load(p.split("/")[3]))))
            except (ValueError, IndexError) as e:
                return self._send(404, {"error": str(e)})
        if p.startswith("/api/culverts/"):            # the area's culverts and their sizes
            try:
                A = areas.load(p.rsplit("/", 1)[1])
            except ValueError as e:
                return self._send(404, {"error": str(e)})
            return self._send(200, {"culverts": culvert_rows(A), "mapped": areas.mesh_meta(A).get("culverts", 0)})
        if p.startswith("/api/area/"):
            try:
                A = areas.load(p.rsplit("/", 1)[1])
            except ValueError as e:
                return self._send(404, {"error": str(e)})
            res = latest_result(A["id"])
            base = Path(A["dir"]) / "cache" / "baseline.json"
            result = json.loads(res.read_text()) if res else (json.loads(base.read_text()) if base.exists() else None)
            if result is not None:
                result.setdefault("run", res.parent.name if res else f"{A['id']}-baseline")
            return self._send(200, {"area": {k: v for k, v in A.items() if k != "dir"},
                                    "static": areas.static_layers(A), "result": result,
                                    "baseline": json.loads(base.read_text())["stats"] if base.exists() else None})
        if p == "/api/system":                    # this computer, the speed test and the resulting limits
            import sysinfo
            cal = core.calibration(); st = safeio.read_json(RUNS / "_bench" / "status.json") or {}
            return self._send(200, dict(info=sysinfo.info(), k=core.k_per_cell(), threads=cal.get("threads"), backend=cal.get("backend"),
                                        mem_kb_per_cell=cal.get("mem_kb_per_cell"), ceiling_cells=areas.ceiling_cells(),
                                        bench=cal.get("bench"), bench_status=st, running=bool(JOB.get("kind") == "bench" and busy())))
        if p == "/api/current":
            with LOCK:
                if busy():
                    d = (RUNS if JOB["kind"] == "run" else areas.AREAS) / JOB["id"]
                    return self._send(200, {"kind": JOB["kind"], "id": JOB["id"],
                                            "params": safeio.read_json(d / "params.json") if JOB["kind"] == "run" else None})
            return self._send(200, {"kind": None})
        if p == "/api/tidestats":
            import estuary
            from urllib.parse import urlparse, parse_qs
            eid = parse_qs(urlparse(self.path).query).get("est", ["tyne"])[0]
            return self._send(200, estuary.tide_recent_stats(eid))
        if p.startswith("/api/scene/"):
            import scene
            try:
                A = areas.load(p.rsplit("/", 1)[1])
            except ValueError as e:
                return self._send(404, {"error": str(e)})
            f = Path(A["dir"]) / "cache" / "scene.json"
            if f.exists() and b'"version": 4' not in f.read_bytes()[-400:]:
                f.unlink()                       # older scenes (before roofs, trees; unclipped defences) are rebuilt once
            if not f.exists():
                with SCENE_LOCK:
                    if not f.exists(): scene.build_scene(A)
            return self._send(200, f.read_bytes())
        if p.startswith("/api/rofsw/"):            # EA national surface-water map for an area: classes per cell
            import rofsw, base64
            from urllib.parse import urlparse, parse_qs
            qs = parse_qs(urlparse(self.path).query); A = areas.load(p.rsplit("/", 1)[1])
            try:
                c = rofsw.classes(A, qs.get("layer", ["rofsw"])[0])
            except Exception as e:
                return self._send(502, {"error": str(e)})
            return self._send(200, dict(NX=A["NX"], NY=A["NY"], cells_u8=base64.b64encode(c.tobytes()).decode(),
                                        counts={k: int((c == k).sum()) for k in (1, 2, 3)}))
        if p.startswith("/api/rofsw_compare/"):    # /api/rofsw_compare/<run>?layer=...&band=1
            import rofsw
            from urllib.parse import urlparse, parse_qs
            qs = parse_qs(urlparse(self.path).query); rid = p.rsplit("/", 1)[1]
            f = RUNS / rid / "result.json"
            if not rid_ok(rid) or not f.exists(): return self._send(404, {"error": "run not found"})
            res = json.loads(f.read_text()); A = areas.load(res["area"])
            try:
                return self._send(200, rofsw.compare(A, res, qs.get("layer", ["rofsw"])[0], int(qs.get("band", ["1"])[0])))
            except Exception as e:
                return self._send(502, {"error": str(e)})
        if p == "/api/placename":               # a suggested name for a newly drawn area (OpenStreetMap)
            import places
            from urllib.parse import urlparse as _up, parse_qs as _pq    # parse_qs is a local name in _get
            qs = _pq(_up(self.path).query)
            try: lat, lon = float(qs["lat"][0]), float(qs["lon"][0])
            except (KeyError, ValueError): return self._send(400, {"error": "lat and lon needed"})
            return self._send(200, {"name": places.suggest_name(lat, lon)})
        if p.startswith("/api/scenario_name/"):   # the name the scenario form suggests: the area's next Scenario NNN
            return self._send(200, {"name": scenario_name(p.rsplit("/", 1)[1], "")})
        if p.startswith("/api/runs/"):          # this area's runs, newest first (for choosing a comparison)
            aid = p.rsplit("/", 1)[1]; out = []
            for f in sorted(RUNS.glob("*/result.json"), reverse=True):
                try:
                    q = json.loads((f.parent / "params.json").read_text())
                except Exception:
                    continue
                if q.get("area") != aid: continue
                out.append(dict(id=f.parent.name, name=q.get("name") or "", measures=len(q.get("measures") or []),
                                names=[m.get("name") for m in (q.get("measures") or [])][:6], depth=q.get("depth"), duration=q.get("duration")))
                if len(out) >= 30: break
            return self._send(200, out)
        if p.startswith("/api/measures/"):
            try:
                A = areas.load(p.rsplit("/", 1)[1])
            except ValueError as e:
                return self._send(404, {"error": str(e)})
            f = Path(A["dir"]) / "measures.json"
            return self._send(200, json.loads(f.read_text()) if f.exists() else [])
        if p.startswith("/api/areajob/"):
            aid = p.rsplit("/", 1)[1]
            return self._send(200, self._status(areas.AREAS / aid / "status.json", "area", aid))
        if p.startswith("/api/job/"):
            rid = p.rsplit("/", 1)[1]
            if not rid_ok(rid): return self._send(400, {"error": "bad run id"})
            return self._send(200, self._status(RUNS / rid / "status.json", "run", rid))
        if p.startswith("/api/result/"):
            rid = p.rsplit("/", 1)[1]; f = RUNS / rid / "result.json"
            if not rid_ok(rid) or not f.exists(): return self._send(404, {"error": "not ready"})
            res = json.loads(f.read_text()); res.setdefault("run", rid)
            return self._send(200, res)
        if p.startswith("/api/video/") and p.endswith("/file"):
            rid = p.split("/")[3]; name = self.path.split("name=")[-1] if "name=" in self.path else "simulation.mp4"
            f = RUNS / rid / Path(name).name
            if not rid_ok(rid) or not f.exists(): return self._send(404, {"error": "no video"})
            data = f.read_bytes()
            ctype = {".mp4": "video/mp4", ".pdf": "application/pdf", ".zip": "application/zip"}.get(f.suffix, "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", f'attachment; filename="{rid}-{f.name}"'); self.end_headers()
            self.wfile.write(data); return
        self._send(404, {"error": "not found"})

    def _post(self):
        p = self.path.split("?")[0]
        if p.startswith("/api/sewer/"):
            return self._sewer_post(p)
        if p.startswith("/api/local/"):
            return self._local_post(p)
        if p.startswith("/api/ifc/"):
            return self._ifc_post(p)
        n = int(self.headers.get("Content-Length", 0))
        if n > MAX_JSON:
            return self._send(413, {"error": "The request is too large."})
        body = json.loads(self.rfile.read(n) or b"{}")
        if p == "/api/presence":               # a page opening, still open (every 30 s) or closing
            tab = str(body.get("tab", ""))[:64]
            if tab:
                (PRESENCE.closed if body.get("state") == "closed" else PRESENCE.seen)(tab, time.monotonic())
            self.send_response(204); self.end_headers()
            return
        if p in ("/api/check", "/api/run"):
            try:
                A = areas.load(body.get("area", ""))
                q, warn = core.validate(A, body)
            except ValueError as e:
                return self._send(200 if p == "/api/check" else 400, {"ok": False, "error": str(e)})
            if p == "/api/check":
                return self._send(200, {"ok": True, "params": q, "warnings": warn, "forcing": core.forcing_preview(q)})
            with LOCK:
                if busy():
                    return self._send(409, {"error": "Another job is running.", "busy": True})
                rid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
                q["name"] = scenario_name(q["area"], q.get("name"))       # unnamed: the next Scenario NNN
                run = RUNS / rid; run.mkdir(parents=True)
                (run / "params.json").write_text(json.dumps(q))
                proc = subprocess.Popen([sys.executable, str(ROOT / "worker.py"), str(run.resolve())], cwd=run)
                JOB.update(kind="run", id=rid, proc=proc)
            return self._send(200, {"id": rid})
        if p == "/api/areas":
            try:
                A = areas.new_area(body.get("name", "My area"), body.get("poly", []), body.get("H", 5))
            except (ValueError, TypeError) as e:
                return self._send(400, {"error": str(e)})
            with LOCK:
                if busy():
                    return self._send(409, {"error": "Another job is running.", "busy": True})
                areas.save(A)
                proc = subprocess.Popen([sys.executable, str(ROOT / "prepare.py"), A["id"]], cwd=ROOT)
                JOB.update(kind="area", id=A["id"], proc=proc)
            return self._send(200, {"id": A["id"]})
        if p.startswith("/api/measures/"):
            A = areas.load(p.rsplit("/", 1)[1])
            import core as _core
            ms = _core.check_measures(A, body if isinstance(body, list) else body.get("measures", []))
            (Path(A["dir"]) / "measures.json").write_text(json.dumps(ms))
            return self._send(200, ms)
        if p == "/api/bench":                      # start the speed test
            with LOCK:
                if busy(): return self._send(409, {"error": "Another job is running.", "busy": True})
                start_bench()
            return self._send(200, {"ok": True})
        if p.startswith("/api/culverts/"):            # save or reset the size you know for one culvert
            try:
                A = areas.load(p.rsplit("/", 1)[1])
            except ValueError as e:
                return self._send(404, {"error": str(e)})
            cid = str(body.get("id", ""))
            if cid not in {c["id"] for c in areas.mesh_meta(A).get("culvert_list", [])}:
                return self._send(400, {"error": "unknown culvert"})
            user = dict(A.get("culverts_user") or {})
            if body.get("reset"):
                user.pop(cid, None)
            else:
                try:
                    shp = body.get("shape") if body.get("shape") in ("circular", "box") else "circular"
                    w = float(body["width"]); h = float(body.get("height") or w)
                except (KeyError, TypeError, ValueError):
                    return self._send(400, {"error": "give the culvert's width (and height for a box) in metres"})
                if not (0.1 <= w <= 20 and 0.1 <= h <= 20):
                    return self._send(400, {"error": "culvert sizes must be between 0.1 and 20 m"})
                user[cid] = dict(shape=shp, width=w, height=h if shp == "box" else w)
            A["culverts_user"] = user; areas.save(A)
            return self._send(200, {"culverts": culvert_rows(A)})
        if p.startswith("/api/export/"):           # /api/export/<run>/gis, /report or /model3d
            import export, export3d
            parts = p.split("/"); rid, kind = parts[3], parts[4]
            run = RUNS / rid
            if not rid_ok(rid) or not (run / "result.json").exists():
                return self._send(404, {"error": "run not found (results from before this version cannot be exported; rerun it)"})
            try:
                if kind == "gis": out = export.gis(run, body.get("epsg", 27700))
                elif kind == "model3d": out = export3d.model(run)
                else: out = export.report(run, body.get("description", ""), body.get("snapshot"), body.get("ref"), float(body.get("factor", 1) or 1))
            except ValueError as ex:
                return self._send(400, {"error": str(ex)})
            except Exception as ex:
                import traceback; traceback.print_exc()
                return self._send(500, {"error": f"{type(ex).__name__}: {ex}"})
            return self._send(200, {"ok": True, "file": f"/api/video/{rid}/file?name={out.name}", "path": str(out), "size": out.stat().st_size})
        if p.startswith("/api/video/"):
            # /api/video/<run>/frame   {k, data: "data:image/jpeg;base64,..."}   or   /api/video/<run>/finish {fps, name}
            parts = p.split("/"); rid, act = parts[3], parts[4]
            if not rid_ok(rid) or not (RUNS / rid / "result.json").exists():   # frames only for a finished run
                return self._send(400, {"error": "bad run id"})
            d = RUNS / rid / "video_frames"; d.mkdir(parents=True, exist_ok=True)
            if act == "frame":
                import base64
                k = int(body["k"])
                if not 0 <= k <= 9999: return self._send(400, {"error": "bad frame number"})
                (d / f"f{k:04d}.jpg").write_bytes(base64.b64decode(body["data"].split(",", 1)[1]))
                return self._send(200, {"ok": True})
            if act == "finish":
                import imageio_ffmpeg, shutil
                name = Path(body.get("name") or "simulation.mp4").name
                out = RUNS / rid / name; fps = max(1, min(30, int(body.get("fps", 5))))
                cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-framerate", str(fps), "-i", str(d / "f%04d.jpg"),
                       "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)]
                r = subprocess.run(cmd, capture_output=True, text=True)
                shutil.rmtree(d, ignore_errors=True)
                if r.returncode != 0 or not out.exists():
                    return self._send(500, {"error": "video encoding failed: " + r.stderr[-300:]})
                return self._send(200, {"ok": True, "file": f"/api/video/{rid}/file?name={name}", "path": str(out), "size": out.stat().st_size})
            return self._send(404, {"error": "unknown video action"})
        if p == "/api/cancel":
            with LOCK:
                if busy():
                    JOB["proc"].kill()
                    d = (RUNS if JOB["kind"] == "run" else areas.AREAS) / JOB["id"]
                    safeio.write_json(d / "status.json", {"state": "error", "error": "Cancelled"})
                JOB.update(kind=None, id=None, proc=None)
            return self._send(200, {"ok": True})
        self._send(404, {"error": "not found"})

    def do_DELETE(self):
        if not self._from_this_app(): return self._refuse()
        p = self.path.split("?")[0]
        if p.startswith("/api/area/"):
            try:
                areas.delete(p.rsplit("/", 1)[1])
                return self._send(200, {"ok": True})
            except ValueError as e:
                return self._send(400, {"error": str(e)})
        self._send(404, {"error": "not found"})


if __name__ == "__main__":
    if not ((3, 10) <= sys.version_info[:2] <= (3, 13)):
        sys.exit(f"Python {sys.version.split()[0]} is not supported by openswmm 6.0.0a4. Use Python 3.10 to 3.13 "
                 "(the start_windows.bat / start_mac_linux.sh scripts set this up for you).")
    try:
        import openswmm.engine  # noqa: F401
    except ImportError:
        sys.exit("openswmm is not installed. Run: python -m pip install -r requirements.txt")
    if "--port" in sys.argv[:-1]:              # the launcher may pick the port
        PORT = int(sys.argv[sys.argv.index("--port") + 1])
    if "--stop-grace" in sys.argv[:-1]:        # seconds to wait after the last tab closes (tests use a short one)
        PRESENCE.grace = float(sys.argv[sys.argv.index("--stop-grace") + 1])
    import areas, core
    gone = areas.prune()
    if gone:
        print(f"Removed {len(gone)} older drawn area(s); their simulation results stay in runs/.")
    print("Preparing map layers (first start only)...")
    for a in areas.listing():
        areas.static_layers(areas.load(a["id"]))
    RUNS.mkdir(exist_ok=True)
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=auto_bench, daemon=True).start()
    if "--stop-when-closed" in sys.argv:          # started by the launcher, with no console to press Ctrl+C in
        threading.Thread(target=watch_presence, args=(srv,), daemon=True).start()
    print(f"UK Flood Sandbox running at http://localhost:{PORT}  (Ctrl+C to stop)")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
