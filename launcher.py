"""UK Flood Sandbox launcher: opens a loading page at once, checks for a newer version, sets up the app's Python
environment when requirements.txt changes, starts the app and hands the page over to it.

Uses only Python's standard library, so it runs on any Python 3.8 or later, before any package is installed; it
finds a Python 3.10 to 3.13 (64-bit x64 on Windows) for the app's own environment in .venv. Everything it and the
app print goes to logs/; with --console it is shown in the terminal too.

  python launcher.py [--console] [--no-browser] [--no-update-check] [--python PATH] [--port N] [--splash-port N]
"""
import hashlib, json, os, re, shutil, subprocess, sys, tempfile, threading, time, urllib.request
import webbrowser, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO = "PabloMarRod/UK_Flood_Sandbox"
WINDOWS = os.name == "nt"
NO_WINDOW = 0x08000000 if WINDOWS else 0          # CREATE_NO_WINDOW: no console flashing up for child processes
KEEP = {".venv", ".git", "runs", "logs", "settings.json", "launcher.json"}   # the user's own: never replaced
PY_DOWNLOAD = "https://www.python.org/downloads/"
PAGE_GONE_S = 90                  # the loading page counts as closed after this long without polling


# ---------------------------------------------------------------------------------------------------- versions
def read_version(root=ROOT):
    try:
        m = re.search(r'^version:\s*"?([^"\s#]+)"?', (Path(root) / "CITATION.cff").read_text(), re.M)
        return m.group(1) if m else None
    except OSError:
        return None


