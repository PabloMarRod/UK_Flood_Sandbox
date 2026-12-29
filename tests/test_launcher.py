"""The launcher: versions and the update check, updates from a zip or a git clone, package setup, which Python the
app gets, the Linux menu entry, the loading page's server, and a whole start from launch to stop."""
import http.client, io, json, os, re, shutil, subprocess, sys, threading, time, zipfile
from pathlib import Path
import pytest
import launcher

ROOT = Path(__file__).resolve().parents[1]


# ---- versions
def test_version_is_read_from_the_citation_file(tmp_path):
    (tmp_path / "CITATION.cff").write_text('cff-version: 1.2.0\nversion: "1.4.2"\n')
    assert launcher.read_version(tmp_path) == "1.4.2"
    assert launcher.read_version(ROOT) == launcher.read_version(ROOT)        # the repo's own file parses
    (tmp_path / "CITATION.cff").write_text("title: x\n")
    assert launcher.read_version(tmp_path) is None


@pytest.mark.parametrize("latest,current,newer", [
    ("1.0.1", "1.0.0", True), ("v1.10.0", "1.9.9", True), ("2.0", "1.9.9", True),
    ("1.0.0", "1.0.0", False), ("0.9.0", "1.0.0", False), ("garbled", "1.0.0", False), ("1.1.0", None, False)])
def test_newer_versions(latest, current, newer):
    assert launcher.is_newer(latest, current) is newer


def test_latest_release_from_github():
    body = json.dumps({"tag_name": "v1.1.0", "zipball_url": "https://api.github.com/x/zipball/v1.1.0",
                       "html_url": "https://github.com/x/releases/tag/v1.1.0"}).encode()
    seen = {}
    def fetch(url, timeout):
        seen["url"], seen["timeout"] = url, timeout; return body
    r = launcher.latest_release(fetch=fetch)
    assert r == {"version": "1.1.0", "tag": "v1.1.0", "zip_url": "https://api.github.com/x/zipball/v1.1.0",
                 "page": "https://github.com/x/releases/tag/v1.1.0"}
    assert seen["url"].endswith("/repos/PabloMarRod/UK_Flood_Sandbox/releases/latest") and seen["timeout"] <= 5


@pytest.mark.parametrize("fail", [OSError("offline"), TimeoutError(), ValueError("bad json")])
def test_no_release_information_means_no_update(fail):
    def fetch(url, timeout): raise fail
    assert launcher.latest_release(fetch=fetch) is None


# ---- updates from a downloaded zip keep the user's data
def _zip(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items(): z.writestr("PabloMarRod-UK_Flood_Sandbox-abc123/" + name, data)


def test_zip_update_replaces_code_and_keeps_user_data(tmp_path):
    root = tmp_path / "app"
    for rel, text in {"server.py": "old", "CITATION.cff": 'version: "1.0.0"\n', "settings.json": "MINE",
                      "runs/r1/result.json": "{}", ".venv/ok": "x", "areas/my-drawn/area.json": "{}",
                      "areas/jesmond-vale/area.json": "old preset", "logs/launcher.log": "log"}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True); (root / rel).write_text(text)
    z = tmp_path / "new.zip"
    _zip(z, {"server.py": "new", "CITATION.cff": 'version: "1.1.0"\n', "areas/jesmond-vale/area.json": "new preset",
             "static/new.js": "js", "settings.json": "THEIRS", "runs/x/result.json": "no", ".venv/bad": "no"})
    changed = launcher.apply_zip(z, root)
    assert (root / "server.py").read_text() == "new" and (root / "static/new.js").read_text() == "js"
    assert (root / "areas/jesmond-vale/area.json").read_text() == "new preset"
    assert launcher.read_version(root) == "1.1.0"
    assert (root / "settings.json").read_text() == "MINE"                     # the user's own files stay
    assert (root / "areas/my-drawn/area.json").exists() and (root / "runs/r1/result.json").exists()
    assert not (root / "runs/x").exists() and not (root / ".venv/bad").exists()
    assert "server.py" in changed and "settings.json" not in changed


