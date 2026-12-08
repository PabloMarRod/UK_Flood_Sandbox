"""Fast checks of scenario validation, mesh edits for defences, green roofs and damage curves."""
import numpy as np
import pytest
import areas, core


@pytest.fixture(scope="module")
def preset():
    return areas.load("jesmond-vale")


def base(**kw):
    p = dict(depth=30, duration=60, profile="centre", sim=1.0, inflow="base", base_q=2)
    p.update(kw)
    return p


def test_valid_scenario(preset):
    q, warn = core.validate(preset, base())
    assert q["depth"] == 30 and q["est_s"] > 0


@pytest.mark.parametrize("bad", [dict(depth=-1), dict(depth=450), dict(sim=0.1), dict(sim=73)])
def test_out_of_range(preset, bad):
    with pytest.raises(ValueError):
        core.validate(preset, base(**bad))


def test_measures_are_cleaned(preset):
    x, y = preset["poly_bng"][0]
    ms = core.check_measures(preset, [
        dict(type="wall", pts=[[x + 50, y + 50], [x + 150, y + 50]], height=99),      # height clipped to 6 m
        dict(type="unknown", pts=[[x, y], [x + 10, y]]),                              # dropped
        dict(type="basin", pts=[[x, y], [x + 10, y]]),                                # too few points: dropped
        dict(type="tank", pts=[[x + 60, y + 60]], volume=1000)])
    assert [m["type"] for m in ms] == ["wall", "tank"]
    assert ms[0]["height"] == 6.0


def test_wall_and_basin_change_ground(preset):
    H = preset["H"]; x0, y0 = preset["X0"], preset["Y1"] - 200
    xs, ys = np.meshgrid(np.arange(0, 100, H), np.arange(0, 100, H))
    vxy = np.c_[xs.ravel() + x0, ys.ravel() + y0]; vz = np.full(len(vxy), 10.0)
    wall = dict(type="wall", pts=[[x0, y0 + 50], [x0 + 100, y0 + 50]], height=1.5)
    basin = dict(type="basin", pts=[[x0 + 10, y0 + 10], [x0 + 40, y0 + 10], [x0 + 40, y0 + 30], [x0 + 10, y0 + 30]], depth=2.0, bund=0)
    z = core.apply_measures(preset, vxy, vz.copy(), [wall, basin])
    assert np.isclose(z.max(), 11.5) and np.isclose(z.min(), 8.0)
    assert (z == 10.0).sum() > len(z) / 2                          # most of the ground untouched


def test_green_roof_holds_small_storms():
    q = dict(measures=[dict(type="greenroof", retention=15)])
    small = core._green_roof_runoff([10.0] * 12, q)                # 10 mm over an hour: all held
    big = core._green_roof_runoff([30.0] * 12, q)                  # 30 mm: 15 mm held, the rest released slowly
    dt = core.STEP_MIN / 60
    assert small.sum() * dt < 0.01
    released = big.sum() * dt                                      # within the hour after the rain stops;
    assert 12.0 < released <= 15.0                                 # the remainder is still on the roof
    assert big[:4].max() < big.max()                               # delayed, not passed straight through


def test_jrc_curves():
    assert core.JRC_EUROPE["residential"][core.JRC_DEPTH.index(1)] == 0.40
    assert core.JRC_UK_MAX["residential"] == pytest.approx(758.12)
    for curve in core.JRC_EUROPE.values():
        assert curve[0] == 0 and curve[-1] == 1 and all(a <= b for a, b in zip(curve, curve[1:]))


def test_custom_rain_pattern(preset):
    rain = [0, 12, 60, 120, 30, 6]                                   # mm/h in each 5 minutes
    q, _ = core.validate(preset, base(profile="custom", rain=rain, depth=999, duration=999, uplift=20))
    assert q["duration"] == 30 and q["depth"] == 19.0                 # both follow the pattern, whatever was sent
    assert core.hyetograph(q).tolist() == pytest.approx([v * 1.2 for v in rain])


@pytest.mark.parametrize("rain,msg", [(None, "Draw or paste"), ([], "Draw or paste"), (["a"], "numbers"),
                                      ([10, -1], "between 0 and"), ([10, 301], "between 0 and"),
                                      ([1] * 865, "at most"), ([300] * 60, "Rain must be between")])