def version_tuple(v):
    m = re.fullmatch(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", (v or "").strip())
    return tuple(int(x or 0) for x in m.groups()) if m else None


def is_newer(latest, current):
    a, b = version_tuple(latest), version_tuple(current)
    return bool(a and b and a > b)


def _fetch(url, timeout):
    req = urllib.request.Request(url, headers={"User-Agent": f"UKFloodSandbox launcher (https://github.com/{REPO})",
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def latest_release(fetch=None, timeout=3):
    """The newest published GitHub Release, or None (offline, no release yet, anything unexpected)."""
    try:
        url = os.environ.get("UKFS_RELEASES_API", f"https://api.github.com/repos/{REPO}/releases/latest")   # tests
        d = json.loads((fetch or _fetch)(url, timeout))
        tag = d["tag_name"]
        return {"version": tag.lstrip("v"), "tag": tag, "zip_url": d["zipball_url"], "page": d.get("html_url", "")}
    except Exception:
        return None


# ---------------------------------------------------------------------------------------------------- updates
def apply_zip(zip_path, root=ROOT):
    """Copy a release zip (GitHub's: one top folder) over the app, leaving the user's own files (KEEP) alone.
    Drawn areas aren't in a release, so they stay; preset areas are replaced. Returns the paths written."""
    root = Path(root); written = []
    with zipfile.ZipFile(zip_path) as z:
        members = [m for m in z.infolist() if not m.is_dir()]
        for m in members:
            parts = Path(m.filename).parts
            if m.filename.startswith(("/", "\\")) or ".." in parts or len(parts) < 2 or ":" in parts[0]:
                raise ValueError(f"unsafe path in the update: {m.filename}")
        for m in members:
            rel = Path(*Path(m.filename).parts[1:])
            if rel.parts[0] in KEEP:
                continue
            dest = root / rel; dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(m) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
            if m.external_attr >> 16 & 0o111:                  # keep scripts executable on macOS and Linux
                dest.chmod(dest.stat().st_mode | 0o755)
            written.append(rel.as_posix())
    return written


def git_update(root=ROOT):
    """Fast-forward a git clone. Refuses (leaving everything as it is) if there are local edits."""
    def git(*a):
        return subprocess.run(["git", *a], cwd=root, capture_output=True, text=True, creationflags=NO_WINDOW)
    try:
        if git("status", "--porcelain", "--untracked-files=no").stdout.strip():
            return False, "This copy has local edits, so it was not updated. Commit or undo them, then update."
        r = git("pull", "--ff-only")
        return (True, "Updated.") if r.returncode == 0 else (False, (r.stderr or r.stdout).strip()[-300:])
    except OSError as e:
        return False, f"git could not run: {e}"


def download(url, dest, progress=None, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": f"UKFloodSandbox launcher (https://github.com/{REPO})"})
    with urllib.request.urlopen(req, timeout=timeout) as r, open(dest, "wb") as out:
        got = 0
        while True:
            b = r.read(1 << 20)
            if not b: break
            out.write(b); got += len(b)
            if progress: progress(got)


# ---------------------------------------------------------------------------------------------------- packages
def _req_hash(root):
    return hashlib.sha256((Path(root) / "requirements.txt").read_bytes()).hexdigest()


def needs_install(root=ROOT):
    venv = Path(root) / ".venv"; mark = venv / "requirements.sha256"
    if not venv.exists():
        return True
    if not mark.exists() and (venv / "installed-v9.ok").exists():     # set up by the old start scripts
        mark.write_text(_req_hash(root))
    return not mark.exists() or mark.read_text().strip() != _req_hash(root)


def mark_installed(root=ROOT):
    (Path(root) / ".venv" / "requirements.sha256").write_text(_req_hash(root))


def venv_python(root=ROOT):
    return Path(root) / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")


# ---------------------------------------------------------------------------------------------------- Python
def python_ok(version, bits, machine, windows=WINDOWS):
    """openswmm ships for Python 3.10 to 3.13; on Windows the mapping libraries need 64-bit x64 Python."""
    if not (3, 10) <= tuple(version)[:2] <= (3, 13) or bits != 64:
        return False
    return machine.upper() == "AMD64" if windows else True


PROBE = "import sys, struct, platform; print(sys.version_info[0], sys.version_info[1], struct.calcsize('P') * 8, platform.machine())"


def probe(cmd):
    try:
        r = subprocess.run([*cmd, "-c", PROBE], capture_output=True, text=True, timeout=20, creationflags=NO_WINDOW)
        a, b, bits, machine = r.stdout.split()
        return (int(a), int(b)), int(bits), machine
    except Exception:
        return None


def python_candidates():
    here = [sys.executable] if not WINDOWS else [str(Path(sys.executable).with_name("python.exe"))]
    if WINDOWS:
        return [here] + [["py", f"-{v}-64"] for v in ("3.13", "3.12", "3.11", "3.10")] + \
               [["py", f"-{v}"] for v in ("3.13", "3.12", "3.11", "3.10")]
    dirs = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"] + \
           [f"/Library/Frameworks/Python.framework/Versions/{v}/bin" for v in ("3.13", "3.12", "3.11", "3.10")]
    found = [here]
    for v in ("3.13", "3.12", "3.11", "3.10"):
        found += [[p] for p in [shutil.which(f"python{v}")] + [f"{d}/python{v}" for d in dirs] if p and Path(p).exists()]
    return found


def find_python(candidates=None):
    for cmd in candidates if candidates is not None else python_candidates():
        info = probe(cmd)
        if info and python_ok(*info):
            return cmd
    return None


def no_python_message(infos, windows=WINDOWS):
    """What to tell someone with no suitable Python; infos are probe() results for the Pythons that were found."""
    base = "UK Flood Sandbox needs Python 3.10 to 3.13" + (", 64-bit x64" if windows else "") + "."
    wrong = [i for i in infos if i and (3, 10) <= tuple(i[0]) <= (3, 13) and not python_ok(*i, windows=windows)]
    if wrong:
        (a, b), bits, machine = wrong[0]
        return (f"{base} Found Python {a}.{b} ({bits}-bit, {machine}), which can't install the mapping libraries. "
                f"Install the 64-bit x64 Python 3.13 from {PY_DOWNLOAD} (on Windows on ARM too: it runs under "
                "emulation), then start again.")
    return f"{base} Install Python 3.13 from {PY_DOWNLOAD} and start again (it can sit alongside other versions)."


# ---------------------------------------------------------------------------------------------------- shortcuts
def linux_menu_entry(home=None, python=sys.executable, root=ROOT):
    d = Path(home or Path.home()) / ".local/share/applications"; d.mkdir(parents=True, exist_ok=True)
    f = d / "uk-flood-sandbox.desktop"
    f.write_text("[Desktop Entry]\nType=Application\nName=UK Flood Sandbox\nComment=Flood simulation for UK places\n"
                 f'Exec="{python}" "{root}/launcher.py"\nPath={root}\nIcon={root}/static/icon.png\n'
                 "Terminal=false\nCategories=Science;Education;\n")
    return f


def windows_shortcut_script(pythonw, root=ROOT):
    q = lambda s: "'" + str(s).replace("'", "''") + "'"                  # a PowerShell single-quoted string
    return ("$w = New-Object -ComObject WScript.Shell\n"
            "foreach ($d in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {\n"
            "  $s = $w.CreateShortcut((Join-Path $d 'UK Flood Sandbox.lnk'))\n"
            f"  $s.TargetPath = {q(pythonw)}\n"
            f"  $s.Arguments = {q(chr(34) + str(Path(root) / 'launcher.py') + chr(34))}\n"
            f"  $s.WorkingDirectory = {q(root)}\n"
            f"  $s.IconLocation = {q(Path(root) / 'static' / 'icon.ico')}\n"
            "  $s.Description = 'UK Flood Sandbox'\n  $s.Save()\n}\n")


def add_shortcut():
    if WINDOWS:
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                        windows_shortcut_script(pythonw if pythonw.exists() else sys.executable)],
                       check=True, capture_output=True, creationflags=NO_WINDOW, timeout=60)
    else:
        linux_menu_entry()


def _state(update=None):
    f = ROOT / "launcher.json"
    try: s = json.loads(f.read_text())
    except (OSError, ValueError): s = {}
    if update: s.update(update); f.write_text(json.dumps(s))
    return s


def start_choices(root=ROOT, max_runs=8):
    """What the loading page offers to open: the areas (presets first) and the most recent finished runs whose area
    is still there (only one drawn area is kept, so older runs may belong to one that has gone)."""
    areas = []
    for f in sorted(Path(root).glob("areas/*/area.json")):
        try: a = json.loads(f.read_text())
        except (OSError, ValueError): continue
        preset = a.get("kind") == "preset"
        areas.append({"id": a.get("id", f.parent.name), "preset": preset,
                      "label": a.get("name", f.parent.name) + (", the demo area" if preset else "")})
    areas.sort(key=lambda a: not a["preset"])
    names = {a["id"]: a["label"].replace(", the demo area", "") for a in areas}
    runs = []
    for f in sorted(Path(root).glob("runs/*/result.json"), key=lambda f: f.parent.name, reverse=True):
        try: q = json.loads((f.parent / "params.json").read_text())
        except (OSError, ValueError): continue
        if q.get("area") not in names: continue
        rid = f.parent.name
        try: when = time.strftime("%d %b %Y, %H:%M", time.strptime(rid[:15], "%Y%m%d-%H%M%S")).lstrip("0")
        except ValueError: when = ""
        m = len(q.get("measures") or [])
        num = lambda v: f"{v:g}" if isinstance(v, (int, float)) else str(v)       # 35.0 -> 35
        detail = f"{num(q.get('depth'))} mm in {num(q.get('duration'))} min" + (f", {m} measure{'s' if m != 1 else ''}" if m else "")
        own = " ".join(str(q.get("name") or "").split())
        runs.append({"id": rid, "area": q["area"], "label": own or names[q["area"]], "when": when,
                     "detail": f"{names[q['area']]} · {detail}" if own else detail})
        if len(runs) >= max_runs: break
    return {"areas": areas, "runs": runs}


# ---------------------------------------------------------------------------------------------------- loading page
STEPS = [("update", "Checking for updates"), ("setup", "Setting up packages"), ("engine", "Starting the engine"),
         ("layers", "Preparing map layers"), ("ready", "Opening the sandbox")]


class Status:
    """What the loading page shows. Steps run in order; the page polls /status."""
    def __init__(self, version=None):
        self.lock = threading.Lock(); self.answer = threading.Event()
        self.d = {"version": version, "phase": "running", "steps": [{"id": i, "label": t, "state": "pending"}
                  for i, t in STEPS], "detail": "", "progress": 0.0, "update": None, "message": "",
                  "offer_shortcut": False, "error": None, "log_tail": "", "log_path": "", "app_url": None,
                  "platform": "windows" if WINDOWS else ("mac" if sys.platform == "darwin" else "linux")}
        self.choice = {}; self.entered = threading.Event()
        self.last_poll = time.time()

    def _set_states(self, sid, state):
        ids = [s["id"] for s in self.d["steps"]]; k = ids.index(sid)
        for j, s in enumerate(self.d["steps"]):
            if j < k and s["state"] in ("pending", "active"): s["state"] = "done"
        self.d["steps"][k]["state"] = state
        self.d["progress"] = round(sum(s["state"] in ("done", "skipped") for s in self.d["steps"]) / len(ids), 3)

    def step(self, sid, detail=""):
        with self.lock: self._set_states(sid, "active"); self.d["detail"] = detail

    def detail(self, text):
        with self.lock: self.d["detail"] = text

    def skip(self, sid):
        with self.lock: self._set_states(sid, "skipped")

    def note(self, message):
        with self.lock: self.d["message"] = message

    def ask_update(self, info):
        with self.lock:
            self.d["phase"] = "ask_update"; self.d["update"] = info; self.answer.clear()
        self.answer.wait()
        with self.lock:
            self.d["phase"] = "running"
            return self.choice.get("update", "later")

    def choose(self, body):
        with self.lock: self.choice.update(body)
        if "enter" in body: self.entered.set()
        if "update" in body: self.answer.set()
        if body.get("shortcut") in ("add", "no"):
            threading.Thread(target=self._shortcut, args=(body["shortcut"],), daemon=True).start()

    def _shortcut(self, what):
        _state({"shortcut_asked": True})
        with self.lock: self.d["offer_shortcut"] = False
        if what == "add":
            try:
                add_shortcut(); self.note("Shortcut added.")
            except Exception as e:
                self.note(f"The shortcut could not be added ({e}).")

    def fail(self, message, log_path):
        try: tail = "\n".join(Path(log_path).read_text(errors="replace").splitlines()[-40:])
        except OSError: tail = ""
        with self.lock:
            self.d.update(phase="error", error=message, log_tail=tail, log_path=str(log_path))

    def ready(self, url, choices=None):
        with self.lock:
            self._set_states("ready", "done"); self.last_poll = time.time()
            self.d.update(phase="ready", app_url=url, progress=1.0, choices=choices or {"areas": [], "runs": []})

    def as_dict(self):
        with self.lock:
            self.last_poll = time.time()
            return json.loads(json.dumps(self.d))


def start_splash(status, port):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def _ok(self):
            p = self.server.server_address[1]
            hosts = {f"localhost:{p}", f"127.0.0.1:{p}", f"[::1]:{p}"}
            origin = self.headers.get("Origin")
            return (self.headers.get("Host") or "").lower() in hosts and \
                (origin is None or origin.lower() in {f"http://{h}" for h in hosts})

        def _send(self, code, data=b"", ctype="application/json"):
            self.send_response(code); self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store"); self.send_header("Content-Length", str(len(data)))
            self.end_headers(); self.wfile.write(data)

        def do_GET(self):
            if not self._ok(): return self._send(403)
            p = self.path.split("?")[0]
            if p == "/": return self._send(200, (ROOT / "static" / "loading.html").read_bytes(), "text/html; charset=utf-8")
            if p == "/icon.png": return self._send(200, (ROOT / "static" / "icon.png").read_bytes(), "image/png")
            if p == "/status": return self._send(200, json.dumps(status.as_dict()).encode())
            self._send(404)

        def do_POST(self):
            if not self._ok(): return self._send(403)
            if self.path != "/choice": return self._send(404)
            try:
                body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 10_000)) or b"{}")
            except ValueError:
                return self._send(400)
            status.choose({k: str(v) for k, v in body.items() if k in ("update", "shortcut", "enter")})
            self._send(204)

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); return s.getsockname()[1]


