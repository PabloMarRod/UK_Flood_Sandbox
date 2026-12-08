"""A complete short run on the preset: the engine runs, the water balance closes, outputs are written."""
import json, subprocess, sys
from pathlib import Path
import pytest
import areas, core

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.engine
def test_short_preset_run(tmp_path):
    A = areas.load("jesmond-vale")
    q, _ = core.validate(A, dict(depth=30, duration=30, profile="centre", sim=0.5, inflow="base", base_q=2))
    run = tmp_path / "run"; run.mkdir()
    (run / "params.json").write_text(json.dumps(q))
    subprocess.run([sys.executable, str(ROOT / "worker.py"), str(run)], cwd=run, timeout=600, check=False)
    status = json.loads((run / "status.json").read_text())
    assert status["state"] == "done", status.get("error")
    s = json.loads((run / "result.json").read_text())["stats"]
    assert abs(s["mb_error_pct"]) < 0.05
    assert s["max_depth"] > 0
    assert (run / "time_series.nc").exists()
    import netCDF4
    with netCDF4.Dataset(str(run / "time_series.nc")) as nc:
        assert nc.Conventions == "CF-1.8"                  # set last, so present only if the file was written fully
        assert "hazard_class" in nc.variables


@pytest.mark.engine
def test_open_gate_passes_water(tmp_path, monkeypatch):
    """Water reaches a gate's openings and passes through them, with the 1D network's water balance intact
    (a gate's openings used to be taller than their nodes, so the engine never coupled them)."""
    import re, numpy as np, json, core, areas
    from pathlib import Path
    A = areas.load("jesmond-vale"); H, X0, Y1 = A["H"], A["X0"], A["Y1"]
    m = np.load(Path(A["dir"]) / "cache" / "mesh.npz"); cj = np.argwhere(m["is_chan"] & m["keep"])
    j, i = cj[np.argmin(((cj - np.median(cj, axis=0)) ** 2).sum(1))]; x, y = X0 + (i + .5) * H, Y1 - (j + .5) * H
    ms = [dict(type="embankment", pts=[[x - 60, y], [x + 60, y]], height=3.0, width=6),
          dict(type="gate", pts=[[x - 12, y], [x + 12, y]], height=3.0, mode="level", close_level=50.0)]
    q, _ = core.validate(A, dict(depth=0, duration=60, profile="centre", sim=1.0, inflow="base", base_q=4, measures=ms, use_measures=True))
    inp = tmp_path / "m.inp"; core.write_inp(A, q, inp, "m.h5")
    import openswmm.engine as eng
    monkeypatch.chdir(tmp_path); eng.run_with_callback(str(inp), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
    rpt = (tmp_path / "m.rpt").read_text()
    flows = [float(l.split()[2]) for l in rpt.splitlines() if re.match(r"\s+GO\d+_\d+\s+ORIFICE\s+[\d.]", l)]
    errs = [abs(float(l.split()[-1])) for l in rpt.splitlines() if "Continuity Error (%)" in l]
    assert sum(flows) > 1.0                         # the river gets through the open gate
    assert max(flows) < 4 * 3                        # no runaway oscillation (the river carries 4 m3/s)
    assert max(errs) < 1.0
    ms[1]["close_level"] = 0.2                      # the same gate set to close once water is 0.2 m deep upstream
    q, _ = core.validate(A, dict(q, measures=ms)); core.write_inp(A, q, inp, "m.h5")
    eng.run_with_callback(str(inp), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
    shut = [float(l.split()[2]) for l in (tmp_path / "m.rpt").read_text().splitlines() if re.match(r"\s+GO\d+_\d+\s+ORIFICE\s+[\d.]", l)]
    assert sum(shut) < 0.5 * sum(flows)              # it closes early, so far less gets through


@pytest.mark.engine
def test_tank_and_pump_take_water(tmp_path, monkeypatch):
    """A tank fills from the surface and a pump moves its rate, with the 1D water balance intact."""
    import re, numpy as np, core, areas
    from pathlib import Path
    A = areas.load("jesmond-vale"); H, X0, Y1 = A["H"], A["X0"], A["Y1"]
    m = np.load(Path(A["dir"]) / "cache" / "mesh.npz"); cj = np.argwhere(m["is_chan"] & m["keep"])
    j, i = cj[np.argmin(((cj - np.median(cj, axis=0)) ** 2).sum(1))]; x, y = X0 + (i + .5) * H, Y1 - (j + .5) * H
    ms = [dict(type="tank", pts=[[x, y]], volume=2000, inflow=0.2), dict(type="pump", pts=[[x + 40, y + 40], [x + 240, y + 240]], rate=0.5, start=0.1)]
    q, _ = core.validate(A, dict(depth=0, duration=60, profile="centre", sim=1.0, inflow="base", base_q=4, measures=ms, use_measures=True))
    inp = tmp_path / "m.inp"; core.write_inp(A, q, inp, "m.h5")
    import openswmm.engine as eng
    monkeypatch.chdir(tmp_path); eng.run_with_callback(str(inp), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
    rpt = (tmp_path / "m.rpt").read_text()
    peak = {l.split()[0]: float(l.split()[2]) for l in rpt.splitlines() if re.match(r"\s+(OT|P)\d+\s+(ORIFICE|PUMP)\s+[\d.]", l)}
    assert peak.get("OT1", 0) > 0.1                  # water enters the tank
    assert abs(peak.get("P2", 0) - 0.5) < 0.05       # the pump runs at its rate
    assert max(abs(float(l.split()[-1])) for l in rpt.splitlines() if "Continuity Error (%)" in l) < 1.0


@pytest.mark.engine
def test_culvert_carries_river_under_embankment(tmp_path, monkeypatch):
    """A culvert in a drawn area is a pipe between its two ends: it carries the river under an embankment with the
    water balance intact, and a blockage cuts the flow."""
    import re, json, shutil, copy, numpy as np, core, areas
    import openswmm.engine as eng
    base = areas.load("jesmond-vale"); d = tmp_path / "area"; shutil.copytree(base["dir"], d)
    A = copy.deepcopy(base); A["dir"] = str(d); H, X0, Y1 = A["H"], A["X0"], A["Y1"]
    m = np.load(d / "cache" / "mesh.npz"); cj = np.argwhere(m["is_chan"] & m["keep"]); c0 = np.median(cj, axis=0)
    pick = lambda dj: (lambda jj: [X0 + (jj[1] + .5) * H, Y1 - (jj[0] + .5) * H])(cj[np.argmin(((cj - (c0 + [dj, 0])) ** 2).sum(1))])
    up, mid, dn = pick(-12), pick(0), pick(12)
    meta = json.loads((d / "cache" / "mesh_meta.json").read_text())
    meta["culvert_list"] = [dict(id="t1", name="test", waterway="stream", pts=[up, mid, dn], tags={})]
    (d / "cache" / "mesh_meta.json").write_text(json.dumps(meta)); A["culverts_user"] = {"t1": {"shape": "box", "width": 3, "height": 2}}
    ms = [dict(type="embankment", pts=[[mid[0] - 80, mid[1]], [mid[0] + 80, mid[1]]], height=3.0, width=6)]
    monkeypatch.chdir(tmp_path)
    def run(blockage):
        q, _ = core.validate(A, dict(depth=0, duration=60, profile="centre", sim=1.0, inflow="base", base_q=4, measures=ms, use_measures=True, blockage=blockage))
        core.write_inp(A, q, tmp_path / "m.inp", "m.h5")
        eng.run_with_callback(str(tmp_path / "m.inp"), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
        rpt = (tmp_path / "m.rpt").read_text()
        flow = [float(l.split()[2]) for l in rpt.splitlines() if re.match(r"\s+CV\d+\s+CONDUIT\s+[\d.]", l)]
        return flow[0], max(abs(float(l.split()[-1])) for l in rpt.splitlines() if "Continuity Error (%)" in l)
    q_open, err_open = run(0); q_blocked, err_blocked = run(90)
    assert q_open > 3.0 and err_open < 1.0             # carries the river (4 m3/s)
    assert q_blocked < 0.4 * q_open and err_blocked < 1.0


@pytest.mark.engine
def test_leaky_barrier_passes_the_river_beneath_it(tmp_path, monkeypatch):
    """A leaky barrier across the river: the river passes through the openings beneath it, without oscillating, and
    the 1D water balance stays intact."""
    import re, numpy as np, core, areas
    from pathlib import Path
    A = areas.load("jesmond-vale"); H, X0, Y1 = A["H"], A["X0"], A["Y1"]
    sys.path.insert(0, str(Path(__file__).parent)); from _river import reach
    j, i, along, (pj, pi), wet = reach(A, np.load(Path(A["dir"]) / "cache" / "mesh.npz"))   # a straight reach
    s0, s1 = min(wet) - 15 / H, max(wet) + 15 / H                           # bank to bank, 15 m onto each side
    at = lambda s_: [X0 + (i + pi * s_ + .5) * H, Y1 - (j + pj * s_ + .5) * H]
    ms = [dict(type="leaky", pts=[at(s0), at(s1)], above=0.3)]
    import openswmm.engine as eng
    monkeypatch.chdir(tmp_path)
    def run(measures):
        q, _ = core.validate(A, dict(depth=0, duration=60, profile="centre", sim=1.0, inflow="base", base_q=4,
                                     measures=measures, use_measures=bool(measures)))
        inp = tmp_path / "m.inp"; core.write_inp(A, q, inp, "m.h5")
        eng.run_with_callback(str(inp), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
        return q, (tmp_path / "m.rpt").read_text(), inp.read_text()
    q, rpt, inp = run(ms)
    lk = q["measures"][0]
    assert lk["crest"] > lk["bank"] > lk["bed"] and lk["gap_used"] > 0
    assert "LO1_0" in inp                                                  # at least one opening in the channel
    flows = [float(l.split()[2]) for l in rpt.splitlines() if re.match(r"\s+LO\d+_\d+\s+ORIFICE\s+[\d.]", l)]
    errs = [abs(float(l.split()[-1])) for l in rpt.splitlines() if "Continuity Error (%)" in l]
    assert sum(flows) > 0.5                                                # the river gets through the gap
    assert max(flows) < 4 * 3                                              # no runaway oscillation (4 m3/s river)
    assert max(errs) < 1.0


@pytest.mark.engine
def test_debris_dam_roughens_the_channel_and_runs(tmp_path, monkeypatch):
    """A dense woody debris dam across the river: the river cells under it get the dam's roughness, the run
    completes and its water balance closes."""
    import re, numpy as np, core, areas
    from pathlib import Path
    A = areas.load("jesmond-vale"); H, X0, Y1 = A["H"], A["X0"], A["Y1"]
    sys.path.insert(0, str(Path(__file__).parent)); from _river import reach
    j, i, along, (pj, pi), wet = reach(A, np.load(Path(A["dir"]) / "cache" / "mesh.npz"))
    s0, s1 = min(wet) - 10 / H, max(wet) + 10 / H
    at = lambda s_: [X0 + (i + pi * s_ + .5) * H, Y1 - (j + pj * s_ + .5) * H]
    ms = [dict(type="debris", pts=[at(s0), at(s1)], density="dense", width=5)]
    q, _ = core.validate(A, dict(depth=0, duration=60, profile="centre", sim=1.0, inflow="base", base_q=4, measures=ms, use_measures=True))
    inp = tmp_path / "m.inp"; core.write_inp(A, q, inp, "m.h5")
    tri = inp.read_text().split("[2D_TRIANGLES]")[1].split("[")[0].split("\n")
    assert any(len(t.split()) >= 6 and t.split()[5] == "chan" and float(t.split()[3]) == core.DEBRIS_N["dense"] for t in tri)
    import openswmm.engine as eng
    monkeypatch.chdir(tmp_path); eng.run_with_callback(str(inp), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
    rpt = (tmp_path / "m.rpt").read_text()
    assert max(abs(float(l.split()[-1])) for l in rpt.splitlines() if "Continuity Error (%)" in l) < 1.0


@pytest.mark.engine
def test_floodplain_reconnection_lowers_the_bank_and_runs(tmp_path, monkeypatch):
    """A stretch of bank along the river is lowered in the model's ground, and the run's water balance closes."""
    import numpy as np, core, areas
    from pathlib import Path
    A = areas.load("jesmond-vale"); H, X0, Y1 = A["H"], A["X0"], A["Y1"]
    sys.path.insert(0, str(Path(__file__).parent)); from _river import reach
    j, i, (dj, di), (pj, pi), wet = reach(A, np.load(Path(A["dir"]) / "cache" / "mesh.npz"))
    off = max(wet) + 1.5                                                   # the bank beside the channel
    at = lambda t: [X0 + (i + pi * off + di * t + .5) * H, Y1 - (j + pj * off + dj * t + .5) * H]
    ms = [dict(type="reconnect", pts=[at(-6), at(6)], depth=1.0, width=8)]
    def inp_for(measures):
        q, _ = core.validate(A, dict(depth=0, duration=60, profile="centre", sim=1.0, inflow="base", base_q=8,
                                     measures=measures, use_measures=bool(measures)))
        f = tmp_path / ("m.inp" if measures else "b.inp"); core.write_inp(A, q, f, "m.h5"); return f
    vz = lambda f: np.array([float(l.split()[2]) for l in f.read_text().split("[2D_VERTICES]")[1].split("[")[0].split("\n")
                             if len(l.split()) >= 3])
    base, lowered = vz(inp_for([])), vz(inp_for(ms))
    assert (lowered < base - 0.05).sum() >= 4 and (lowered > base + 1e-6).sum() == 0
    import openswmm.engine as eng
    monkeypatch.chdir(tmp_path); eng.run_with_callback(str(tmp_path / "m.inp"), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
    rpt = (tmp_path / "m.rpt").read_text()
    assert max(abs(float(l.split()[-1])) for l in rpt.splitlines() if "Continuity Error (%)" in l) < 1.0


@pytest.mark.engine
def test_hedges_and_buffer_strips_change_the_ground_cover_and_run(tmp_path, monkeypatch):
    """A hedge and a buffer strip across open ground: their cells get their own infiltration group and roughness,
    and a rain run's water balance closes."""
    import numpy as np, core, areas
    from pathlib import Path
    A = areas.load("jesmond-vale")
    q, _ = core.validate(A, dict(depth=0, duration=30, profile="centre", sim=1.0, inflow="base", base_q=1))
    core.write_inp(A, q, tmp_path / "b.inp", "b.h5")
    rows = [l.split() for l in (tmp_path / "b.inp").read_text().split("[2D_TRIANGLES]")[1].split("[")[0].split("\n") if len(l.split()) >= 6]
    vx = [(float(l.split()[0]), float(l.split()[1])) for l in (tmp_path / "b.inp").read_text().split("[2D_VERTICES]")[1].split("[")[0].split("\n") if len(l.split()) >= 3]
    green = [r for r in rows if r[5] == "green"]
    x, y = vx[int(green[len(green) // 2][0])]                              # a vertex of a grass cell (0-based)
    ms = [dict(type="hedge", kind="hedge", pts=[[x - 30, y], [x + 30, y]]),
          dict(type="hedge", kind="buffer", pts=[[x - 30, y - 25], [x + 30, y - 25]])]
    q, _ = core.validate(A, dict(depth=20, duration=30, profile="centre", sim=1.0, inflow="base", base_q=1, measures=ms, use_measures=True))
    inp = tmp_path / "m.inp"; core.write_inp(A, q, inp, "m.h5"); text = inp.read_text()
    tags = [l.split() for l in text.split("[2D_TRIANGLES]")[1].split("[")[0].split("\n") if len(l.split()) >= 6]
    assert any(t[5] == "hedge" and float(t[3]) == 0.1 for t in tags) and any(t[5] == "buffer" and float(t[3]) == 0.05 for t in tags)
    assert "hedge HORTON" in text and "buffer HORTON" in text
    import openswmm.engine as eng
    monkeypatch.chdir(tmp_path); eng.run_with_callback(str(inp), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
    rpt = (tmp_path / "m.rpt").read_text()
    assert max(abs(float(l.split()[-1])) for l in rpt.splitlines() if "Continuity Error (%)" in l) < 1.0


@pytest.mark.engine
def test_soil_management_retags_grass_not_paving_and_runs(tmp_path, monkeypatch):
    import core, areas
    A = areas.load("jesmond-vale")
    q, _ = core.validate(A, dict(depth=0, duration=30, profile="centre", sim=1.0, inflow="base", base_q=1))
    core.write_inp(A, q, tmp_path / "b.inp", "b.h5"); t0 = (tmp_path / "b.inp").read_text()
    sec = lambda t, s: [l.split() for l in t.split(s)[1].split("[")[0].split("\n") if l.split()]
    vx = [(float(r[0]), float(r[1])) for r in sec(t0, "[2D_VERTICES]")]
    tri0 = sec(t0, "[2D_TRIANGLES]")
    x, y = vx[int(next(r for r in tri0[len(tri0) // 2:] if r[5] == "green")[0])]
    ms = [dict(type="soil", pts=[[x - 60, y - 60], [x + 60, y - 60], [x + 60, y + 60], [x - 60, y + 60]])]
    q, _ = core.validate(A, dict(depth=20, duration=30, profile="centre", sim=1.0, inflow="base", base_q=1, measures=ms, use_measures=True))
    inp = tmp_path / "m.inp"; core.write_inp(A, q, inp, "m.h5"); t1 = inp.read_text()
    tri1 = sec(t1, "[2D_TRIANGLES]")
    changed = [(a[5], b[5]) for a, b in zip(tri0, tri1) if a[5] != b[5]]
    assert changed and all(b == "soil" and a in ("green", "mixed") for a, b in changed)     # paving left alone
    assert "soil HORTON" in t1
    import openswmm.engine as eng
    monkeypatch.chdir(tmp_path); eng.run_with_callback(str(inp), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
    rpt = (tmp_path / "m.rpt").read_text()
    assert max(abs(float(l.split()[-1])) for l in rpt.splitlines() if "Continuity Error (%)" in l) < 1.0


@pytest.mark.engine
def test_roof_measures_feed_the_downpipes_and_run(tmp_path, monkeypatch):
    """Green roofs, blue roofs and water butts over different buildings: their downpipes get their own series,
    less roof water enters during the storm, and the run's water balance closes."""
    import json, core, areas
    from pathlib import Path
    A = areas.load("jesmond-vale")
    meta = json.loads((Path(A["dir"]) / "cache" / "mesh_meta.json").read_text())
    roofs = sorted(meta["roofs"], key=lambda r: -r["area"])[:3]
    box = lambda r, d=6: [[r["x"] - d, r["y"] - d], [r["x"] + d, r["y"] - d], [r["x"] + d, r["y"] + d], [r["x"] - d, r["y"] + d]]
    ms = [dict(type="greenroof", pts=box(roofs[0])), dict(type="blueroof", pts=box(roofs[1])), dict(type="butts", pts=box(roofs[2]), litres=2000)]
    base = dict(depth=30, duration=60, profile="centre", sim=1.0, inflow="base", base_q=1)
    q0, _ = core.validate(A, base); f0 = core.write_inp(A, q0, tmp_path / "b.inp", "b.h5")
    q, _ = core.validate(A, dict(base, measures=ms, use_measures=True))
    f1 = core.write_inp(A, q, tmp_path / "m.inp", "m.h5")
    text = (tmp_path / "m.inp").read_text()
    assert sum(f"FLOW G{r['id'].upper()} " in text for r in roofs) == 3
    assert f1["v_roof_in"] < f0["v_roof_in"]
    import openswmm.engine as eng
    monkeypatch.chdir(tmp_path); eng.run_with_callback(str(tmp_path / "m.inp"), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
    rpt = (tmp_path / "m.rpt").read_text()
    assert max(abs(float(l.split()[-1])) for l in rpt.splitlines() if "Continuity Error (%)" in l) < 1.0


@pytest.mark.engine
def test_ponds_wetlands_and_trenches_run(tmp_path, monkeypatch):
    """A retention pond, a wetland and an infiltration trench on open ground: their cells get their own groups,
    and a rain run's water balance closes."""
    import core, areas
    A = areas.load("jesmond-vale")
    q, _ = core.validate(A, dict(depth=0, duration=30, profile="centre", sim=1.0, inflow="base", base_q=1))
    core.write_inp(A, q, tmp_path / "b.inp", "b.h5"); t0 = (tmp_path / "b.inp").read_text()
    sec = lambda t, s: [l.split() for l in t.split(s)[1].split("[")[0].split("\n") if l.split()]
    vx = [(float(r[0]), float(r[1])) for r in sec(t0, "[2D_VERTICES]")]; tri0 = sec(t0, "[2D_TRIANGLES]")
    x, y = vx[int(next(r for r in tri0[len(tri0) // 2:] if r[5] == "green")[0])]
    sq = lambda cx, cy, d=20: [[cx - d, cy - d], [cx + d, cy - d], [cx + d, cy + d], [cx - d, cy + d]]
    ms = [dict(type="pond", kind="pond", pts=sq(x, y)), dict(type="pond", kind="wetland", pts=sq(x + 60, y)),
          dict(type="trench", pts=[[x - 40, y - 50], [x + 40, y - 50]])]
    q, _ = core.validate(A, dict(depth=30, duration=30, profile="centre", sim=1.0, inflow="base", base_q=1, measures=ms, use_measures=True))
    inp = tmp_path / "m.inp"; core.write_inp(A, q, inp, "m.h5"); text = inp.read_text()
    tags = {r[5] for r in sec(text, "[2D_TRIANGLES]")}
    assert {"pond", "wetl", "trench"} <= tags and "wetl HORTON" in text
    import openswmm.engine as eng
    monkeypatch.chdir(tmp_path); eng.run_with_callback(str(inp), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
    rpt = (tmp_path / "m.rpt").read_text()
    assert max(abs(float(l.split()[-1])) for l in rpt.splitlines() if "Continuity Error (%)" in l) < 1.0


@pytest.mark.engine
def test_culvert_upsizing_and_de_culverting(tmp_path, monkeypatch):
    """A small culvert under an embankment holds the river back; upsizing it (a click near it) passes more, and
    de-culverting removes the pipe for an open stream of its own width (1D) beneath a one-cell cut in the embankment."""
    import re, json, shutil, copy, numpy as np, h5py, core, areas
    import openswmm.engine as eng
    base = areas.load("jesmond-vale"); d = tmp_path / "area"; shutil.copytree(base["dir"], d)
    A = copy.deepcopy(base); A["dir"] = str(d); H, X0, Y1 = A["H"], A["X0"], A["Y1"]
    m = np.load(d / "cache" / "mesh.npz"); cj = np.argwhere(m["is_chan"] & m["keep"]); c0 = np.median(cj, axis=0)
    pick = lambda dj: (lambda jj: [X0 + (jj[1] + .5) * H, Y1 - (jj[0] + .5) * H])(cj[np.argmin(((cj - (c0 + [dj, 0])) ** 2).sum(1))])
    up, mid, dn = pick(-12), pick(0), pick(12)
    meta = json.loads((d / "cache" / "mesh_meta.json").read_text())
    meta["culvert_list"] = [dict(id="t1", name="test", waterway="stream", pts=[up, mid, dn], tags={})]
    (d / "cache" / "mesh_meta.json").write_text(json.dumps(meta)); A["culverts_user"] = {"t1": {"shape": "circular", "width": 0.5}}
    bank = dict(type="embankment", pts=[[mid[0] - 80, mid[1]], [mid[0] + 80, mid[1]]], height=3.0, width=6)
    monkeypatch.chdir(tmp_path)
    def run(extra):
        q, _ = core.validate(A, dict(depth=0, duration=60, profile="centre", sim=1.0, inflow="base", base_q=4, measures=[bank] + extra, use_measures=True))
        core.write_inp(A, q, tmp_path / "m.inp", "m.h5"); text = (tmp_path / "m.inp").read_text()
        eng.run_with_callback(str(tmp_path / "m.inp"), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
        rpt = (tmp_path / "m.rpt").read_text()
        flow = [float(l.split()[2]) for l in rpt.splitlines() if re.match(r"\s+CV\d+\s+CONDUIT\s+[\d.]", l)]
        err = max(abs(float(l.split()[-1])) for l in rpt.splitlines() if "Continuity Error (%)" in l)
        md = h5py.File(tmp_path / "m.h5", "r")["Mesh2_face_max_depth"][:]; tsq = m["tsq"]
        j, i = int((Y1 - dn[1]) // H), int((dn[0] - X0) // H); downstream = float(md[(tsq[:, 0] == j) & (tsq[:, 1] == i)].max())
        return text, (flow[0] if flow else None), err, downstream
    t_small, q_small, e_small, dn_small = run([])
    t_big, q_big, e_big, dn_big = run([dict(type="culvup", pts=[[mid[0] + 5, mid[1]]], shape="box", width=3, height=2)])
    t_open, q_open, e_open, dn_open = run([dict(type="daylight", pts=[mid], width=2, depth=1.0)])
    assert "CIRCULAR 0.500" in t_small and "RECT_CLOSED 2.000 3.000" in t_big
    assert q_big > 2 * q_small and max(e_small, e_big, e_open) < 1.0
    assert q_open is None and "CV0 " not in t_open                         # no pipe any more
    assert "RECT_OPEN 1.000 2.000" in t_open                                # the stream at its own width, open
    assert dn_open > dn_small                                               # the open channel carries the river on
    print("FLOWS", q_small, q_big, "downstream depth", dn_small, dn_big, dn_open)


@pytest.mark.engine
def test_beavers_build_dams_that_hold_water_back(tmp_path, monkeypatch):
    """Beavers on a stretch of the river: dams placed across the channel (as many as the density gives, repeatable
    with the seed), built up from the bed as leaky weirs; the river still gets through and the balance closes."""
    import re, numpy as np, core, areas
    from pathlib import Path
    A = areas.load("jesmond-vale"); H, X0, Y1 = A["H"], A["X0"], A["Y1"]
    sys.path.insert(0, str(Path(__file__).parent)); from _river import reach
    j, i, (dj, di), (pj, pi), wet = reach(A, np.load(Path(A["dir"]) / "cache" / "mesh.npz"))
    mid = (min(wet) + max(wet)) / 2
    at = lambda t: [X0 + (i + pi * mid + di * t + .5) * H, Y1 - (j + pj * mid + dj * t + .5) * H]
    stretch = [at(-40), at(40)]                                             # 400 m along the river
    bv = dict(type="beaver", pts=stretch, density=10, height=0.6, leak=0.1, seed=3)
    q, _ = core.validate(A, dict(depth=0, duration=60, profile="centre", sim=1.0, inflow="base", base_q=4, measures=[bv], use_measures=True))
    dams = q["measures"][0]["dams"]
    assert len(dams) == 4 and dams == core.check_measures(A, [bv])[0]["dams"]                 # 0.4 km x 10/km, repeatable
    assert core.check_measures(A, [dict(bv, seed=4)])[0]["dams"] != dams                     # another layout
    inp = tmp_path / "m.inp"; core.write_inp(A, q, inp, "m.h5"); text = inp.read_text()
    assert all(d["crest"] == pytest.approx(d["bed"] + 0.6, abs=1e-3) for d in q["measures"][0]["dams"])
    assert "LO1_0 " in text
    import openswmm.engine as eng
    monkeypatch.chdir(tmp_path); eng.run_with_callback(str(inp), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
    rpt = (tmp_path / "m.rpt").read_text()
    assert max(abs(float(l.split()[-1])) for l in rpt.splitlines() if "Continuity Error (%)" in l) < 1.0
    flows = [float(l.split()[2]) for l in rpt.splitlines() if re.match(r"\s+LO\d+_\d+\s+ORIFICE\s+[\d.]", l)]
    assert flows and max(flows) < 12                                         # leaks without oscillating


@pytest.mark.engine
def test_woodland_offline_storage_runoff_features_and_gully_blocks(tmp_path, monkeypatch):
    """Cross-slope, riparian and floodplain woodland retag their cells; an offline storage area gets a bund with a
    lower inlet on the river side; a run-off attenuation feature is a bund with one pipe at its lowest point; gully
    blocks are small dams at the spacing set. A rain-and-river run's water balance closes."""
    import re, sys, numpy as np, core, areas
    from pathlib import Path
    A = areas.load("jesmond-vale"); H, X0, Y1 = A["H"], A["X0"], A["Y1"]
    sys.path.insert(0, str(Path(__file__).parent)); from _river import reach
    j, i, (dj, di), (pj, pi), wet = reach(A, np.load(Path(A["dir"]) / "cache" / "mesh.npz"))
    side = max(wet) + 4                                                      # on the floodplain beside the reach
    at = lambda t, o=side: [X0 + (i + pi * o + di * t + .5) * H, Y1 - (j + pj * o + dj * t + .5) * H]
    ms = [dict(type="wcross", pts=[at(-30, side + 6), at(-30, side + 14)]),
          dict(type="wripar", pts=[at(-20), at(-10)]),
          dict(type="wflood", pts=[at(0), at(6), at(6, side + 5), at(0, side + 5)]),
          dict(type="offline", pts=[at(10), at(18), at(18, side + 6), at(10, side + 6)], bund=1.5, inlet=0.4),
          dict(type="raf", pts=[at(25, side + 2), at(25, side + 10)], height=1.0, pipe=0.15),
          dict(type="gully", pts=[at(30, side + 2), at(40, side + 2)], spacing=20)]
    q, _ = core.validate(A, dict(depth=30, duration=60, profile="centre", sim=1.0, inflow="base", base_q=4, measures=ms, use_measures=True))
    gl = next(m for m in q["measures"] if m["type"] == "gully"); assert 2 <= len(gl["dams"]) <= 3          # every 20 m along ~50 m
    inp = tmp_path / "m.inp"; core.write_inp(A, q, inp, "m.h5"); text = inp.read_text()
    tags = {l.split()[5] for l in text.split("[2D_TRIANGLES]")[1].split("[")[0].split("\n") if len(l.split()) >= 6}
    assert {"wood", "fwood"} <= tags and "fwood HORTON" in text
    raf = next(m for m in q["measures"] if m["type"] == "raf")["dams"][0]
    assert raf["crest"] == pytest.approx(raf["bed"] + 1.0, abs=1e-3)
    assert text.count("RECT_CLOSED 0.15 0.15") == 1                         # one pipe through the bund
    import openswmm.engine as eng
    monkeypatch.chdir(tmp_path); eng.run_with_callback(str(inp), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
    rpt = (tmp_path / "m.rpt").read_text()
    assert max(abs(float(l.split()[-1])) for l in rpt.splitlines() if "Continuity Error (%)" in l) < 1.0


@pytest.mark.engine
def test_river_restoration_takes_the_river_along_a_new_course(tmp_path, monkeypatch):
    """A new winding course drawn off the river and back: a 1D open channel of its own width under a one-cell cut,
    and a watertight plug in the old channel just downstream of where the new one leaves; the river goes round."""
    import re, sys, numpy as np, core, areas
    from pathlib import Path
    A = areas.load("jesmond-vale"); H, X0, Y1 = A["H"], A["X0"], A["Y1"]
    sys.path.insert(0, str(Path(__file__).parent)); from _river import reach
    j, i, (dj, di), (pj, pi), wet = reach(A, np.load(Path(A["dir"]) / "cache" / "mesh.npz"))
    mid = (min(wet) + max(wet)) / 2; out_ = max(wet) + 6
    at = lambda t, o=mid: [X0 + (i + pi * o + di * t + .5) * H, Y1 - (j + pj * o + dj * t + .5) * H]
    rm = dict(type="remeander", pts=[at(-15), at(-8, out_), at(0, out_ + 3), at(8, out_), at(15)], width=3, depth=1.0)
    q, _ = core.validate(A, dict(depth=0, duration=60, profile="centre", sim=1.0, inflow="base", base_q=4, measures=[rm], use_measures=True))
    m = q["measures"][0]; assert len(m["dams"]) == 1
    inp = tmp_path / "m.inp"; core.write_inp(A, q, inp, "m.h5"); text = inp.read_text()
    assert "RECT_OPEN 1.000 3.000" in text and m["nodes"] >= 2
    plug = q["measures"][0]["dams"][0]; assert plug["crest"] == pytest.approx(plug["bed"] + 1.0, abs=1e-3)
    import openswmm.engine as eng
    monkeypatch.chdir(tmp_path); eng.run_with_callback(str(inp), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
    rpt = (tmp_path / "m.rpt").read_text()
    assert max(abs(float(l.split()[-1])) for l in rpt.splitlines() if "Continuity Error (%)" in l) < 1.0
    flows = [float(l.split()[2]) for l in rpt.splitlines() if re.match(r"\s+DCR0_\d+\s+CONDUIT\s+[\d.]", l)]
    assert "DWR0_1 " in text and " NO 0 0" in text                          # two-way bank weirs along the way
    assert flows and min(flows) > 0.5                                       # the river flows along the new course


@pytest.mark.engine
def test_new_course_bank_weirs_work_both_ways_on_a_free_flowing_river(tmp_path, monkeypatch):
    """On a synthetic free-flowing valley (the preset's river line, a graded 6 m channel with 1 m banks on a sloping
    floodplain), a new course's lateral weirs pass water in and out along its length, with the balance intact."""
    import re, sys, os, numpy as np, core
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).parent)); from _synth import make; from _river import reach
    A, _ = make(tmp_path / "valley"); H, X0, Y1 = A["H"], A["X0"], A["Y1"]
    j, i, (dj, di), (pj, pi), wet = reach(A, np.load(Path(A["dir"]) / "cache" / "mesh.npz"))
    mid = (min(wet) + max(wet)) / 2; out_ = max(wet) + 6
    at = lambda t, o=mid: [X0 + (i + pi * o + di * t + .5) * H, Y1 - (j + pj * o + dj * t + .5) * H]
    rm = dict(type="remeander", pts=[at(-15), at(-8, out_), at(0, out_ + 3), at(8, out_), at(15)], width=1.5, depth=0.5)
    q, _ = core.validate(A, dict(depth=0, duration=60, profile="centre", sim=1.5, inflow="base", base_q=4, measures=[rm], use_measures=True))
    core.write_inp(A, q, tmp_path / "m.inp", "m.h5"); assert " NO 0 0" in (tmp_path / "m.inp").read_text()
    import openswmm.engine as eng
    monkeypatch.chdir(tmp_path); eng.run_with_callback(str(tmp_path / "m.inp"), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
    rpt = (tmp_path / "m.rpt").read_text()
    weirs = [float(l.split()[2]) for l in rpt.splitlines() if re.match(r"\s+DWR0_\d+\s+WEIR\s+[\d.]", l)]
    assert max(abs(float(l.split()[-1])) for l in rpt.splitlines() if "Continuity Error (%)" in l) < 1.0
    assert weirs and sum(w > 0.01 for w in weirs) >= len(weirs) // 2          # exchange along most of its length


@pytest.mark.engine
def test_new_course_stays_in_bank_then_overtops(tmp_path, monkeypatch):
    """A synthetic valley with a 10 m channel and 3 m banks: at a low flow the river and the new course stay in
    bank, the floodplain beside the course stays dry and its bank weirs barely pass water; at a high flow it
    overtops, water spreads onto the floodplain and the weirs pass water along the whole course."""
    import re, sys, numpy as np, h5py, core
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).parent)); from _synth import make; from _river import reach
    A, _ = make(tmp_path / "valley", bank=3.0, width=10.0); H, X0, Y1 = A["H"], A["X0"], A["Y1"]
    mesh = np.load(Path(A["dir"]) / "cache" / "mesh.npz"); tsq = mesh["tsq"]
    j, i, (dj, di), (pj, pi), wet = reach(A, mesh); mid = (min(wet) + max(wet)) / 2; out_ = max(wet) + 6
    at = lambda t, o=mid: [X0 + (i + pi * o + di * t + .5) * H, Y1 - (j + pj * o + dj * t + .5) * H]
    rm = dict(type="remeander", pts=[at(-15), at(-8, out_), at(0, out_ + 3), at(8, out_), at(15)], width=2.0, depth=1.0)
    side = [(int(round(j + pj * (out_ + 2) + dj * t)), int(round(i + pi * (out_ + 2) + di * t))) for t in range(-6, 7, 2)]
    import openswmm.engine as eng
    monkeypatch.chdir(tmp_path); res = {}
    for Q in (1, 20):
        q, _ = core.validate(A, dict(depth=0, duration=60, profile="centre", sim=1.5, inflow="base", base_q=Q, measures=[rm], use_measures=True))
        core.write_inp(A, q, tmp_path / "m.inp", "m.h5")
        eng.run_with_callback(str(tmp_path / "m.inp"), str(tmp_path / "m.rpt"), str(tmp_path / "m.out"), lambda f: None)
        rpt = (tmp_path / "m.rpt").read_text()
        assert max(abs(float(l.split()[-1])) for l in rpt.splitlines() if "Continuity Error (%)" in l) < 1.0
        md = h5py.File(tmp_path / "m.h5", "r")["Mesh2_face_max_depth"][:]
        G = np.zeros((A["NY"], A["NX"])); np.maximum.at(G, (tsq[:, 0], tsq[:, 1]), md)
        w = [float(l.split()[2]) for l in rpt.splitlines() if re.match(r"\s+DWR0_\d+\s+WEIR\s+[\d.]", l)]
        res[Q] = (max(G[c] for c in side), sum(x > 0.01 for x in w), len(w))
    dry, active_low, n = res[1]; wet_, active_high, _ = res[20]
    assert dry < 0.05 and active_low <= n // 4                              # in bank: floodplain dry, weirs quiet
    assert wet_ > 0.5 and active_high >= 3 * n // 4                         # overtopped: spreads, weirs all along


@pytest.mark.engine
def test_saltmarsh_damps_the_tide_up_the_estuary(tmp_path):
    """Saltmarsh drawn over the lower third of the Tyne estuary makes those reaches rougher: the tide upstream of it
    rises a little less and falls a little less, with the estuary model's balance intact."""
    import numpy as np, estuary
    st = estuary.geometry("tyne")["stations"]; k0 = int(len(st) * 2 / 3)
    xs = np.array([s["x"] for s in st[k0:]]); ys = np.array([s["y"] for s in st[k0:]])
    box = [[xs.min() - 500, ys.min() - 500], [xs.max() + 500, ys.min() - 500], [xs.max() + 500, ys.max() + 500], [xs.min() - 500, ys.max() + 500]]
    q = dict(sim=13, tide_mode="synthetic", tide_hw=2.5, tide_lw=-2.0, tide_hw_time=360, river_base=40, river_mode="base")
    a = estuary.run("tyne", dict(q, measures=[]), tmp_path / "a")
    b = estuary.run("tyne", dict(q, measures=[dict(type="saltmarsh", pts=box, n=0.06)]), tmp_path / "b")
    k = k0 - 1
    assert b["heads"][:, k].max() < a["heads"][:, k].max() - 0.01 and b["heads"][:, k].min() > a["heads"][:, k].min() + 0.05
    assert abs(b["routing_error"]) < 1.0
