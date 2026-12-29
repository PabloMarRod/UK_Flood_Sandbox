"""The local server only answers this app's own page; run ids can't reach outside runs/; the mesh isn't rebuilt under a
running job; text from users, files and OpenStreetMap is escaped before it becomes HTML; failures while building the
mesh become warnings; zip uploads are capped once unpacked."""
import copy, http.client, json, re, shutil, threading, zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
import pytest
import areas, core, server, sewer

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def srv():
    server.areas, server.core = areas, core              # imported in server.py's main block
    s = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s.server_address[1]
    s.shutdown()


def call(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    h = {"Host": f"localhost:{port}", **(headers or {})}
    c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
    r = c.getresponse(); data = r.read(); c.close()
    return r.status, data


CHECK = {"area": "jesmond-vale", "depth": 30, "duration": 30, "sim": 0.5, "profile": "centre"}


def test_own_page_and_tools_are_served(srv):
    assert call(srv, "POST", "/api/check", CHECK, {"Origin": f"http://localhost:{srv}"})[0] == 200
    assert call(srv, "POST", "/api/check", CHECK)[0] == 200                       # curl, scripts: no Origin
    assert call(srv, "GET", "/api/areas", headers={"Host": f"127.0.0.1:{srv}"})[0] == 200


@pytest.mark.parametrize("method,path,headers", [
    ("POST", "/api/check", {"Origin": "https://evil.example"}),                    # another site's page
    ("POST", "/api/check", {"Origin": "null"}),                                    # sandboxed frame or local file
    ("GET", "/api/areas", {"Host": "attacker.example"}),                           # DNS rebinding
    ("DELETE", "/api/area/jesmond-vale", {"Origin": "https://evil.example"}),
])
def test_other_sites_are_refused(srv, method, path, headers):
    status, _ = call(srv, method, path, CHECK if method == "POST" else None, headers)
    assert status == 403


def test_run_ids_cannot_leave_runs_folder(srv, tmp_path, monkeypatch):
    runs = tmp_path / "runs"; runs.mkdir()
    (tmp_path / "secret.json").write_text('{"nrw_api_key": "SECRET"}')
    monkeypatch.setattr(server, "RUNS", runs)
    for path in ("/api/video/../file?name=secret.json", "/api/result/..", "/api/job/.."):
        status, data = call(srv, "GET", path)
        assert status in (400, 404) and b"SECRET" not in data, path
    status, _ = call(srv, "POST", "/api/video/no-such-run/frame", {"k": 0, "data": "data:image/jpeg;base64,AAAA"})
    assert status == 400 and not (runs / "no-such-run").exists()


def test_local_data_waits_for_a_running_job(srv, monkeypatch):
    class Running:
        def poll(self): return None
    monkeypatch.setitem(server.JOB, "kind", "run"); monkeypatch.setitem(server.JOB, "id", "x")
    monkeypatch.setitem(server.JOB, "proc", Running())
    mesh = Path(areas.load("jesmond-vale")["dir"]) / "cache" / "mesh.npz"; before = mesh.stat().st_mtime_ns
    for act in ("remove", "save"):
        status, data = call(srv, "POST", f"/api/local/jesmond-vale/{act}", {"file": "x"})
        assert status == 409, data
    assert mesh.stat().st_mtime_ns == before                                       # the mesh wasn't rebuilt


UNTRUSTED = r"(^|\.)(name|error|message|found_in|cover|source)$|properties\.id$|^w$"
SAFE_SINKS = r"textContent|confirm\(|fillText|\.download\s*=|fetch\(|new Option\(|aspectRatio|name: `This building|const pl = "
APP_TEXT = {"k.name", "k_.name", "g.name", "b.name"}       # the app's own catalogue; b.name only becomes a measure name


def test_interface_escapes_untrusted_text():
    hits = []
    for i, line in enumerate((ROOT / "static" / "index.html").read_text().split("\n"), 1):
        if re.search(SAFE_SINKS, line): continue
        for m in re.finditer(r"\$\{([\w.]+)\}", line):                         # ${x} with nothing around x
            if re.search(UNTRUSTED, m.group(1)) and m.group(1) not in APP_TEXT:
                hits.append(f"line {i}: ${{{m.group(1)}}}")
    assert not hits, "unescaped text in HTML: " + "; ".join(hits)


def test_esc_is_defined_before_use():
    s = (ROOT / "static" / "index.html").read_text()
    script = s[s.index("<script>\n"):]
    first_use = re.search(r"^(?!\s*//).*?\besc\(", script, re.M).start()                # comments aside
    assert script.count("const esc =") == 1 and script.index("const esc =") < first_use
    assert "&#39;" in script.split("const esc =")[1].split("\n")[0]           # single quotes too, for attributes


def test_mesh_problems_reach_the_run_warnings(tmp_path, monkeypatch):
    import estuary
    base = areas.load("jesmond-vale"); d = tmp_path / "area"; shutil.copytree(base["dir"], d)
    A = copy.deepcopy(base); A["dir"] = str(d); A["features"] = dict(river_inflow=False, culvert=False, auto_outflow=True)
    def broken(*a, **k): raise OSError("estuary data unreadable")
    monkeypatch.setattr(estuary, "find_for", broken)
    for f in (d / "cache").glob("*"): f.unlink()
    areas.build_mesh(A)
    _, warn = core.validate(A, dict(CHECK))
    assert any("tidal river check failed" in w and "estuary data unreadable" in w for w in warn)


def test_zip_upload_is_capped_once_unpacked(tmp_path, monkeypatch):
    z = tmp_path / "net.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("pipes.shp", b"\0" * 2_000_000)                             # compresses to a few kB
    monkeypatch.setattr(sewer, "MAX_UNZIPPED", 1_000_000)
    with pytest.raises(ValueError, match="unpacks to more than"):
        sewer.unpack(z, tmp_path / "work")