def app_answers(port, timeout=1.0):
    import http.client
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        c.request("GET", "/api/areas", headers={"Host": f"localhost:{port}"}); r = c.getresponse(); r.read(); c.close()
        return r.status == 200
    except OSError:
        return False


def hold_app(port, tab, state="open"):
    """Tell the running app that a page has it open (here the loading page, through the launcher), or no longer, so
    it doesn't stop while that page is up. False if the app didn't answer (it may have just stopped)."""
    import http.client
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        c.request("POST", "/api/presence", body=json.dumps({"tab": tab, "state": state}),
                  headers={"Host": f"localhost:{port}", "Content-Type": "application/json"})
        r = c.getresponse(); r.read(); c.close()
        return True
    except OSError:
        return False


def port_free(port):
    """Whether the app could listen on the port. Like the app's server, this ignores a connection the system still
    holds for a moment after the app stopped (TIME_WAIT), so the sandbox can start again straight away."""
    import socket
    with socket.socket() as s:
        if not WINDOWS: s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # on Windows it would mean "steal"
        try: s.bind(("127.0.0.1", port)); return True
        except OSError: return False


# ---------------------------------------------------------------------------------------------------- the start
class Log:
    def __init__(self, path, console):
        path.parent.mkdir(exist_ok=True)
        if path.exists(): path.replace(path.with_suffix(".prev.log"))
        self.path, self.console = path, console; self.f = open(path, "a", encoding="utf-8")

    def __call__(self, *msg):
        line = time.strftime("%H:%M:%S ") + " ".join(str(m) for m in msg)
        self.f.write(line + "\n"); self.f.flush()
        if self.console: print(line, flush=True)


