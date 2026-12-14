"""The water balance diagram for a run, after the source-pathway-receptor model: sources (rainfall, fluvial and
tidal inflow, a water main burst), runoff surfaces (roofs, overland flow on the 2D surface), pathways and measures
(the drainage network, the measures in that run) and outflows, losses and storage, with the volumes of that run.
Built from the run's own files only, so it always matches the results it sits beside. build() gives nodes and
flows for the page (static/diagram.html); drawio() writes the same as an editable draw.io file.
"""
import json
from pathlib import Path
from xml.sax.saxutils import escape

KIND = {  # the four kinds of measure, as in the measures bar
    "Flood defences": ("wall", "embankment", "barrier", "gate", "kerb", "deepen", "pump", "culvup", "daylight"),
    "Natural flood management": ("trees", "wcross", "wripar", "wflood", "hedge", "soil", "raf", "gully", "leaky", "debris", "beaver",
                                 "reconnect", "offline", "remeander", "saltmarsh", "seagrass", "realign", "nourish"),
    "Sustainable drainage": ("permeable", "raingarden", "swale", "trench", "greenroof", "blueroof", "butts", "basin", "pond", "tank"),
    "Property flood resilience": ("resist", "recover", "pfrbld")}
# columns after the source-pathway-receptor model (receptors are in the results) and the water balance
COLS = ["Sources", "Runoff surfaces", "Pathways and measures", "Outflows, losses and storage"]


def build(run_dir):
    run = Path(run_dir); r = json.loads((run / "result.json").read_text()); s, p = r["stats"], r["params"]
    if s.get("v_rain") is None:
        raise ValueError("this run has no water balance")
    import measures
    names = measures.MEASURE_TYPES
    N, E = [], []
    node = lambda i, label, col, kind, v=None, sub="": N.append(dict(id=i, label=label, col=col, kind=kind, volume=v, sub=sub))
    flow = lambda a, b, v, label="": E.append(dict(source=a, target=b, volume=round(v), label=label)) if v and v > 0.5 else None
    v = {k: float(s.get(k) or 0) for k in ("v_rain", "v_roof", "v_river", "v_burst", "v_est_in", "v_init", "v_out", "v_infil", "v_stored",
                                           "v_1d_held", "v_sewer_in", "v_sewer_spill", "v_sewer_out")}
    # in
    node("rain", "Rainfall (pluvial)", 0, "in", v["v_rain"] + v["v_roof"], f"{s.get('rain_mm', 0):g} mm, peak {s.get('peak_mm_h', 0):g} mm/h")
    if v["v_river"]: node("river", "Fluvial inflow", 0, "in", v["v_river"], "the river at the area's edge" if not p.get("rivers") else
                         ", ".join(x.get("name", "river") for x in p["rivers"]))
    if v["v_burst"]: node("burst", "Water main burst", 0, "in", v["v_burst"])
    if v["v_est_in"]: node("tide", "Tidal inflow", 0, "in", v["v_est_in"])
    if v["v_init"]: node("init", "Initial storage", 0, "in", v["v_init"])
    # where it lands
    if v["v_roof"]: node("roofs", "Roof runoff (to downpipes)", 1, "land", v["v_roof"], f"{s.get('roof_area_ha', 0):g} ha of roofs")
    node("surface", "Overland flow (2D surface)", 1, "land", None, f"{s.get('cells', 0):,} cells")
    flow("rain", "roofs", v["v_roof"]); flow("rain", "surface", v["v_rain"]); flow("roofs", "surface", v["v_roof"])
    for k in ("river", "burst", "tide", "init"):
        flow(k, "surface", v.get({"river": "v_river", "burst": "v_burst", "tide": "v_est_in", "init": "v_init"}[k]))
    # what carries it: the network, culverts, storage, measures in this run
    if p.get("sewer") or v["v_sewer_in"]:
        node("sewer", "Below-ground drainage network", 2, "net", v["v_sewer_in"], "gullies, pipes and manholes")
        flow("surface", "sewer", v["v_sewer_in"], "gully inflow"); flow("sewer", "surface", v["v_sewer_spill"], "manhole surcharge")
    ms = p.get("measures") or []
    for kind, types in KIND.items():
        here = [m for m in ms if m["type"] in types]
        if here:
            counts = {}
            for m in here: counts[names.get(m["type"], m["type"])] = counts.get(names.get(m["type"], m["type"]), 0) + 1
            node(f"m_{kind[:4].lower()}", kind, 2, "measure", None, "; ".join(f"{n} x{c}" if c > 1 else n for n, c in counts.items()))
    # where it ends up
    node("out", "Outflow from the model area", 3, "fate", v["v_out"], "culvert, outfalls and open boundaries")
    node("soil", "Infiltration losses", 3, "fate", v["v_infil"])
    if v["v_1d_held"]: node("held", "Storage in 1D elements", 3, "fate", v["v_1d_held"], "pipes, tanks and culverts at end of run")
    node("left", "Surface storage at end of run", 3, "fate", v["v_stored"])
    net_out = v["v_sewer_out"] if any(n["id"] == "sewer" for n in N) else 0
    flow("sewer", "out", net_out, "outfall discharge")
    flow("surface", "out", v["v_out"] - net_out); flow("surface", "soil", v["v_infil"]); flow("surface", "left", v["v_stored"])
    flow("surface", "held", v["v_1d_held"])                       # all one-dimensional elements, not only the network
    for n in N:
        if n["kind"] == "measure": E.append(dict(source=n["id"], target="surface", volume=0, label="", link=True))
    total_in = sum(n["volume"] or 0 for n in N if n["kind"] == "in")
    return dict(run=r["run"], area=r["area"], title=f"Water balance: {r['area']}", columns=COLS, nodes=N, flows=E,
                total_in=round(total_in), balance_error_pct=s.get("mb_error_pct"), minutes=p.get("sim", 0) * 60)