def test_custom_rain_pattern_checks(preset, rain, msg):
    with pytest.raises(ValueError, match=msg):
        core.validate(preset, base(profile="custom", rain=rain))


def test_2012_pattern_no_longer_offered(preset):
    with pytest.raises(ValueError, match="unknown storm profile"):
        core.validate(preset, base(profile="obs2012"))


def test_custom_rain_hourly_steps(preset):
    q, _ = core.validate(preset, base(profile="custom", rain=[2, 6, 4], rain_step=60, sim=4))
    assert q["duration"] == 180 and q["depth"] == 12.0
    h = core.hyetograph(q)
    assert len(h) == 36 and h[:12].tolist() == [2.0] * 12 and h[12:24].tolist() == [6.0] * 12


def test_custom_rain_step_checked(preset):
    with pytest.raises(ValueError, match="every 5, 15 or 60 minutes"):
        core.validate(preset, base(profile="custom", rain=[2, 6], rain_step=10))


def test_long_events_accepted(preset):
    q, _ = core.validate(preset, base(depth=120, duration=2880, sim=60, inflow="none"))
    assert q["sim"] == 60 and q["duration"] == 2880


def test_quiet_hours_cost_less():
    q = dict(sim=10.0, depth=30, duration=60, inflow="base", rivers=[])
    assert core.effective_hours(q) == pytest.approx(2 + 8 * core.QUIET_W)        # storm hour, hour after, 8 quiet
    q["burst"], q["burst_start"], q["burst_dur"] = True, 300, 60
    assert core.effective_hours(q) == pytest.approx(4 + 6 * core.QUIET_W)        # plus the burst and the hour after it


def test_runs_over_an_hour_refused(preset, monkeypatch):
    monkeypatch.setattr(core, "k_per_cell", lambda: 1.0)
    with pytest.raises(ValueError, match="over the 60 minute limit"):
        core.validate(preset, base())


def test_save_interval_scales_with_length(preset, tmp_path):
    for sim, rep in ((2, 5), (8, 10), (24, 15), (72, 30)):
        q, _ = core.validate(preset, base(sim=sim, inflow="none"))
        core.write_inp(preset, q, tmp_path / "m.inp", "m.h5")
        assert f"REPORT_STEP 00:{rep:02d}:00" in (tmp_path / "m.inp").read_text()


def test_recorded_river_flows():
    q = dict(sim=2.0, rivers=[])
    r = dict(mode="recorded", values=[1.0, 4.0, 2.0], step=15, base=1.0, peak=4.0)
    t, v = core.river_series(q, r)
    assert v[0] == 1.0 and v[3] == 4.0 and v[6] == 2.0 and v[-1] == 2.0          # every 15 min, held after the record ends
    assert v[1] == pytest.approx(2.0) and v[4] == pytest.approx(10 / 3)               # interpolated in between
    assert core.effective_hours(dict(q, rivers=[r], depth=0, duration=60)) == 2.0


def test_basin_has_a_level_floor_on_a_slope():
    """A basin on sloping ground holds its area times its depth: its floor is level, below the lowest edge."""
    H = 5.0
    xs, ys = np.meshgrid(np.arange(0, 200, H), np.arange(0, 100, H))
    vxy = np.c_[xs.ravel(), ys.ravel()]; ground = 50 + 0.02 * vxy[:, 0]          # 2% slope rising east
    vz = core.apply_measures({"H": H}, vxy, ground.copy(), [dict(type="basin", pts=[[50, 20], [150, 20], [150, 80], [50, 80]], depth=1.5, bund=0)])
    inside = (vxy[:, 0] > 50) & (vxy[:, 0] < 150) & (vxy[:, 1] > 20) & (vxy[:, 1] < 80)
    floor = vz[inside]
    assert floor.max() - floor.min() < 1e-9                                      # level
    edge_low = ground[(np.abs(vxy[:, 0] - 50) <= H * 1.2) & (vxy[:, 0] <= 50)].min()
    assert floor[0] == pytest.approx(edge_low - 1.5)                             # depth below the lowest edge


