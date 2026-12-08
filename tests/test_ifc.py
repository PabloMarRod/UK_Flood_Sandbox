"""IFC buildings: reading, placing, checks, the mesh override and the building report."""
import json, shutil
from pathlib import Path
import pytest
import areas, core, ifcbuilding as ib, sewer
from ifc_samples import make_house, SITE


@pytest.fixture(scope="module")
def A():
    return areas.load("jesmond-vale")


@pytest.fixture(scope="module")
def G(A):
    return sewer.Ground(A)


def test_georeferenced_model_lands_in_place(A, G, tmp_path):
    f = make_house(tmp_path / "h.ifc", **SITE)
    r = ib.check(f, A, G)
    assert r["status"] == "ok", r["issues"]
    b = r["building"]
    assert abs(b["area"] - 216) < 3 and abs(b["ffl"] - (SITE["ground"] + 0.15)) < 0.01
    assert [d["name"] for d in b["doors"] if d["kind"] == "external"] == ["Front door", "Back door"]
    assert {d["name"]: d["spaces"] for d in b["doors"] if d["kind"] == "internal"} == {"Living to hall": ["G01", "G03"], "Hall to kitchen": ["G02", "G03"]}
    assert all(abs(d["sill"] - b["ffl"]) < 0.01 for d in b["doors"]) and b["interior"]["mode"] == "spaces"
    assert {w["name"]: w["spaces"] for w in b["windows"]} == {"Living room window": ["G01"], "Kitchen window": ["G02"]}
    assert {s["use"] for s in b["spaces"]} == {"Living room", "Kitchen", "Hall", "Bedroom"} and len(b["replaces"]) == 1
    assert abs(b["rot"] - SITE["rot"]) < 0.5


def test_millimetre_model_is_converted(A, G, tmp_path):
    r = ib.check(make_house(tmp_path / "mm.ifc", unit="MILLIMETERS", **SITE), A, G)
    assert r["status"] == "ok" and "W_UNITS" in {i["code"] for i in r["issues"]}
    assert abs(r["building"]["area"] - 216) < 3 and abs(r["building"]["ffl"] - (SITE["ground"] + 0.15)) < 0.01


def test_millimetre_model_with_scale_left_at_1(A, G, tmp_path, monkeypatch):
    import ifcopenshell
    f = make_house(tmp_path / "mm.ifc", unit="MILLIMETERS", **SITE)
    m = ifcopenshell.open(str(f)); m.by_type("IfcMapConversion")[0].Scale = 1.0; m.write(str(f))
    r = ib.check(f, A, G)
    assert r["status"] == "ok" and "W_GEOREF_SCALE" in {i["code"] for i in r["issues"]} and abs(r["building"]["area"] - 216) < 3


def test_local_model_needs_placement_then_a_level_repair(A, G, tmp_path):
    f = make_house(tmp_path / "loc.ifc", georef=False)
    assert ib.check(f, A, G)["status"] == "needs_placement"
    pl = dict(E=SITE["E"], N=SITE["N"], rot=SITE["rot"])
    r = ib.check(f, A, G, placement=pl)
    assert r["status"] == "needs_fixes" and "F_LEVELS" in {i["code"] for i in r["issues"]}
    r = ib.check(f, A, G, placement=pl, accepted=["F_LEVELS"])
    assert r["status"] == "ok" and abs(r["building"]["ffl"] - (r["building"]["ground_min"] + 0.15)) < 0.01
    r = ib.check(f, A, G, placement=pl, ffl_user=21.0)                  # or the user types the level
    assert r["status"] == "ok" and r["building"]["ffl"] == 21.0 and all(d["sill"] == 21.0 for d in r["building"]["doors"])


@pytest.mark.parametrize("case,code", [("outside", "E_OUTSIDE"), ("empty", "E_NO_GEOMETRY"), ("notifc", "E_READ")])
def test_blocking_problems(A, G, tmp_path, case, code):
    if case == "outside": f = make_house(tmp_path / "o.ifc", **dict(SITE, E=SITE["E"] + 20000))
    elif case == "empty": f = make_house(tmp_path / "e.ifc", empty=True)
    else: f = tmp_path / "x.ifc"; f.write_text("not an ifc file")
    r = ib.check(f, A, G)
    assert r["status"] == "blocked" and code in {i["code"] for i in r["issues"]}