def drawio(d):
    """An editable draw.io file: one box per node in its column, arrows labelled with volumes."""
    W, H, GX, GY = 210, 70, 300, 105
    cols = {}; cells = ['<mxCell id="0"/>', '<mxCell id="1" parent="0"/>']
    colour = {"in": "#dae8fc;strokeColor=#6c8ebf", "land": "#d5e8d4;strokeColor=#82b366", "net": "#fff2cc;strokeColor=#d6b656",
              "measure": "#e1d5e7;strokeColor=#9673a6", "fate": "#f5f5f5;strokeColor=#666666"}
    for c, name in enumerate(d["columns"]):
        cells.append(f'<mxCell id="h{c}" value="{escape(name)}" style="text;html=1;fontStyle=1;fontSize=14;align=center;" vertex="1" parent="1">'
                     f'<mxGeometry x="{40 + c * GX}" y="20" width="{W}" height="30" as="geometry"/></mxCell>')
    for n in d["nodes"]:
        k = cols.get(n["col"], 0); cols[n["col"]] = k + 1
        val = f"<b>{escape(n['label'])}</b>" + (f"<br>{n['volume']:,.0f} m³" if n.get("volume") else "") + (f"<br><i>{escape(n['sub'])}</i>" if n.get("sub") else "")
        cells.append(f'<mxCell id="{n["id"]}" value="{escape(val, {chr(34): "&quot;"})}" style="rounded=1;whiteSpace=wrap;html=1;fillColor={colour[n["kind"]]};fontSize=11;" '
                     f'vertex="1" parent="1"><mxGeometry x="{40 + n["col"] * GX}" y="{70 + k * GY}" width="{W}" height="{H}" as="geometry"/></mxCell>')
    vmax = max([f["volume"] for f in d["flows"]] + [1])
    for k, f in enumerate(d["flows"]):
        w = 1 if f.get("link") else round(1.5 + 8 * f["volume"] / vmax, 1)
        lab = "" if f.get("link") else f"{f['volume']:,.0f} m³" + (f" {f['label']}" if f.get("label") else "")
        st = "dashed=1;" if f.get("link") else ""
        cells.append(f'<mxCell id="e{k}" value="{escape(lab)}" style="edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;strokeWidth={w};{st}fontSize=10;" '
                     f'edge="1" parent="1" source="{f["source"]}" target="{f["target"]}"><mxGeometry relative="1" as="geometry"/></mxCell>')
    return ('<mxfile host="UK Flood Sandbox"><diagram name="' + escape(d["title"]) + '"><mxGraphModel><root>' + "".join(cells) +
            "</root></mxGraphModel></diagram></mxfile>")