def _arg(name, default=None):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv[:-1] else default


def install(log, status, py_cmd):
    """Make .venv with a suitable Python if needed, then install requirements.txt into it."""
    vp = venv_python()
    if vp.exists() and not (probe([str(vp)]) and python_ok(*probe([str(vp)]))):
        log("Removing a .venv made with an unsuitable Python"); shutil.rmtree(ROOT / ".venv")
    if not vp.exists():
        status.detail("Creating the Python environment")
        r = subprocess.run([*py_cmd, "-m", "venv", str(ROOT / ".venv")], capture_output=True, text=True,
                           creationflags=NO_WINDOW)
        log(r.stdout, r.stderr)
        if r.returncode: raise RuntimeError("The Python environment could not be created.")
    total = sum(1 for l in (ROOT / "requirements.txt").read_text().splitlines() if l.strip() and not l.startswith("#"))
    for args, what in (([], "Updating pip"),
                       (["-r", str(ROOT / "requirements.txt")] + (["--only-binary=rasterio,pyogrio"] if WINDOWS else []),
                        "Installing packages")):
        status.detail(what)
        cmd = [str(vp), "-m", "pip", "install", "--progress-bar", "off", *(args or ["--upgrade", "pip"])]
        log("$", " ".join(cmd))
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, creationflags=NO_WINDOW)
        n = 0
        for line in p.stdout:
            log(line.rstrip())
            if args and line.startswith("Collecting "):
                n += 1; status.detail(f"Installing packages ({min(n, total)} of {total} and their dependencies)")
        if p.wait():
            raise RuntimeError("Installing the packages failed. On Windows this usually means the Python is not "
                               "64-bit x64; see the log for the details.")
    mark_installed()