def _area_copy(A, tmp_path):
    d = tmp_path / "area"; shutil.copytree(A["dir"], d, ignore=shutil.ignore_patterns("ifc*", "sewer*", "data"))
    (d / "data").mkdir(); shutil.copy(Path(A["dir"]) / "data" / "osm.json", d / "data" / "osm.json")
    shutil.copy(Path(A["dir"]) / "data" / "dtm.tif", d / "data" / "dtm.tif")
    return dict(A, dir=str(d))


def test_saved_building_replaces_the_mapped_one_in_the_mesh(A, G, tmp_path):
    A2 = _area_copy(A, tmp_path)
    f = make_house(tmp_path / "h.ifc", **SITE)
    bid = ib.save(A2, f, ib.check(f, A2, G), "Test house")
    areas.build_mesh(A2)
    meta = json.loads((Path(A2["dir"]) / "cache" / "bld_meta.json").read_text())
    assert [b["ifc"] for b in meta if b.get("ifc")] == [bid]
    assert len(meta) == len(json.loads((Path(A["dir"]) / "cache" / "bld_meta.json").read_text()))   # one in, one out
    assert ib.geometry(A2, bid) and ib.load_all(A2)[0]["name"] == "Test house"
    ib.remove(A2, bid); areas.build_mesh(A2)
    assert not any(b.get("ifc") for b in json.loads((Path(A2["dir"]) / "cache" / "bld_meta.json").read_text()))


@pytest.mark.engine
def test_building_report_on_a_run(A, G, tmp_path, monkeypatch):
    A2 = _area_copy(A, tmp_path)
    f = make_house(tmp_path / "h.ifc", **SITE)
    bid = ib.save(A2, f, ib.check(f, A2, G), "Test house"); areas.build_mesh(A2)
    q, _ = core.validate(A2, dict(depth=60, duration=30, sim=0.75))
    run = tmp_path / "run"; run.mkdir(); monkeypatch.chdir(run)
    forcing = core.write_inp(A2, q, run / "model.inp", "model.h5")
    assert json.loads((run / "ifc_buildings.json").read_text()) == [bid]
    import openswmm.engine as eng
    eng.run_with_callback(str(run / "model.inp"), str(run / "model.rpt"), str(run / "model.out"), lambda frac: None)
    core.postprocess(A2, str(run / "model.h5"), q, forcing, 1.0)
    r = ib.report(A2, run, bid)
    assert "error" not in r, r
    assert len(r["doors"]) == 2 and len(r["times_min"]) == len(r["doors"][0]["series"])
    assert all(d["margin"] is None or abs(d["margin"]) < 5 for d in r["doors"])          # levels on a sane scale
    assert {s["name"] for s in r["spaces"]} == {"G01", "G02", "G03", "F01", "F02"} and r["inside"]["mode"] == "spaces"
    assert all(s["max_depth"] < 0.01 for s in r["spaces"] if s["storey"] == "First Floor")
    other = tmp_path / "old"; other.mkdir(); (other / "ifc_buildings.json").write_text("[]")
    assert "error" in ib.report(A2, other, bid)                                    # runs made before the building