def test_gate_closes_at_depth_over_upstream_ground(preset, tmp_path):
    """A level-operated gate closes when the water is close_level deep over the ground on its side A,
    not when the junction (whose base sits below the lower side) reaches close_level + 0.3."""
    import re
    xc, yc = preset["X0"] + preset["NX"] * preset["H"] / 2, preset["Y1"] - preset["NY"] * preset["H"] / 2
    g = dict(type="gate", pts=[[xc - 15, yc], [xc + 15, yc]], height=1.5, mode="level", close_level=0.4)
    q, _ = core.validate(preset, base(measures=[g], use_measures=True, inflow="none"))
    core.write_inp(preset, q, tmp_path / "m.inp", "m.h5"); t = (tmp_path / "m.inp").read_text()
    node, thr = re.search(r"IF NODE (\S+) DEPTH > ([\d.]+)", t).groups()
    assert float(thr) >= 0.4 + 0.3 - 1e-6                     # at least the old offset, plus any rise to side A's ground


def test_culvert_size_order():
    """Your entry, then OpenStreetMap's size tags (millimetres understood), then an estimate by watercourse."""
    c = dict(id="w1", waterway="stream", tags={"diameter": "600"})
    assert core.culvert_size(c) == ("circular", 0.6, 0.6, "OpenStreetMap")
    assert core.culvert_size(dict(c, tags={"width": "2", "height": "1.5 m"}))[:3] == ("box", 2.0, 1.5)
    assert core.culvert_size(dict(c, tags={}))[3] == "estimated"
    assert core.culvert_size(c, {"w1": {"shape": "box", "width": 3, "height": 2}}) == ("box", 3.0, 2.0, "your entry")


def test_leaky_barrier_levels_follow_the_banks():
    """Top on the lower bank top (plus `above`), gap half the bank height unless set; the line is raised to the top
    only where the ground is lower (the channel), not on higher ground at its ends."""
    import numpy as np, core
    xy = np.array([[0, 0], [2, 0], [4, 0], [6, 0], [8, 0], [10, 0]], float)
    z = np.array([12.0, 11.0, 10.0, 10.0, 11.0, 13.4])                   # banks 12.0 and 13.4, bed 10.0
    lv = core.leaky_levels(dict(pts=[[0, 0], [10, 0]], above=0.3, gap=0), xy, z)
    assert lv == dict(bank=12.0, bed=10.0, crest=12.3, gap_used=1.0)
    assert core.leaky_levels(dict(pts=[[0, 0], [10, 0]], above=0.3, gap=0.4), xy, z)["gap_used"] == 0.4
    A = dict(H=5.0, poly_bng=[[-50, -50], [60, -50], [60, 50], [-50, 50]])
    [m] = core.check_measures(A, [dict(type="leaky", pts=[[0, 0], [10, 0]], gap="", above=5)])
    assert m["above"] == 1.0 and m["gap"] == 0.0                         # clamped; blank gap = automatic
    vz = core.apply_measures(dict(H=5.0), xy, z.copy(), [m])
    assert np.allclose(vz, [13.0, 13.0, 13.0, 13.0, 13.0, 13.4]) and m["crest"] == 13.0


def test_debris_dam_density_and_length():
    import core
    A = dict(H=5.0, poly_bng=[[-50, -50], [60, -50], [60, 50], [-50, 50]])
    [m] = core.check_measures(A, [dict(type="debris", pts=[[0, 0], [10, 0]], density="thick", width=50)])
    assert m["density"] == "medium" and m["width"] == 20.0               # unknown density -> medium; length capped
    assert 0.086 <= min(core.DEBRIS_N.values()) and max(core.DEBRIS_N.values()) <= 1.426


def test_floodplain_reconnection_lowers_the_bank_not_the_river():
    """The bank along the line comes down by up to `depth`, never below the lowest ground beside it in the band,
    and river vertices are left alone."""
    import numpy as np, core
    xy = np.array([[0, -4], [0, -2], [0, 0], [0, 2], [0, 4], [0, 30]], float)
    z = np.array([10.0, 12.0, 12.4, 12.2, 11.0, 15.0])                    # river edge, bank, floodplain; far point
    chan = np.array([True, False, False, False, False, False])
    A = dict(H=5.0, poly_bng=[[-50, -50], [60, -50], [60, 50], [-50, 50]])
    [m] = core.check_measures(A, [dict(type="reconnect", pts=[[-20, 0], [20, 0]], depth=1.0, width=10)])
    vz = core.apply_measures(dict(H=5.0), xy, z.copy(), [m], chan_vertex=chan)
    assert vz[0] == 10.0 and vz[5] == 15.0                               # river and far ground unchanged
    assert np.allclose(vz[1:5], [11.0, 11.4, 11.2, 11.0])                 # bank down 1 m, not below 11.0