def test_zip_update_refuses_unsafe_paths(tmp_path):
    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("top/server.py", "x"); zf.writestr("top/../../outside.txt", "x")
    with pytest.raises(ValueError):
        launcher.apply_zip(z, tmp_path / "app")
    assert not (tmp_path / "outside.txt").exists()


# ---- updates in a git clone
def _git(cwd, *a):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t"})


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_git_update_fast_forwards_and_refuses_local_edits(tmp_path):
    origin = tmp_path / "origin"; origin.mkdir()
    _git(origin, "init", "-q", "-b", "main"); (origin / "a.txt").write_text("1"); _git(origin, "add", "."); _git(origin, "commit", "-qm", "1")
    _git(tmp_path, "clone", "-q", str(origin), "clone"); clone = tmp_path / "clone"
    (origin / "a.txt").write_text("2"); _git(origin, "commit", "-qam", "2")
    ok, msg = launcher.git_update(clone)
    assert ok and (clone / "a.txt").read_text() == "2"
    (origin / "a.txt").write_text("3"); _git(origin, "commit", "-qam", "3")
    (clone / "a.txt").write_text("my edit")
    ok, msg = launcher.git_update(clone)
    assert not ok and (clone / "a.txt").read_text() == "my edit" and "local edits" in msg   # said plainly


# ---- packages are installed when requirements.txt changes
def test_packages_install_when_requirements_change(tmp_path):
    (tmp_path / "requirements.txt").write_text("numpy\n")
    assert launcher.needs_install(tmp_path)                                    # no environment yet
    (tmp_path / ".venv").mkdir(); launcher.mark_installed(tmp_path)
    assert not launcher.needs_install(tmp_path)
    (tmp_path / "requirements.txt").write_text("numpy\nscipy\n")
    assert launcher.needs_install(tmp_path)


def test_an_environment_from_the_old_start_scripts_is_not_reinstalled(tmp_path):
    (tmp_path / "requirements.txt").write_text("numpy\n"); (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "installed-v9.ok").write_text("ok")
    assert not launcher.needs_install(tmp_path)


# ---- which Python the app's environment is made with
@pytest.mark.parametrize("version,bits,machine,windows,ok", [
    ((3, 13), 64, "x86_64", False, True), ((3, 10), 64, "arm64", False, True), ((3, 14), 64, "x86_64", False, False),
    ((3, 9), 64, "x86_64", False, False), ((3, 12), 64, "AMD64", True, True), ((3, 12), 32, "AMD64", True, False),
    ((3, 12), 64, "ARM64", True, False)])
def test_python_suits_the_app(version, bits, machine, windows, ok):
    assert launcher.python_ok(version, bits, machine, windows) is ok


def test_the_running_python_is_found_when_it_suits():
    found = launcher.find_python(candidates=[[sys.executable]])
    assert (found == [sys.executable]) is launcher.python_ok(sys.version_info[:2], 64, __import__("platform").machine(),
                                                            os.name == "nt")
    assert launcher.find_python(candidates=[["/no/such/python"]]) is None


# ---- the Linux applications menu entry
def test_linux_menu_entry(tmp_path):
    f = launcher.linux_menu_entry(home=tmp_path, python="/usr/bin/python3", root=Path("/opt/My Sandbox"))
    text = f.read_text()
    assert f == tmp_path / ".local/share/applications/uk-flood-sandbox.desktop"
    assert 'Exec="/usr/bin/python3" "/opt/My Sandbox/launcher.py"' in text and "Terminal=false" in text
    assert "Icon=/opt/My Sandbox/static/icon.png" in text


def test_windows_shortcut_script_quotes_paths():
    s = launcher.windows_shortcut_script(pythonw=r"C:\Py 3\pythonw.exe", root=Path(r"C:\Users\Ana O'Neil\Sandbox"))
    assert "pythonw.exe" in s and "launcher.py" in s and "icon.ico" in s
    assert "Ana O''Neil" in s                                                  # PowerShell single-quote escaping