@pytest.mark.engine
def test_open_doors_let_water_in_and_barriers_keep_it_out(A, G, tmp_path, monkeypatch):
    A2 = _area_copy(A, tmp_path)
    f = make_house(tmp_path / "h.ifc", **SITE)
    bid = ib.save(A2, f, ib.check(f, A2, G), "Test house"); areas.build_mesh(A2)
    import openswmm.engine as eng
    depth, walls = {}, {}
    resist = [dict(type="resist", height=0.6, pts=A2["poly_bng"][:-1])]              # property resilience, drawn
    for case, extra in (("open", dict(bld_doors="open")), ("barrier", dict(bld_doors="open", bld_barrier=0.6)),
                        ("guards", dict(bld_doors="open", measures=resist, use_measures=True))):
        q, _ = core.validate(A2, dict(depth=80, duration=60, profile="centre", soil="wet", sim=1.25, **extra))
        run = tmp_path / case; run.mkdir(); monkeypatch.chdir(run)
        forcing = core.write_inp(A2, q, run / "model.inp", "model.h5")
        eng.run_with_callback(str(run / "model.inp"), str(run / "model.rpt"), str(run / "model.out"), lambda frac: None)
        rpt = (run / "model.rpt").read_text()
        assert "maximum depth increased for Node IO" not in rpt               # openings must not lift the outside nodes
        assert max(abs(float(l.split()[-1])) for l in rpt.split("\n") if "Continuity Error (%)" in l) < 0.5
        core.postprocess(A2, str(run / "model.h5"), q, forcing, 1.0)
        r = ib.report(A2, run, bid)
        assert any(d["margin"] is not None and d["margin"] < 0 for d in r["doors"])   # water does rise above a threshold
        depth[case] = max(s["max_depth"] for s in r["spaces"]); walls[case] = r["walls"]
    assert depth["open"] > 0.05 and depth["barrier"] < 0.01 and depth["guards"] < 0.01
    # with barriers the inside stays dry, so the difference across the walls is the full depth outside above the floor
    assert walls["barrier"]["max_diff"] >= walls["open"]["max_diff"] - 0.01 and walls["barrier"]["max_diff"] < 0.8


def test_door_leakage_follows_the_measured_rates_and_windows_stay_sealed(A, G, tmp_path):
    A2 = _area_copy(A, tmp_path)
    f = make_house(tmp_path / "h.ifc", **SITE)
    ib.save(A2, f, ib.check(f, A2, G), "Test house"); areas.build_mesh(A2)
    def outlets(**kw):
        q, warn = core.validate(A2, dict(depth=30, duration=30, sim=0.5, **kw))
        core.write_inp(A2, q, tmp_path / "m.inp", "m.h5")
        t = (tmp_path / "m.inp").read_text(); sec = t.split("[OUTLETS]")[1].split("[")[0]
        return [l.split() for l in sec.split("\n") if l.startswith("I")], warn
    o, _ = outlets()
    leak = sorted(float(l[5]) for l in o if l[0].startswith("IL"))
    assert len(leak) == 4 and not any(l[0].startswith("IW") for l in o)              # 2 doors, 2 windows; none break
    assert all(l[6] == "1.0" for l in o if l[0].startswith("IL"))                    # linear in depth
    # doors 0.9 m wide: 6,700 L/h per m width per m depth; windows 1.5 m wide at a tenth of that
    assert abs(leak[-1] - 6700 * 0.9 / 3.6e6) < 1e-6 and abs(leak[0] - 0.1 * 6700 * 1.5 / 3.6e6) < 1e-7
    o, _ = outlets(bld_door_type="outward")
    assert max(float(l[5]) for l in o if l[0].startswith("IL")) - 6700 * 0.26 * 0.9 / 3.6e6 < 1e-6
    o, warn = outlets(bld_windows="break")                                           # no height given
    assert not any(l[0].startswith("IW") for l in o) and any("treated as watertight" in w for w in warn)
    o, _ = outlets(bld_windows="break", bld_window_break=0.5)
    assert sum(l[0].startswith("IW") for l in o) == 2                                # both windows can now break


def _in_grid(crs, E, N, rot):
    """The SITE anchor, x-axis direction and ground scale expressed in another projected grid."""
    import math
    from pyproj import Transformer
    tf = Transformer.from_crs(27700, crs, always_xy=True)
    e, n = tf.transform(E, N)
    xe, xn = tf.transform(E + 10 * math.cos(math.radians(rot)), N + 10 * math.sin(math.radians(rot)))
    return e, n, math.degrees(math.atan2(xn - n, xe - e)), math.hypot(xe - e, xn - n) / 10