def test_hedge_or_buffer_strip():
    """Hedges and grass buffer strips: kind and width checked, ground left as it is, and each gets its own
    roughness and infiltration (hedges rougher, as dense brush)."""
    import numpy as np, core
    A = dict(H=5.0, poly_bng=[[-50, -50], [60, -50], [60, 50], [-50, 50]])
    h, b = core.check_measures(A, [dict(type="hedge", pts=[[0, 0], [10, 0]], kind="hedge"),
                                   dict(type="hedge", pts=[[0, 5], [10, 5]], kind="buffer", width=50)])
    assert (h["kind"], h["width"]) == ("hedge", 3.0) and (b["kind"], b["width"]) == ("buffer", 30.0)
    xy = np.array([[0, 0], [5, 0]], float); z = np.array([10.0, 11.0])
    assert np.allclose(core.apply_measures(dict(H=5.0), xy, z.copy(), [h, b]), z)
    assert core.SUDS["hedge"][1] > core.SUDS["buffer"][1] > 0.035     # rougher than ordinary grass (0.035)


def test_soil_management_soaks_up_more_than_grass_and_keeps_levels():
    import numpy as np, core
    A = dict(H=5.0, poly_bng=[[-50, -50], [60, -50], [60, 50], [-50, 50]])
    [m] = core.check_measures(A, [dict(type="soil", pts=[[0, 0], [20, 0], [20, 20], [0, 20]])])
    assert m["type"] == "soil" and "soil" in core.AREA_TYPES
    xy = np.array([[5, 5], [10, 10]], float); z = np.array([10.0, 11.0])
    assert np.allclose(core.apply_measures(dict(H=5.0), xy, z.copy(), [m]), z)
    for soil in ("dry", "normal", "wet"):
        assert core.SUDS["soil"][0][0] > core.SOILS[soil][0][0]          # more than ordinary grass soaks up


def test_blue_roof_holds_and_releases_slowly():
    dt = core.STEP_MIN / 60
    m = dict(type="blueroof", storage=50, release=5)
    out = core._roof_runoff([60.0] * 6, m)                           # 30 mm in half an hour
    assert out.max() <= 5.0 + 1e-9                                  # never faster than the outlet
    assert out.sum() * dt == pytest.approx(30.0, rel=1e-6)           # all of it released in the end
    big = core._roof_runoff([120.0] * 36, m)                         # 360 mm: the store overflows
    assert big.max() > 5.0 and big.sum() * dt == pytest.approx(360.0, rel=1e-6)


def test_water_butts_fill_first():
    dt = core.STEP_MIN / 60
    m = dict(type="butts", litres=200)
    out = core._roof_runoff([12.0] * 12, m, area=100.0, nb=1)        # 12 mm on 100 m2; butt holds 200 L = 2 mm
    assert out.sum() * dt == pytest.approx(10.0)
    assert out[:2].sum() == pytest.approx(0.0, abs=1e-9)             # nothing runs off until the butt is full
    assert core._roof_runoff([1.0] * 12, m, area=100.0, nb=1).sum() == 0


def test_pond_and_trench_levels():
    """A pond is dug like a basin (level floor, `depth` below where it would spill); a trench lowers its band by
    the water its gravel holds, spread over the band."""
    import numpy as np, core
    A = dict(H=5.0, poly_bng=[[-50, -50], [60, -50], [60, 50], [-50, 50]])
    pond, tr = core.check_measures(A, [dict(type="pond", kind="marsh", depth=1.0, pts=[[0, 0], [20, 0], [20, 20], [0, 20]]),
                                       dict(type="trench", pts=[[-40, -30], [40, -30]], depth=2.0, width=1.0)])
    assert pond["kind"] == "pond" and (tr["depth"], tr["width"]) == (2.0, 1.0)
    xy = np.array([[10, 10], [5, 5], [10, 22], [0, -30], [0, -40]], float)
    z = np.array([10.0, 10.5, 10.2, 9.0, 9.0])
    vz = core.apply_measures(dict(H=5.0), xy, z.copy(), [pond, tr])
    assert np.allclose(vz[:2], 10.2 - 1.0)                              # floor 1 m below the spill (10.2)
    band = 2 * max(0.5, 5.0 * 0.75)
    assert vz[3] == pytest.approx(9.0 - 2.0 * core.TRENCH_VOIDS * 1.0 / band) and vz[4] == 9.0