def update(log, status, info):
    status.detail(f"Updating to version {info['version']}")
    if (ROOT / ".git").exists() and shutil.which("git"):
        ok, msg = git_update(ROOT); log("git:", msg)
        return ok, msg
    with tempfile.TemporaryDirectory() as tmp:
        z = Path(tmp) / "update.zip"
        download(info["zip_url"], z, lambda got: status.detail(f"Downloading version {info['version']} "
                                                               f"({got / 1e6:.0f} MB)"))
        written = apply_zip(z, ROOT); log(f"Updated {len(written)} files from the release zip")
    return True, "Updated."


def restart(splash):
    """Run the (possibly new) launcher again on the same loading page, then leave."""
    port = splash.server_address[1]; splash.shutdown(); splash.server_close()
    args = [a for a in sys.argv[1:] if a not in ("--after-update",)]
    if "--splash-port" in args:
        i = args.index("--splash-port"); del args[i:i + 2]
    subprocess.Popen([sys.executable, str(ROOT / "launcher.py"), *args, "--no-browser", "--after-update",
                      "--splash-port", str(port)], cwd=ROOT, creationflags=NO_WINDOW,
                     start_new_session=not WINDOWS)
    sys.exit(0)


def main():
    console = "--console" in sys.argv
    app_port = int(_arg("--port", 8765))
    log = Log(ROOT / "logs" / "launcher.log", console)
    version = read_version()
    log(f"UK Flood Sandbox {version} launcher, Python {sys.version.split()[0]} at {sys.executable}")
    app_url = f"http://localhost:{app_port}"

    # Still running (its tab just closed, or a run finishing)? Reuse it, and hold it open while the loading page is up.
    tab = f"launcher-{os.getpid()}"
    reuse = app_answers(app_port) and hold_app(app_port, tab)
    status = Status(version)
    sp = int(_arg("--splash-port", 0))
    splash = start_splash(status, sp if sp else (app_port + 1 if port_free(app_port + 1) else 0))
    splash_url = f"http://localhost:{splash.server_address[1]}"
    log("Loading page at", splash_url)
    if "--no-browser" not in sys.argv:
        webbrowser.open(splash_url)
    if console: print(f"Loading page: {splash_url}", flush=True)
    status.d["offer_shortcut"] = sys.platform != "darwin" and not _state().get("shortcut_asked") \
        and "--no-shortcut-offer" not in sys.argv

    if reuse:
        log("Already running: reusing it")
        status.note("UK Flood Sandbox was already running, so it opens straight away.")
        for sid in ("update", "setup", "engine", "layers"): status.skip(sid)
        status.ready(app_url, start_choices())
        def keep():                                              # the app's own pages say this every 30 s too
            while not status.entered.wait(20): hold_app(app_port, tab)
        threading.Thread(target=keep, daemon=True).start()
        while not status.entered.wait(timeout=2):
            if time.time() - status.last_poll > PAGE_GONE_S:
                log("The loading page closed before entering"); break
        hold_app(app_port, tab, "closed")                        # the app's page takes over (or it stops)
        time.sleep(0.5); splash.shutdown()
        return

    try:
        # 1. a newer version?
        status.step("update")
        if "--no-update-check" in sys.argv or "--after-update" in sys.argv:
            if "--after-update" in sys.argv: status.note(f"Updated to version {version}.")
            status.skip("update")
        else:
            info = latest_release(); log("Latest release:", info)
            if info and is_newer(info["version"], version):
                if status.ask_update(info) == "now":
                    ok, msg = update(log, status, info)
                    if ok: restart(splash)
                    status.note(f"The update did not complete: {msg} Starting version {version}.")

        # 2. the app's Python environment
        status.step("setup")
        override = _arg("--python")
        if override:
            py = override; status.skip("setup")
        else:
            if needs_install():
                py_cmd = find_python()
                if not py_cmd:
                    raise RuntimeError(no_python_message([probe(c) for c in python_candidates()]))
                log("Setting up with", " ".join(py_cmd)); install(log, status, py_cmd)
            else:
                status.skip("setup")
            py = str(venv_python())

        # 3. the app itself, in the background, logging to logs/server.log
        status.step("engine", "Loading the simulation engine and data")
        for _ in range(20):                                      # an app that is just stopping frees it soon
            if port_free(app_port): break
            time.sleep(0.5)
        if not port_free(app_port):
            raise RuntimeError(f"Another program is using port {app_port}, so the sandbox cannot start.")
        slog = ROOT / "logs" / "server.log"
        if slog.exists(): slog.replace(slog.with_suffix(".prev.log"))
        out = open(slog, "w", encoding="utf-8")
        cmd = [py, "-u", str(ROOT / "server.py"), "--no-browser", "--stop-when-closed", "--port", str(app_port)]
        if _arg("--stop-grace"): cmd += ["--stop-grace", _arg("--stop-grace")]
        log("$", " ".join(cmd))
        child = subprocess.Popen(cmd, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT, creationflags=NO_WINDOW,
                                 start_new_session=not WINDOWS)
        seen = 0
        while not app_answers(app_port, timeout=0.5):
            if child.poll() is not None:
                log(slog.read_text(errors="replace")); raise RuntimeError("The sandbox stopped while starting.")
            text = slog.read_text(errors="replace")
            if "Preparing map layers" in text and not seen:
                seen = 1; status.step("layers", "Drawing the map layers (only on the first start)")
            time.sleep(0.4)
        log("App answering at", app_url)
        status.ready(app_url, start_choices())
        while not status.entered.wait(timeout=2):                # the person picks where to start and enters
            if time.time() - status.last_poll > PAGE_GONE_S:              # the loading page was closed without entering
                log("The loading page closed before entering: stopping the sandbox"); child.terminate(); break
        time.sleep(0.5)
    except SystemExit:
        raise
    except Exception as e:
        log("Error:", repr(e)); status.fail(str(e) if isinstance(e, RuntimeError) else
                                            f"Something went wrong: {e}", log.path)
        if console: print(f"\n{status.d['error']}\nLog: {log.path}", flush=True)
        threading.Event().wait(600)                              # keep the page up for ten minutes to show the error
    finally:
        if status.d["phase"] != "error": splash.shutdown()


if __name__ == "__main__":
    main()