@pytest.mark.parametrize("crs,warned", [("EPSG:25830", True), ("EPSG:3857", True), ("EPSG:7405", False)])
def test_model_in_another_grid_lands_in_place(A, G, tmp_path, crs, warned):
    import ifcopenshell
    ref = ib.check(make_house(tmp_path / "bng.ifc", **SITE), A, G)["building"]
    e, n, rot, k = _in_grid(crs, SITE["E"], SITE["N"], SITE["rot"])
    f = make_house(tmp_path / "other.ifc", **dict(SITE, E=e, N=n, rot=rot), crs=crs)
    m = ifcopenshell.open(str(f)); m.by_type("IfcMapConversion")[0].Scale = k; m.write(str(f))
    r = ib.check(f, A, G)
    assert r["status"] == "ok", r["issues"]
    b = r["building"]
    assert ("W_CRS" in {i["code"] for i in r["issues"]}) == warned
    assert abs(b["area"] - ref["area"]) < 0.5 and abs(b["rot"] - ref["rot"]) < 0.2
    assert max(abs(p - q) for u, v in zip(b["footprint"], ref["footprint"]) for p, q in zip(u, v)) < 0.05


def test_model_in_latitude_longitude_is_blocked(A, G, tmp_path):
    f = make_house(tmp_path / "ll.ifc", **dict(SITE, E=-1.6, N=54.99), crs="EPSG:4326")
    r = ib.check(f, A, G)
    assert r["status"] == "blocked" and "E_CRS" in {i["code"] for i in r["issues"]}


@pytest.mark.engine
def test_property_survey_routes_and_measures(A, G, tmp_path, monkeypatch):
    """A surveyed house (airbricks, untreated brick walls) takes water through them as well as its doors; flood doors
    and airbrick covers cut what gets in."""
    A2 = _area_copy(A, tmp_path)
    f = make_house(tmp_path / "h.ifc", **SITE)
    bid = ib.save(A2, f, ib.check(f, A2, G), "Test house"); areas.build_mesh(A2)
    ib.set_survey(A2, bid, airbricks=4, walls="brick")
    fp = next(b for b in ib.load_all(A2) if b["id"] == bid)["footprint"]
    fit = dict(type="pfrbld", bid=bid, pts=fp, doors="flooddoor", airbrick_covers=True, wall_sealant=True)
    depth, inp = _survey_runs(A2, bid, tmp_path, monkeypatch, (("as built", {}), ("fitted", dict(measures=[fit], use_measures=True))))
    assert "IAL0_0" in inp["as built"] and "IWL0_0" in inp["as built"] and "IAL0_0" not in inp["fitted"]
    assert depth["as built"] > 0.01 and depth["fitted"] < depth["as built"], depth


@pytest.mark.engine
def test_sump_pump_takes_water_back_out(A, G, tmp_path, monkeypatch):
    """Water seeps in through the airbricks and round the closed doors; a sump pump fitted to the house pumps it back
    out. (With doors left open a pump can't help: water comes straight back in.)"""
    A2 = _area_copy(A, tmp_path)
    f = make_house(tmp_path / "h.ifc", **SITE)
    bid = ib.save(A2, f, ib.check(f, A2, G), "Test house"); areas.build_mesh(A2)
    fp = next(b for b in ib.load_all(A2) if b["id"] == bid)["footprint"]
    ib.set_survey(A2, bid, airbricks=4, walls="watertight")
    pump = dict(type="pfrbld", bid=bid, pts=fp, pump_lps=10)
    depth, inp = _survey_runs(A2, bid, tmp_path, monkeypatch, (("as built", {}), ("pump", dict(measures=[pump], use_measures=True))))
    assert "IP0 " in inp["pump"]
    assert depth["pump"] < depth["as built"], depth


def _survey_runs(A2, bid, tmp_path, monkeypatch, cases):
    import openswmm.engine as eng
    depth, inp = {}, {}
    for case, extra in cases:
        q, _ = core.validate(A2, dict(depth=80, duration=60, profile="centre", soil="wet", sim=1.25, **extra))
        run = tmp_path / case.replace(" ", "_").replace("+", "p"); run.mkdir(); monkeypatch.chdir(run)
        forcing = core.write_inp(A2, q, run / "model.inp", "model.h5"); inp[case] = (run / "model.inp").read_text()
        eng.run_with_callback(str(run / "model.inp"), str(run / "model.rpt"), str(run / "model.out"), lambda frac: None)
        rpt = (run / "model.rpt").read_text()
        assert max(abs(float(l.split()[-1])) for l in rpt.split("\n") if "Continuity Error (%)" in l) < 0.5
        core.postprocess(A2, str(run / "model.h5"), q, forcing, 1.0)
        rep = ib.report(A2, run, bid)
        depth[case] = max(s["max_depth"] for s in rep["spaces"])
        assert rep["strategy"]["kind"] in ("none", "keep_out", "let_in") and isinstance(rep["rooms"], list)
        if depth[case] > 0.02:                                             # wet rooms get advice and a time to act
            assert rep["rooms"] and rep["rooms"][0]["advice"] and rep["water_arrives_min"] is not None
        print("REPORT", case, rep["strategy"], [(r_["name"], r_["band"], r_["after_arrival_min"]) for r_ in rep["rooms"]])
    print("DEPTHS", depth)
    return depth, inp


