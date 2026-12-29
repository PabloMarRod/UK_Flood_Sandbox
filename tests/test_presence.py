"""The app stops when its last browser tab has gone: closed (the page says so as it closes) or silent for too long
(a crashed browser). A reload is not a close, a running job is waited for, and nothing stops before a tab appears."""
from presence import Presence


def test_nothing_stops_before_a_tab_has_been_seen():
    p = Presence(grace=15, timeout=150)
    assert not p.should_stop(now=10_000, busy=False)


def test_closing_the_last_tab_stops_after_the_grace_period():
    p = Presence(grace=15, timeout=150)
    p.seen("a", now=0); p.closed("a", now=5)
    assert not p.should_stop(now=19, busy=False)
    assert p.should_stop(now=20, busy=False)


def test_a_reload_is_not_a_close():
    p = Presence(grace=15, timeout=150)
    p.seen("a", now=0); p.closed("a", now=5); p.seen("b", now=6)     # the reloaded page gets a new tab id
    assert not p.should_stop(now=100, busy=False)


def test_one_of_two_tabs_closing_keeps_the_app():
    p = Presence(grace=15, timeout=150)
    p.seen("a", now=0); p.seen("b", now=0); p.closed("a", now=1)
    assert not p.should_stop(now=60, busy=False)


def test_a_silent_tab_counts_as_gone():
    p = Presence(grace=15, timeout=150)
    p.seen("a", now=0)
    assert not p.should_stop(now=150, busy=False)
    assert p.should_stop(now=166, busy=False)                         # 150 s silent, then the grace period


def test_a_running_job_is_waited_for():
    p = Presence(grace=15, timeout=150)
    p.seen("a", now=0); p.closed("a", now=0)
    assert not p.should_stop(now=500, busy=True)
    assert p.should_stop(now=501, busy=False)                         # the job ended long after the grace period


def test_a_late_close_from_an_unknown_tab_does_not_count():
    p = Presence(grace=15, timeout=150)
    p.seen("a", now=0); p.closed("zzz", now=1)
    assert not p.should_stop(now=60, busy=False)


# ---- the server: pages report themselves, and the watcher stops the server once the last tab has gone
import http.client, json, threading
from http.server import ThreadingHTTPServer
import server


def _post(port, body, origin=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = {"Host": f"localhost:{port}", "Content-Type": "text/plain;charset=UTF-8"}      # what sendBeacon sends
    if origin: h["Origin"] = origin
    c.request("POST", "/api/presence", body=json.dumps(body), headers=h); r = c.getresponse(); r.read(); c.close()
    return r.status


def test_pages_report_open_and_closed_and_the_server_stops(monkeypatch):
    p = Presence(grace=0.3, timeout=150)
    monkeypatch.setattr(server, "PRESENCE", p)
    s = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler); port = s.server_address[1]
    t = threading.Thread(target=s.serve_forever, daemon=True); t.start()
    own = f"http://localhost:{port}"
    assert _post(port, {"tab": "a", "state": "open"}, own) == 204 and "a" in p.tabs
    assert _post(port, {"tab": "a", "state": "open"}, "https://evil.example") == 403
    assert _post(port, {"tab": "a", "state": "closed"}, own) == 204 and not p.tabs
    stopped = server.watch_presence(s, interval=0.05)                  # returns once it has stopped the server
    t.join(timeout=5)
    assert stopped and not t.is_alive()


def test_the_watcher_waits_for_a_running_job(monkeypatch):
    p = Presence(grace=0, timeout=150); p.seen("a", now=0); p.closed("a", now=0)
    monkeypatch.setattr(server, "PRESENCE", p)
    calls = []
    monkeypatch.setattr(server, "job_running", lambda: "run" if len(calls) < 3 else None)
    class Srv:
        def shutdown(self): calls.append("shutdown")
    clock = iter(range(1000))
    def tick():
        calls.append("tick"); return next(clock)
    assert server.watch_presence(Srv(), clock=tick, interval=0.001)
    assert calls.count("tick") >= 3 and calls[-1] == "shutdown"


def test_the_watcher_leaves_the_speed_test_alone_while_a_tab_is_open(monkeypatch):
    now = {"t": 0}
    class Proc:
        killed_at = None
        def poll(self): return None if self.killed_at is None else 0
        def kill(self): self.killed_at = now["t"]
        def wait(self, timeout=None): return 0
    proc = Proc()
    monkeypatch.setattr(server, "JOB", {"kind": "bench", "id": "_bench", "proc": proc})
    p = Presence(grace=0, timeout=150); p.seen("a", now=0)
    monkeypatch.setattr(server, "PRESENCE", p)
    class Srv:
        def shutdown(self): pass
    def clock():
        now["t"] += 1
        if now["t"] == 5: p.closed("a", now=5)                             # the tab closes at the fifth check
        return now["t"]
    assert server.watch_presence(Srv(), clock=clock, interval=0.001)
    assert proc.killed_at == 5             # left to run while the tab was open; stopped with the app, not left behind
