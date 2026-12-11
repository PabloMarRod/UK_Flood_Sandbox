"""The water diagram: built from a run's own water balance, adding up, and exported as an editable draw.io file."""
import json, xml.dom.minidom
import diagram


def _run(tmp_path, **extra):
    stats = dict(rain_mm=80, peak_mm_h=147, cells=1000, roof_area_ha=15, v_rain=70000, v_roof=12000, v_river=70000, v_burst=0, v_est_in=0,
                 v_init=0, v_out=120000, v_infil=2400, v_stored=29000, v_1d_held=600, v_sewer_in=240, v_sewer_spill=0, v_sewer_out=250,
                 mb_error_pct=0.0, **extra)
    params = dict(sim=2, sewer=True, rivers=[], measures=[dict(type="leaky"), dict(type="leaky"), dict(type="permeable")])
    (tmp_path / "result.json").write_text(json.dumps(dict(run="r1", area="test", stats=stats, params=params)))
    return tmp_path


def test_diagram_adds_up_and_exports(tmp_path):
    d = diagram.build(_run(tmp_path))
    ids = {n["id"] for n in d["nodes"]}
    assert {"rain", "river", "roofs", "surface", "sewer", "out", "soil", "held", "left"} <= ids and "burst" not in ids
    kinds = {n["label"]: n["sub"] for n in d["nodes"] if n["kind"] == "measure"}
    assert kinds == {"Natural flood management": "Leaky barrier x2", "Sustainable drainage": "Permeable surface"}
    into = lambda t: sum(f["volume"] for f in d["flows"] if f["target"] == t)
    outof = lambda s: sum(f["volume"] for f in d["flows"] if f["source"] == s and not f.get("link"))
    assert d["total_in"] == 152000 and into("surface") == 152000                       # everything reaches the surface
    assert sum(into(k) for k in ("out", "soil", "held", "left")) == 152000            # and all of it ends up somewhere
    assert outof("rain") == 82000
    xml.dom.minidom.parseString(diagram.drawio(d))                                      # a well-formed draw.io file


def test_no_diagram_without_a_water_balance(tmp_path):
    run = _run(tmp_path); r = json.loads((run / "result.json").read_text()); r["stats"]["v_rain"] = None
    (run / "result.json").write_text(json.dumps(r))
    try:
        diagram.build(run); assert False
    except ValueError:
        pass