def test_property_resilience_damage(preset):
    """Flood doors and guards: no damage while the water stays below their height, the usual damage above it;
    resilient repairs: that share less. Both found per building from the outline drawn."""
    import numpy as np, core
    b = dict(type="residential", area=100.0)
    full = core.building_damage(0.5, b)
    assert full > 0 and core.building_damage(0.5, b, pfr=(0.6, 0)) == 0
    assert core.building_damage(0.8, b, pfr=(0.6, 0)) == core.building_damage(0.8, b)       # overtopped
    assert core.building_damage(0.5, b, pfr=(0, 30)) == pytest.approx(full * 0.7)
    [m] = core.check_measures(preset, [dict(type="resist", height=1.0, pts=preset["poly_bng"][:-1])])
    assert m["height"] == core.PFR_MAX_HEIGHT                                  # capped at 0.6 m
    got = core.pfr_by_building(preset, [m], None)
    assert len(got) > 10 and all(v == (0.6, 0.0) for v in got.values())


def test_culvert_measures_pick_the_nearest_culvert():
    import core
    cl = [dict(id="a", pts=[[0, 0], [50, 0]]), dict(id="b", pts=[[0, 100], [50, 100]])]
    assert core.nearest_culvert({}, [20, 10], cl)["id"] == "a" and core.nearest_culvert({}, [20, 95], cl)["id"] == "b"
    assert core.nearest_culvert({}, [20, 50], cl) is None                  # nothing within reach
    A = dict(H=5.0, poly_bng=[[-50, -50], [160, -50], [160, 150], [-50, 150]])
    up, dl = core.check_measures(A, [dict(type="culvup", pts=[[20, 10]], shape="oval", width=20),
                                     dict(type="daylight", pts=[[20, 10]])])
    assert (up["shape"], up["width"], up["height"]) == ("box", 10.0, 1.5) and (dl["width"], dl["depth"]) == (2.0, 1.0)


def test_beaver_defaults_and_limits():
    import core
    A = dict(H=5.0, poly_bng=[[-50, -50], [600, -50], [600, 50], [-50, 50]])
    [b] = core.check_measures(A, [dict(type="beaver", pts=[[0, 0], [500, 0]])])
    assert (b["density"], b["height"], b["leak"], b["seed"]) == (core.BEAVER_DENSITY, core.BEAVER_HEIGHT, core.BEAVER_LEAK, 1)
    assert 0.4 <= core.BEAVER_DENSITY <= 1.6 and 0.55 <= core.BEAVER_HEIGHT <= 0.97           # within the published ranges
    [b] = core.check_measures(A, [dict(type="beaver", pts=[[0, 0], [500, 0]], density=99, height=9, leak=3)])
    assert (b["density"], b["height"], b["leak"]) == (30.0, 2.0, core.LEAKY_OPEN_H)


def test_beaver_dams_follow_woody_cover(tmp_path):
    """Woody cover comes from the 3D scene's LiDAR trees and OpenStreetMap woods; with full weight on it, a stretch
    with no woodland at all gets no dams, and with no weight it gets them anyway."""
    import json, shutil, copy, sys, numpy as np, core, areas
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).parent)); from _river import reach
    base = areas.load("jesmond-vale"); d = tmp_path / "a"; shutil.copytree(base["dir"], d)
    A = copy.deepcopy(base); A["dir"] = str(d); H, X0, Y1 = A["H"], A["X0"], A["Y1"]
    (d / "data" / "osm.json").write_text(json.dumps({"elements": []})); (d / "cache" / "scene.json").unlink(missing_ok=True)
    f, used = core.woody_cover(A)
    assert used == [] and not f(np.array([X0 + 100.0]), np.array([Y1 - 100.0])).any()
    (d / "cache" / "scene.json").write_text(json.dumps(dict(trees=[[100.0, 100.0, 10.0, 12.0]])))
    f, used = core.woody_cover(A)
    assert used == ["LiDAR trees"] and f(np.array([X0 + 101.0, X0 + 110.0]), np.array([Y1 - 100.0] * 2)).tolist() == [True, False]
    (d / "cache" / "scene.json").unlink()
    j, i, (dj, di), (pj, pi), wet = reach(A, np.load(d / "cache" / "mesh.npz")); mid = (min(wet) + max(wet)) / 2
    at = lambda t: [X0 + (i + pi * mid + di * t + .5) * H, Y1 - (j + pj * mid + dj * t + .5) * H]
    bv = dict(type="beaver", pts=[at(-40), at(40)], density=10)
    assert core.check_measures(A, [dict(bv, wood_weight=1.0)])[0]["dams"] == []
    assert len(core.check_measures(A, [dict(bv, wood_weight=0.0)])[0]["dams"]) == 4