def test_resilience_advice_for_one_building():
    """Keep water out up to 0.6 m above the floor (and below Kelman's wall onset), otherwise let it in; rooms get
    advice by depth band and the time after water reaches the building."""
    s = ib._strategy(peak=10.4, ffl=10.0, walls=dict(max_diff=0.4), minutes_over=90)
    assert s["kind"] == "keep_out" and s["above_floor"] == 0.4
    assert ib._strategy(10.8, 10.0, None, 90)["kind"] == "let_in"                   # over 0.6 m above the floor
    assert ib._strategy(10.5, 10.0, dict(max_diff=0.9), 90)["kind"] == "let_in"     # wall pressure past the onset
    assert ib._strategy(9.9, 10.0, None, 0)["kind"] == "none"
    assert ib._strategy(10.3, 10.0, None, 25 * 60)["long"]
    r = ib._room_advice(dict(name="Kitchen", use="kitchen", max_depth=0.25, first_wet_min=95, minutes_wet=40), arrive=60)
    assert r["band"] == "medium" and r["after_arrival_min"] == 35 and any("kitchen units" in a for a in r["advice"])
    assert ib._room_advice(dict(name="Hall", max_depth=0.05), arrive=None)["band"] == "low"


def test_house_drains_back_up_unless_valved_and_doors_fit_one_by_one(A, G, tmp_path):
    """A surveyed house whose drains join the sewer gets a drain both ways to the nearest manhole (water backs up
    when the sewer surcharges); a non-return valve leaves only the way out. One door can be fitted differently."""
    A2 = _area_copy(A, tmp_path)
    f = make_house(tmp_path / "h.ifc", **SITE)
    bid = ib.save(A2, f, ib.check(f, A2, G), "Test house"); areas.build_mesh(A2)
    ib.set_survey(A2, bid, drains=True)
    b = next(x for x in ib.load_all(A2) if x["id"] == bid)
    from shapely.geometry import Polygon
    c = Polygon(b["footprint"]).centroid
    fake = dict(coords=[f"MH1 {c.x + 20:.2f} {c.y:.2f}", f"MH2 {c.x + 200:.2f} {c.y:.2f}"],
                junctions=[f"MH1 {b['ffl'] - 2:.3f} 3 0 0 25", f"MH2 {b['ffl'] - 2:.3f} 3 0 0 25"])
    doors = [d["name"] for d in b["doors"] if d.get("kind", "external") == "external"]
    def outs(fit):
        q, _ = core.validate(A2, dict(depth=30, duration=30, sim=0.5, measures=[fit] if fit else [], use_measures=bool(fit)))
        core.write_inp(A2, q, tmp_path / "m.inp", "m.h5")
        lines = (tmp_path / "m.inp").read_text().split("\n")
        return ib.model_lines(A2, q, lines, Path(A2["dir"]) / "cache", sewer=fake)["outlets"]
    o = outs(None)
    assert any(l.startswith("IDO0 ") and " MH1 " in l for l in o) and any(l.startswith("IDB0 MH1 ") for l in o)
    fit = dict(type="pfrbld", bid=bid, pts=b["footprint"], nrv=True, doors="asbuilt", door_fits={doors[0]: "guard"}, guard=0.5)
    o = outs(fit)
    assert any(l.startswith("IDO0 ") for l in o) and not any(l.startswith("IDB0 ") for l in o)
    assert any(l.startswith("IG0_0 ") for l in o) and sum(l.startswith("IG0_") for l in o) == 1     # only that door guarded