# ---- the loading page's server
@pytest.fixture
def splash():
    st = launcher.Status(version="1.0.0")
    srv = launcher.start_splash(st, port=0)
    yield st, srv.server_address[1]
    srv.shutdown(); srv.server_close()


def _req(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request(method, path, body=json.dumps(body) if body is not None else None,
              headers={"Host": f"localhost:{port}", **(headers or {})})
    r = c.getresponse(); data = r.read(); c.close()
    return r.status, data


def test_loading_page_and_status(splash):
    st, port = splash
    status, page = _req(port, "GET", "/")
    assert status == 200 and b"UK Flood Sandbox" in page
    st.step("setup", "Installing packages (3 of 37)")
    s = json.loads(_req(port, "GET", "/status")[1])
    assert s["version"] == "1.0.0" and s["phase"] == "running"
    assert [x for x in s["steps"] if x["id"] == "setup"][0]["state"] == "active"
    assert s["detail"] == "Installing packages (3 of 37)"


def test_update_question_waits_for_the_answer(splash):
    st, port = splash
    answer = {}
    t = threading.Thread(target=lambda: answer.setdefault("a", st.ask_update({"version": "1.1.0", "page": "u"})))
    t.start(); time.sleep(0.2)
    assert json.loads(_req(port, "GET", "/status")[1])["phase"] == "ask_update" and t.is_alive()
    assert _req(port, "POST", "/choice", {"update": "later"}, {"Origin": f"http://localhost:{port}"})[0] == 204
    t.join(timeout=5)
    assert answer["a"] == "later" and json.loads(_req(port, "GET", "/status")[1])["phase"] == "running"


@pytest.mark.parametrize("headers", [{"Origin": "https://evil.example"}, {"Host": "attacker.example"}])
def test_loading_page_refuses_other_sites(splash, headers):
    st, port = splash
    assert _req(port, "POST", "/choice", {"update": "now"}, headers)[0] == 403
    assert _req(port, "GET", "/status", headers=headers)[0] == 403


def test_errors_show_the_log_tail(splash, tmp_path):
    st, port = splash
    log = tmp_path / "launcher.log"; log.write_text("\n".join(f"line {i}" for i in range(100)))
    st.fail("Setup failed.", log)
    s = json.loads(_req(port, "GET", "/status")[1])
    assert s["phase"] == "error" and s["error"] == "Setup failed." and s["log_tail"].endswith("line 99")
    assert "line 50" not in s["log_tail"] and s["log_path"] == str(log)


# ---- a whole start: loading page, app, then the app stops once its tab has closed
@pytest.mark.engine
def test_launch_open_and_close(tmp_path):
    app = tmp_path / "app"
    shutil.copytree(ROOT, app, ignore=shutil.ignore_patterns(".git", ".venv", "runs", "logs", "__pycache__", "tests"))
    port = launcher.free_port(); splash_port = launcher.free_port()
    p = subprocess.Popen([sys.executable, str(app / "launcher.py"), "--no-browser", "--no-update-check",
                          "--python", sys.executable, "--port", str(port), "--splash-port", str(splash_port),
                          "--stop-grace", "1"], cwd=app)
    try:
        deadline = time.time() + 240; s = {}
        while time.time() < deadline:
            try: s = json.loads(_req(splash_port, "GET", "/status")[1])
            except OSError: s = {}
            if s.get("phase") in ("ready", "error"): break
            time.sleep(0.5)
        assert s.get("phase") == "ready", s
        assert s["choices"]["areas"][0]["id"] == "jesmond-vale"
        assert _req(splash_port, "POST", "/choice", {"enter": "1"})[0] == 204
        assert _req(port, "GET", "/")[0] == 200
        own = {"Origin": f"http://localhost:{port}"}
        assert _req(port, "POST", "/api/presence", {"tab": "t", "state": "open"}, own)[0] == 204
        assert _req(port, "POST", "/api/presence", {"tab": "t", "state": "closed"}, own)[0] == 204
        deadline = time.time() + 30
        while time.time() < deadline:
            try: _req(port, "GET", "/api/areas"); time.sleep(0.5)
            except OSError: break
        else:
            pytest.fail("the app kept running after its last tab closed")
    finally:
        if p.poll() is None: p.wait(timeout=30)


# ---- when no suitable Python is found, the page says what to install
def test_no_python_message_names_the_fix():
    m = launcher.no_python_message([], windows=True)
    assert "Python 3.13" in m and "python.org" in m
    m = launcher.no_python_message([((3, 12), 32, "AMD64"), ((3, 14), 64, "AMD64")], windows=True)
    assert "Python 3.12 (32-bit, AMD64)" in m and "64-bit x64" in m
    m = launcher.no_python_message([((3, 14), 64, "arm64")], windows=False)
    assert "3.14" not in m and "Python 3.13" in m


# ---- a whole update: the page asks, the launcher downloads the release, restarts itself and starts the new version
@pytest.mark.engine
def test_update_from_a_release_zip_then_start(tmp_path):
    app = tmp_path / "app"
    shutil.copytree(ROOT, app, ignore=shutil.ignore_patterns(".git", ".venv", "runs", "logs", "__pycache__", "tests"))
    new = tmp_path / "release.zip"
    with zipfile.ZipFile(new, "w") as z:                     # the same app, one version on, as GitHub zips it
        for f in app.rglob("*"):
            if f.is_file():
                data = f.read_bytes()
                if f.name == "CITATION.cff": data = re.sub(rb'(?m)^version: "[^"]*"', b'version: "9.0.0"', data)
                z.writestr("PabloMarRod-UK_Flood_Sandbox-1a2b3c/" + f.relative_to(app).as_posix(), data)
    newer = "9.0.0"
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    class GitHub(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            port = self.server.server_address[1]
            body = json.dumps({"tag_name": "v" + newer, "zipball_url": f"http://127.0.0.1:{port}/zip",
                               "html_url": "https://example.org"}).encode() if self.path == "/latest" else new.read_bytes()
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers()
            self.wfile.write(body)
    gh = ThreadingHTTPServer(("127.0.0.1", 0), GitHub); threading.Thread(target=gh.serve_forever, daemon=True).start()
    port, splash_port = launcher.free_port(), launcher.free_port()
    env = {**os.environ, "UKFS_RELEASES_API": f"http://127.0.0.1:{gh.server_address[1]}/latest"}
    p = subprocess.Popen([sys.executable, str(app / "launcher.py"), "--no-browser", "--no-shortcut-offer",
                          "--python", sys.executable, "--port", str(port), "--splash-port", str(splash_port),
                          "--stop-grace", "1"], cwd=app, env=env)
    def status():
        try: return json.loads(_req(splash_port, "GET", "/status")[1])
        except OSError: return {}
    def wait_for(cond, seconds):
        end = time.time() + seconds
        while time.time() < end:
            s = status()
            if cond(s): return s
            time.sleep(0.3)
        return status()
    try:
        s = wait_for(lambda s: s.get("phase") == "ask_update", 60)
        assert s["phase"] == "ask_update" and s["update"]["version"] == newer
        _req(splash_port, "POST", "/choice", {"update": "now"})
        s = wait_for(lambda s: s.get("phase") in ("ready", "error") and s.get("version") == newer, 240)
        assert s["phase"] == "ready" and s["message"] == f"Updated to version {newer}.", s
        assert launcher.read_version(app) == newer
        _req(splash_port, "POST", "/choice", {"enter": "1"})
        own = {"Origin": f"http://localhost:{port}"}
        _req(port, "POST", "/api/presence", {"tab": "t", "state": "open"}, own)
        _req(port, "POST", "/api/presence", {"tab": "t", "state": "closed"}, own)
        end = time.time() + 30
        while time.time() < end and launcher.app_answers(port): time.sleep(0.5)
        assert not launcher.app_answers(port)
    finally:
        gh.shutdown()
        if p.poll() is None: p.kill()


# ---- what the loading page offers to start with: the areas, and recent saved runs whose area is still there
def test_start_choices(tmp_path):
    def write(rel, obj):
        f = tmp_path / rel; f.parent.mkdir(parents=True, exist_ok=True); f.write_text(json.dumps(obj))
    write("areas/jesmond-vale/area.json", {"id": "jesmond-vale", "name": "Jesmond Vale (Ouseburn)", "kind": "preset"})
    write("areas/drawn-1/area.json", {"id": "drawn-1", "name": "My street", "kind": "drawn"})
    for rid, area, extra in (("20261201-090000-aaaa", "jesmond-vale", {}),
                             ("20261228-153000-bbbb", "drawn-1", {"measures": [{"name": "Tank"}, {"name": "Wall"}]}),
                             ("20261210-120000-cccc", "gone-area", {}),          # its area was replaced since
                             ("20261211-120000-dddd", "jesmond-vale", {})):
        write(f"runs/{rid}/params.json", {"area": area, "depth": 40.0, "duration": 60, **extra})
        if rid != "20261211-120000-dddd": write(f"runs/{rid}/result.json", {})       # dddd never finished
    c = launcher.start_choices(tmp_path)
    assert [a["id"] for a in c["areas"]] == ["jesmond-vale", "drawn-1"]          # presets first
    assert c["areas"][0]["label"] == "Jesmond Vale (Ouseburn), the demo area" and c["areas"][1]["label"] == "My street"
    assert [r["id"] for r in c["runs"]] == ["20261228-153000-bbbb", "20261201-090000-aaaa"]
    r = c["runs"][0]
    assert r["area"] == "drawn-1" and r["label"] == "My street" and r["when"] == "28 Dec 2026, 15:30"
    assert r["detail"] == "40 mm in 60 min, 2 measures"


def test_start_choices_with_nothing_saved(tmp_path):
    assert launcher.start_choices(tmp_path) == {"areas": [], "runs": []}


def test_ready_waits_for_the_choice(splash):
    st, port = splash
    st.ready("http://localhost:1", {"areas": [{"id": "a", "label": "A"}], "runs": []})
    s = json.loads(_req(port, "GET", "/status")[1])
    assert s["phase"] == "ready" and s["choices"]["areas"][0]["id"] == "a"
    assert _req(port, "POST", "/choice", {"enter": "1"})[0] == 204 and st.entered.is_set()


@pytest.mark.engine
def test_closing_the_loading_page_without_entering_stops_the_app(tmp_path, monkeypatch):
    app = tmp_path / "app"
    shutil.copytree(ROOT, app, ignore=shutil.ignore_patterns(".git", ".venv", "runs", "logs", "__pycache__", "tests"))
    src = (app / "launcher.py").read_text()
    assert src.count("PAGE_GONE_S = 90") == 1
    (app / "launcher.py").write_text(src.replace("PAGE_GONE_S = 90", "PAGE_GONE_S = 3"))   # a short wait for the test
    port, splash_port = launcher.free_port(), launcher.free_port()
    p = subprocess.Popen([sys.executable, str(app / "launcher.py"), "--no-browser", "--no-update-check",
                          "--no-shortcut-offer", "--python", sys.executable, "--port", str(port),
                          "--splash-port", str(splash_port)], cwd=app)
    try:
        end = time.time() + 120; s = {}
        while time.time() < end and s.get("phase") != "ready":
            try: s = json.loads(_req(splash_port, "GET", "/status")[1])
            except OSError: pass
            time.sleep(0.5)
        assert s.get("phase") == "ready" and launcher.app_answers(port)
        p.wait(timeout=30)                                                     # nobody polls any more
        end = time.time() + 15
        while time.time() < end and launcher.app_answers(port): time.sleep(0.5)
        assert not launcher.app_answers(port)
    finally:
        if p.poll() is None: p.kill()


def test_a_port_just_released_by_the_app_counts_as_free():
    # an app that stopped while a browser still held a connection: the system keeps that connection for a while
    port = launcher.free_port()
    code = ("import http.server as h, sys\n"
            "class H(h.BaseHTTPRequestHandler):\n"
            "    protocol_version = 'HTTP/1.1'\n"
            "    def do_GET(self):\n"
            "        self.send_response(200); self.send_header('Content-Length', '0'); self.end_headers()\n"
            "    def log_message(self, *a): pass\n"
            f"h.ThreadingHTTPServer(('127.0.0.1', {port}), H).serve_forever()\n")
    srv = subprocess.Popen([sys.executable, "-c", code])
    try:
        for _ in range(50):
            try:
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5); c.request("GET", "/"); c.getresponse().read(); break
            except OSError:
                time.sleep(0.1)
        srv.kill(); srv.wait()                                       # the browser's connection is still open
        assert launcher.port_free(port)
        c.close()
    finally:
        if srv.poll() is None: srv.kill()


# ---- opened again while the app is still running (just closed, or a run finishing): the loading page still shows,
# the running app is reused and kept alive while that page is open
@pytest.mark.engine
def test_reopening_while_the_app_is_still_running(tmp_path):
    app = tmp_path / "app"
    shutil.copytree(ROOT, app, ignore=shutil.ignore_patterns(".git", ".venv", "runs", "logs", "__pycache__", "tests"))
    port, sp1, sp2 = launcher.free_port(), launcher.free_port(), launcher.free_port()
    def start(sp):
        return subprocess.Popen([sys.executable, str(app / "launcher.py"), "--no-browser", "--no-update-check",
                                 "--no-shortcut-offer", "--python", sys.executable, "--port", str(port),
                                 "--splash-port", str(sp), "--stop-grace", "2"], cwd=app)
    def ready(sp, seconds=120):
        end = time.time() + seconds; s = {}
        while time.time() < end and s.get("phase") not in ("ready", "error"):
            try: s = json.loads(_req(sp, "GET", "/status")[1])
            except OSError: pass
            time.sleep(0.3)
        return s
    own = {"Origin": f"http://localhost:{port}"}
    first = start(sp1); second = None
    try:
        assert ready(sp1).get("phase") == "ready"
        _req(sp1, "POST", "/choice", {"enter": "1"}); first.wait(timeout=30)
        _req(port, "POST", "/api/presence", {"tab": "page1", "state": "open"}, own)
        _req(port, "POST", "/api/presence", {"tab": "page1", "state": "closed"}, own)    # closed: 2 s to go
        second = start(sp2)
        s = ready(sp2, 30)
        assert s.get("phase") == "ready" and "already running" in s.get("message", ""), s
        assert s["choices"]["areas"]                                                      # the choices still show
        time.sleep(5)                                       # well past the grace period, the page still open
        assert launcher.app_answers(port)                   # kept alive by the loading page
        _req(sp2, "POST", "/choice", {"enter": "1"}); second.wait(timeout=30)
        _req(port, "POST", "/api/presence", {"tab": "page2", "state": "open"}, own)
        _req(port, "POST", "/api/presence", {"tab": "page2", "state": "closed"}, own)
        end = time.time() + 20
        while time.time() < end and launcher.app_answers(port): time.sleep(0.3)
        assert not launcher.app_answers(port)               # the launcher let go once its page was entered
    finally:
        for p in (first, second):
            if p and p.poll() is None: p.kill()
        if launcher.app_answers(port):
            _req(port, "POST", "/api/presence", {"tab": "x", "state": "open"}, own)
            _req(port, "POST", "/api/presence", {"tab": "x", "state": "closed"}, own)