def test_offline_storage_bund_with_a_lower_inlet_towards_the_river():
    import numpy as np, core
    A = dict(H=5.0, poly_bng=[[-100, -100], [100, -100], [100, 100], [-100, 100]])
    [m] = core.check_measures(A, [dict(type="offline", pts=[[0, 0], [40, 0], [40, 40], [0, 40]], bund=1.5, inlet=0.4, inlet_width=10)])
    ring_pts = [[20, -3], [20, 43], [-3, 20], [43, 20]]                    # just outside each side
    xy = np.array(ring_pts + [[20, -20]], float); z = np.full(len(xy), 10.0)
    chan = np.array([False] * 4 + [True])                                   # the river to the south
    vz = core.apply_measures(dict(H=5.0), xy, z.copy(), [m], chan_vertex=chan)
    assert vz[0] == pytest.approx(10.4) and all(v == pytest.approx(11.5) for v in vz[1:4]) and vz[4] == 10.0
    [g] = core.check_measures(A, [dict(type="gully", pts=[[0, 0], [100, 0]], spacing=25)])
    assert [d["at"] for d in g["dams"]] == [12.5, 37.5, 62.5, 87.5]


def test_river_restoration_settings():
    import core
    A = dict(H=5.0, poly_bng=[[-100, -100], [300, -100], [300, 100], [-100, 100]])
    [m] = core.check_measures(A, [dict(type="remeander", pts=[[0, 0], [100, 50], [200, 0]], block_old="")])
    assert (m["width"], m["depth"], m["block_old"], m["dams"]) == (3.0, 1.0, False, [])


def test_coast_and_estuary_measures():
    """Saltmarsh and seagrass make the estuary reaches under them rougher; managed realignment lowers a defence to
    the ground behind it; nourishment raises the ground over an area."""
    import numpy as np, core, estuary
    A = dict(H=5.0, poly_bng=[[-100, -100], [300, -100], [300, 100], [-100, 100]])
    sm, sg, rl, nr = core.check_measures(A, [
        dict(type="saltmarsh", pts=[[0, -50], [100, -50], [100, 50], [0, 50]]),
        dict(type="seagrass", pts=[[50, -50], [200, -50], [200, 50], [50, 50]], n=0.05),
        dict(type="realign", pts=[[0, 0], [20, 0]], width=10),
        dict(type="nourish", pts=[[0, 60], [40, 60], [40, 90], [0, 90]], height=1.5)])
    assert sm["n"] == core.COAST_N["saltmarsh"] and sg["n"] == 0.05
    st = [dict(x=x, y=0.0) for x in (0, 50, 100, 150, 250)]
    links = [(k, k + 1, 50.0) for k in range(4)]
    rough = estuary._vegetated(dict(measures=[sm, sg]), st, links)
    assert rough == {0: 0.06, 1: 0.06, 2: 0.05}                             # midpoints at 25, 75, 125 m; 200 m is outside
    xy = np.array([[10, 0], [10, 4], [10, 70], [10, 95]], float); z = np.array([12.0, 9.0, 8.0, 8.0])   # defence, ground behind
    vz = core.apply_measures(dict(H=5.0), xy, z.copy(), [rl, nr])
    assert vz[0] == 9.0 and vz[1] == 9.0 and vz[2] == 9.5 and vz[3] == 8.0
