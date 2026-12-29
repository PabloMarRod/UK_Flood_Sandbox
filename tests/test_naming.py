"""Areas and scenarios get names people recognise: a new area must be named, and the app suggests the place it covers
(from OpenStreetMap's reverse lookup); scenarios are numbered per area (Scenario 001, 002 ...) unless named, and the
name is saved with the run and shown wherever runs are listed."""
import json
import pytest
import areas, core, places, server, launcher


# ---- the place name suggested for a new area
@pytest.mark.parametrize("address,name", [
    ({"suburb": "Sandyford", "town": "Gateshead", "city": "Newcastle upon Tyne", "county": "Tyne and Wear"},
     "Sandyford, Newcastle upon Tyne"),
    ({"town": "Yarm", "county": "Stockton-on-Tees"}, "Yarm, Stockton-on-Tees"),
    ({"village": "Kirklevington", "county": "Stockton-on-Tees"}, "Kirklevington, Stockton-on-Tees"),
    ({"neighbourhood": "Ouseburn", "suburb": "Byker", "city": "Newcastle upon Tyne"}, "Ouseburn, Newcastle upon Tyne"),
    ({"city": "York", "county": "York"}, "York"),
    ({"county": "Highland"}, "Highland"),
    ({}, None),
])
def test_name_from_an_address(address, name):
    assert places.name_from_address(address) == name


def test_suggested_name_from_the_reverse_lookup():
    seen = {}
    def fetch(url, params, timeout):
        seen.update(url=url, params=params, timeout=timeout)
        return {"address": {"suburb": "Heaton", "city": "Newcastle upon Tyne"}}
    assert places.suggest_name(54.98, -1.58, fetch=fetch) == "Heaton, Newcastle upon Tyne"
    assert seen["url"].startswith("https://nominatim.openstreetmap.org/reverse") and seen["timeout"] <= 10
    assert seen["params"]["lat"] == 54.98 and seen["params"]["lon"] == -1.58 and seen["params"]["format"] == "jsonv2"


def test_no_suggestion_when_offline():
    def fetch(url, params, timeout): raise OSError("offline")
    assert places.suggest_name(54.98, -1.58, fetch=fetch) is None


def test_a_new_area_needs_a_name():
    poly = [[54.985, -1.60], [54.985, -1.59], [54.98, -1.59], [54.98, -1.60]]
    with pytest.raises(ValueError, match="name"):
        areas.new_area("   ", poly, 5)
    assert areas.new_area("Heaton", poly, 5)["name"] == "Heaton"


# ---- scenario names
def test_scenarios_are_numbered_per_area(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "RUNS", tmp_path)
    assert server.scenario_name("a", "") == "Scenario 001"
    for rid, area, name in (("1", "a", "Scenario 001"), ("2", "a", "Scenario 007"), ("3", "a", "With the tank"),
                            ("4", "b", "Scenario 020"), ("5", "a", None)):
        (tmp_path / rid).mkdir(); (tmp_path / rid / "params.json").write_text(json.dumps({"area": area, "name": name}))
    assert server.scenario_name("a", "") == "Scenario 008"
    assert server.scenario_name("b", "  ") == "Scenario 021"
    assert server.scenario_name("a", "  Baseline ") == "Baseline"                 # a name given is kept


def test_the_name_goes_through_the_checks():
    A = areas.load("jesmond-vale")
    q, _ = core.validate(A, {"depth": 30, "duration": 30, "sim": 1, "profile": "centre", "name": "  Wall along the burn  "})
    assert q["name"] == "Wall along the burn"
    q, _ = core.validate(A, {"depth": 30, "duration": 30, "sim": 1, "profile": "centre", "name": "x" * 300})
    assert len(q["name"]) == 80
    q, _ = core.validate(A, {"depth": 30, "duration": 30, "sim": 1, "profile": "centre"})
    assert q["name"] == ""


def test_runs_list_their_names(tmp_path):
    def write(rel, obj):
        f = tmp_path / rel; f.parent.mkdir(parents=True, exist_ok=True); f.write_text(json.dumps(obj))
    write("areas/jesmond-vale/area.json", {"id": "jesmond-vale", "name": "Jesmond Vale (Ouseburn)", "kind": "preset"})
    write("runs/20261229-100000-aaaa/params.json", {"area": "jesmond-vale", "depth": 35, "duration": 30, "name": "Scenario 002"})
    write("runs/20261229-100000-aaaa/result.json", {})
    write("runs/20261228-100000-bbbb/params.json", {"area": "jesmond-vale", "depth": 35, "duration": 30})
    write("runs/20261228-100000-bbbb/result.json", {})
    named, old = launcher.start_choices(tmp_path)["runs"]
    assert named["label"] == "Scenario 002" and named["detail"] == "Jesmond Vale (Ouseburn) · 35 mm in 30 min"
    assert old["label"] == "Jesmond Vale (Ouseburn)" and old["detail"] == "35 mm in 30 min"   # older runs as before


# ---- the page asks the server for both suggestions
def test_the_server_offers_both_names(tmp_path, monkeypatch):
    import http.client, threading
    from http.server import ThreadingHTTPServer
    server.areas, server.core = areas, core
    monkeypatch.setattr(server, "RUNS", tmp_path)
    monkeypatch.setattr(places, "suggest_name", lambda lat, lon: f"Place at {lat:.2f}, {lon:.2f}")
    s = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler); port = s.server_address[1]
    threading.Thread(target=s.serve_forever, daemon=True).start()
    def get(path):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("GET", path, headers={"Host": f"localhost:{port}"}); r = c.getresponse(); d = r.read(); c.close()
        return r.status, json.loads(d)
    try:
        assert get("/api/placename?lat=54.98&lon=-1.58") == (200, {"name": "Place at 54.98, -1.58"})
        assert get("/api/placename?lat=x")[0] == 400
        assert get("/api/scenario_name/jesmond-vale") == (200, {"name": "Scenario 001"})
    finally:
        s.shutdown()
