import math
"""UK Flood Sandbox scenario core (area-aware).

storm:    user parameters -> hyetograph, inflow series, .inp file for an area
results:  HDF5 -> PNG frames (Web Mercator), statistics, series
"""
import base64, io, json, math
from pathlib import Path
import numpy as np
import areas
import sewer

ROOT = Path(__file__).parent
DATA = ROOT / "data"
STEP_MIN = 5                      # rainfall step (min)
GAUGE_START = "2012-06-28T15:00"  # rain onset on Thunder Thursday (UTC)
MAX_RUN_S = 600                   # warn about runs estimated above 10 minutes
MAX_RUN_HARD_S = 3600             # refuse runs estimated above 60 minutes
GATE_OPEN_H, GATE_OPEN_W = 0.5, 1.0     # m, each gate opening (one per cell along the gate): passes about 2 m3/s
LEAKY_OPEN_H, LEAKY_OPEN_W = 0.5, 1.0     # m, opening under a leaky barrier, one per channel cell (as gates)
QUIET_W = 0.4                     # an hour with no storm, burst or flood wave costs about 40% of a storm hour (measured)
CALIB = ROOT / "runs" / "calibration.json"
DEFAULT_K = 4.5e-4                # seconds per cell per simulated hour (single core, measured in development)

LIMITS = dict(depth=(0, 400), duration=(5, 4320), sim=(0.5, 72.0), base_q=(0, 30), factor=(0.1, 3.0), uplift=(0, 100),
              wave_base=(0, 30), wave_peak=(0, 80), wave_start=(0, 4320), wave_rise=(5, 2880), wave_fall=(5, 4320),
              burst_q=(0.01, 5), burst_start=(0, 4320), burst_dur=(1, 4320), blockage=(0, 95))
RAIN_STEPS = (5, 15, 60)           # minutes per value a custom pattern may use
RIVER_LIMIT = 3000.0              # m3/s, per detected inflow in drawn areas (above the largest UK river floods)
TIDE_LIMITS = dict(tide_hw=(-3, 12), tide_lw=(-8, 5), tide_hw_time=(0, 1440), surge_peak=(0, 3), surge_time=(0, 4320),
                   surge_dur=(30, 2880), slr=(0, 2), river_base=(0, 5000), river_peak=(0, 8000))
PROFILES = ("uniform", "front", "centre", "late", "custom")
RAIN_MAX = 300.0                   # mm/h, the most a custom pattern may hold in one step
INFLOWS = ("none", "base", "gauge2012", "wave")
GAUGE_HOURS = 33                   # length of the 2012 Crag Hall record used by "gauge2012"
SOILS = {  # Horton (max, min mm/h, decay 1/h) for green and garden/mixed cells; assumed values
    "dry": ((40, 5, 4), (15, 2, 4)), "normal": ((20, 3, 4), (8, 1, 4)), "wet": ((5, 2, 2), (2, 0.5, 2)), "sealed": None}
# Ouseburn culvert (Tyne and Wear HER 5046): elliptical, 30 ft wide x 20 ft high
CULVERT_B, CULVERT_D = 9.14, 6.10


# ------------------------------------------------------------------ run-time budget
def k_per_cell():
    try:
        return float(json.loads(CALIB.read_text())["k"])
    except Exception:
        return DEFAULT_K


def effective_cells(A):
    """Deep, permanently wet river cells force short time steps; weight them in the budget."""
    meta = areas.mesh_meta(A)
    frac = meta.get("estuary", {}).get("n_cells", 0) / max(A["n_cells"], 1)
    return A["n_cells"] * (1 + 8 * frac)


def calibrate(cells, sim_h, runtime_s):
    """Update the seconds-per-cell-hour figure from a finished run (moving average)."""
    k_new = runtime_s / max(cells * sim_h, 1)
    k = 0.6 * k_per_cell() + 0.4 * k_new if CALIB.exists() else k_new
    cal = calibration(); cal.update(k=k, last=k_new)               # keep the speed-test settings
    CALIB.parent.mkdir(exist_ok=True); CALIB.write_text(json.dumps(cal, indent=1))


def calibration():
    try:
        return json.loads(CALIB.read_text())
    except Exception:
        return {}


def record_memory(cells, peak_mb):
    """Refine memory per cell from a finished run (moving average)."""
    if not cells or not peak_mb: return
    kb = max(1.0, (peak_mb - 80.0) * 1024 / cells)
    cal = calibration(); old = cal.get("mem_kb_per_cell")
    cal["mem_kb_per_cell"] = round(0.7 * old + 0.3 * kb * 1.3, 2) if old else round(kb * 1.3, 2)
    CALIB.parent.mkdir(exist_ok=True); CALIB.write_text(json.dumps(cal, indent=1))


def effective_hours(q):
    """Simulated hours weighted by cost: storm (and the hour after it), burst and flood-wave hours count fully,
    hours with only steady flows count QUIET_W. Tidal areas are always active."""
    if q.get("estuary") or q.get("inflow") == "gauge2012":
        return q["sim"]
    t = np.arange(int(round(q["sim"] * 60 / STEP_MIN))) * STEP_MIN
    act = np.zeros(len(t), bool)
    if q.get("depth", 0) > 0:
        act |= t < q["duration"] + 60
    if q.get("burst"):
        act |= (t >= q["burst_start"]) & (t < q["burst_start"] + q["burst_dur"] + 60)
    if any(r["mode"] == "recorded" for r in q.get("rivers", [])):
        return q["sim"]                          # a measured hydrograph changes throughout
    if q.get("inflow") == "wave" or any(r["mode"] == "wave" for r in q.get("rivers", [])):
        act |= (t >= q["wave_start"]) & (t < q["wave_start"] + q["wave_rise"] + q["wave_fall"] + 60)
    return float((act.sum() + QUIET_W * (~act).sum()) * STEP_MIN / 60)


def estimate_s(A, hours):
    """Seconds for a run of this many effective hours (see effective_hours)."""
    return 5 + k_per_cell() * effective_cells(A) * hours


# ------------------------------------------------------------------ storm
def _cdf(profile, x):
    """Cumulative rainfall fraction at normalised time x (0..1)."""
    x = np.clip(x, 0, 1)
    if profile == "uniform":
        return x
    m = dict(front=0.25, centre=0.5, late=0.75)[profile]
    return np.where(x < m, x ** 2 / m, 1 - (1 - x) ** 2 / (1 - m))


MEASURE_TYPES = {"wall": "Flood wall", "embankment": "Embankment", "barrier": "Demountable barrier", "basin": "Storage basin",
                 "permeable": "Permeable surface", "raingarden": "Rain garden", "swale": "Swale", "trees": "Tree planting",
                 "kerb": "Raised kerb", "deepen": "Channel deepening", "greenroof": "Green roofs",
                 "tank": "Storage tank", "pump": "Pump", "gate": "Flood gate", "leaky": "Leaky barrier",
                 "debris": "Woody debris dam", "reconnect": "Floodplain reconnection", "hedge": "Hedge or buffer strip",
                 "soil": "Soil management", "blueroof": "Blue roofs", "butts": "Water butts",
                 "pond": "Retention pond or wetland", "trench": "Infiltration trench",
                 "resist": "Flood doors and guards", "recover": "Resilient repairs", "pfrbld": "Property resilience for one building",
                 "culvup": "Culvert upsizing", "daylight": "De-culverting", "beaver": "Beavers",
                 "wcross": "Cross-slope woodland", "wflood": "Floodplain woodland", "wripar": "Riparian woodland",
                 "offline": "Offline storage area", "raf": "Run-off attenuation feature", "gully": "Gully blocking",
                 "remeander": "River restoration", "saltmarsh": "Saltmarsh and mudflat restoration",
                 "seagrass": "Submerged aquatic vegetation", "realign": "Managed realignment", "nourish": "Beach nourishment or dunes"}
AREA_TYPES = {"basin", "permeable", "raingarden", "trees", "deepen", "greenroof", "soil", "blueroof", "butts", "pond",
              "resist", "recover", "pfrbld", "wflood", "offline", "saltmarsh", "seagrass", "nourish"}
# Property flood resilience (CIRIA C790): resistance keeps water out up to a height (the Environment Agency says PFR
# is generally designed for no more than 600 mm, beyond which holding water back risks the structure); recoverability
# limits the damage once water is in (the reduction is the user's estimate: no per-flood figure is established)
PFR_MAX_HEIGHT = 0.6
ROOF_TYPES = ("greenroof", "blueroof", "butts")      # measures that change what runs off the roofs they cover
POINT_TYPES = {"tank", "pump", "culvup", "daylight"}   # culvert measures: a click on the culvert                # a pump has two points: intake, then discharge (or one: out of the area)
# land-cover tags given to cells covered by surface measures: Horton (max, min mm/h, decay 1/h) at "normal"
# ground, Manning n. Indicative values for well-maintained features, scaled with the ground condition.
SUDS = {"perm": ((150, 40, 3), 0.015), "raing": ((200, 50, 3), 0.10), "swale": ((100, 20, 3), 0.06), "wood": ((120, 25, 3), 0.12),
        # hedges: Chow (1959) medium to dense brush in summer, normal n 0.10; grass buffer strips: high grass, upper
        # n 0.05. Infiltration assumed, as for the other measures: hedges as woodland, buffer strips between that
        # and ordinary grass
        "hedge": ((120, 25, 3), 0.10), "buffer": ((60, 10, 3), 0.05),
        # soil management (less compaction, more organic matter, cover crops): soaks up more than ordinary grass,
        # roughness as ordinary grass; assumed values, as above
        "soil": ((45, 7, 3), 0.035),
        # retention ponds hold permanent water (barely any infiltration); wetlands as well, but with vegetation:
        # Chow (1959) very weedy reaches, normal n 0.10. Infiltration trenches: gravel over native soil, assumed
        # as rain gardens
        "pond": ((0.1, 0.1, 1), 0.035), "wetl": ((0.1, 0.1, 1), 0.10), "trench": ((200, 50, 3), 0.03),
        # floodplain woodland: Chow (1959) dense willows in summer, normal n 0.15; infiltration as woodland
        "fwood": ((120, 25, 3), 0.15)}
TRENCH_VOIDS = 0.3                     # share of a gravel trench's volume that holds water
SOIL_SCALE = {"dry": 1.3, "normal": 1.0, "wet": 0.5}
# ground types of the 2D cells that measures and 1D links may use (open ground, the channel and every ground cover a
# measure can give): one list, so a new ground cover only has to be added here
OPEN_TAGS = ("mixed", "green", "paved", "chan", "perm", "raing", "swale", "wood", "hedge", "buffer", "soil", "pond", "wetl",
             "trench", "fwood")
# Woody debris dams: wood packed into the channel down to the bed, modelled as a band of rough ground across the
# channel and floodplain. Manning n by density, chosen within the 0.086-1.426 range calibrated for channel-spanning
# barriers in HEC-RAS (judgement within that range, not a calibration of their own).
DEBRIS_N = {"loose": 0.15, "medium": 0.4, "dense": 0.8}


def check_measures(A, ms):
    """User-placed defences: [{type, pts [[x, y] BNG], height | depth, width}]. Returns a clean list."""
    from shapely.geometry import Polygon, LineString
    out, poly = [], Polygon(A["poly_bng"]).buffer(A["H"])
    for m in (ms or [])[:60]:
        t = m.get("type")
        if t not in MEASURE_TYPES: continue
        try:
            pts = [[float(x), float(y)] for x, y in (m.get("pts") or [])][:500]
        except (TypeError, ValueError):
            continue
        if len(pts) < (3 if t in AREA_TYPES else (1 if t in POINT_TYPES else 2)): continue
        from shapely.geometry import Point as _Pt
        g = Polygon(pts) if t in AREA_TYPES else (_Pt(pts[0]) if t in POINT_TYPES else LineString(pts))
        if not g.is_valid or not g.intersects(poly): continue
        c = dict(type=t, name=str(m.get("name") or MEASURE_TYPES[t])[:60], pts=pts)
        try:
            if m.get("cost") not in (None, ""): c["cost"] = max(0.0, float(m["cost"]))
        except (TypeError, ValueError):
            pass
        lim = lambda k, d, lo, hi: float(min(max(float(m.get(k, d)), lo), hi))
        if t == "basin":
            c["depth"] = lim("depth", 1.5, 0.2, 5.0); c["bund"] = lim("bund", 0.0, 0.0, 3.0)
        elif t == "raingarden": c["depth"] = lim("depth", 0.2, 0.05, 0.5)
        elif t == "swale": c["depth"] = lim("depth", 0.3, 0.1, 1.0); c["width"] = lim("width", 4.0, 2.0, 15.0)
        elif t == "kerb": c["height"] = lim("height", 0.2, 0.05, 0.5)
        elif t == "deepen": c["depth"] = lim("depth", 0.5, 0.1, 3.0)
        elif t == "greenroof": c["retention"] = lim("retention", 15.0, 5.0, 40.0)
        elif t == "blueroof":       # storage (mm over the roof) and the outlet's release rate (mm/h); assumed defaults
            c["storage"] = lim("storage", 50.0, 10.0, 150.0); c["release"] = lim("release", 5.0, 0.5, 30.0)
        elif t == "pond":           # storage above the permanent water level
            c["kind"] = m.get("kind") if m.get("kind") in ("pond", "wetland") else "pond"; c["depth"] = lim("depth", 1.0, 0.2, 3.0)
        elif t == "trench":         # a gravel-filled trench: its depth and width
            c["depth"] = lim("depth", 1.0, 0.3, 3.0); c["width"] = lim("width", 1.0, 0.5, 3.0)
        elif t == "resist": c["height"] = lim("height", PFR_MAX_HEIGHT, 0.1, PFR_MAX_HEIGHT)
        elif t == "pfrbld":         # fitted to one added (IFC or scanned) building: its id and footprint
            c["bid"] = str(m.get("bid", ""))[:80]
            c["doors"] = m.get("doors") if m.get("doors") in ("asbuilt", "flooddoor", "guard") else "asbuilt"
            c["guard"] = lim("guard", PFR_MAX_HEIGHT, 0.1, PFR_MAX_HEIGHT)
            c["window_guard"] = lim("window_guard", 0.0, 0.0, PFR_MAX_HEIGHT)
            c["airbrick_covers"] = bool(m.get("airbrick_covers")); c["wall_sealant"] = bool(m.get("wall_sealant"))
            c["pump_lps"] = lim("pump_lps", 0.0, 0.0, 20.0); c["nrv"] = bool(m.get("nrv"))
            df = m.get("door_fits") if isinstance(m.get("door_fits"), dict) else {}
            c["door_fits"] = {str(k)[:120]: v for k, v in list(df.items())[:50] if v in ("asbuilt", "flooddoor", "guard")}
        elif t == "culvup":         # the culvert's new size
            c["shape"] = m.get("shape") if m.get("shape") in ("circular", "box") else "box"
            c["width"] = lim("width", 2.0, 0.3, 10.0); c["height"] = lim("height", 1.5, 0.3, 6.0)
        elif t == "beaver":         # beavers on a stretch of river: how many dams, how high, how leaky, which layout
            c["density"] = lim("density", BEAVER_DENSITY, 0.1, 30.0); c["height"] = lim("height", BEAVER_HEIGHT, 0.1, 2.0)
            c["leak"] = lim("leak", BEAVER_LEAK, 0.0, LEAKY_OPEN_H); c["seed"] = int(lim("seed", 1, 0, 1e6))
            c["wood_weight"] = lim("wood_weight", BEAVER_WOOD_WEIGHT, 0.0, 1.0)
            c["dams"] = beaver_dams(A, c) if A.get("dir") else []
        elif t in ("wcross", "wripar"):   # woodland strips: across the slope, or along the banks
            c["width"] = lim("width", 20.0 if t == "wcross" else 10.0, 3.0, 100.0)
        elif t == "offline":        # bunded storage beside the river, filled over a lower inlet on the river side
            c["bund"] = lim("bund", 1.5, 0.3, 5.0); c["inlet"] = lim("inlet", 0.5, 0.0, 4.0)
            c["inlet_width"] = lim("inlet_width", 10.0, 2.0, 50.0)
            if c["inlet"] >= c["bund"]: c["inlet"] = c["bund"] * 0.5
        elif t == "raf":            # a bund across a run-off path, a pipe through its foot
            c["height"] = lim("height", 1.0, 0.2, 3.0); c["pipe"] = lim("pipe", 0.15, 0.05, LEAKY_OPEN_H)
            c["dams"] = [dict(type="leaky", beaver=True, single=True, pts=c["pts"], height=c["height"], gap=c["pipe"],
                              pipe=c["pipe"], above=0.0, at=0.0)]
        elif t == "gully":          # small dams along a gully or ditch
            c["spacing"] = lim("spacing", 20.0, 5.0, 200.0); c["height"] = lim("height", 0.3, 0.1, 1.5)
            c["leak"] = lim("leak", 0.05, 0.0, LEAKY_OPEN_H); c["dams"] = gully_dams(A, c)
        elif t in ("saltmarsh", "seagrass"):   # vegetation over the estuary: rougher reaches in its 1D model
            c["n"] = lim("n", COAST_N[t], 0.02, 0.2)
        elif t == "realign":        # managed realignment: a breach in a defence, lowered to the ground behind it
            c["width"] = lim("width", 20.0, 5.0, 200.0); c["depth"] = lim("depth", 5.0, 0.1, 10.0)
        elif t == "nourish":        # beach nourishment or dunes: the ground raised over an area
            c["height"] = lim("height", 1.0, 0.1, 5.0)
        elif t == "remeander":      # a new, winding course for the river between two points on it
            c["width"] = lim("width", 3.0, 0.5, 30.0); c["depth"] = lim("depth", 1.0, 0.3, 5.0)
            c["block_old"] = bool(m.get("block_old", True))
            c["dams"] = remeander_plug(A, c) if (c["block_old"] and A.get("dir")) else []
        elif t == "daylight":       # the open stream's real width and bank height above its bed
            c["width"] = lim("width", 2.0, 0.5, 20.0); c["depth"] = lim("depth", 1.0, 0.3, 5.0)
        elif t == "recover": c["reduction"] = lim("reduction", 30.0, 0.0, 80.0)          # % less damage once water is in
        elif t == "butts": c["litres"] = lim("litres", 200.0, 50.0, 5000.0)    # per building, empty at the start
        elif t in ("permeable", "trees"): pass
        elif t == "tank":
            c["volume"] = lim("volume", 500.0, 10.0, 50000.0); c["inflow"] = lim("inflow", 0.2, 0.01, 5.0); c["depth"] = lim("depth", 3.0, 1.0, 8.0)
            c["pts"] = pts[:1]
        elif t == "pump":
            c["rate"] = lim("rate", 0.2, 0.01, 10.0); c["start"] = lim("start", 0.3, 0.05, 2.0); c["pts"] = pts[:2]
        elif t == "leaky":
            # Countryside Stewardship indicative design: top log on the bank top, lower logs halfway between bed and
            # bank top. above: top above the lower bank (m); gap: opening under it (m), 0 = half the bank height
            c["above"] = lim("above", 0.3, 0.0, 1.0)
            c["gap"] = lim("gap", 0.0, 0.0, 1.5) if m.get("gap") not in (None, "") else 0.0
        elif t == "hedge":
            c["kind"] = m.get("kind") if m.get("kind") in ("hedge", "buffer") else "hedge"
            c["width"] = lim("width", 3.0 if c["kind"] == "hedge" else 10.0, 1.0, 30.0)
        elif t == "reconnect":
            c["depth"] = lim("depth", 0.5, 0.1, 3.0); c["width"] = lim("width", 8.0, 4.0, 30.0)
        elif t == "debris":
            c["density"] = m.get("density") if m.get("density") in DEBRIS_N else "medium"
            c["width"] = lim("width", 5.0, 2.0, 20.0)                      # length along the stream (m)
        elif t == "gate":
            c["height"] = lim("height", 1.2, 0.2, 6.0)
            c["mode"] = m.get("mode") if m.get("mode") in ("time", "level", "open", "closed") else "time"
            c["close_min"] = lim("close_min", 30.0, 0.0, 2880.0); c["close_level"] = lim("close_level", 0.3, 0.05, 5.0)
        else:
            c["height"] = float(min(max(float(m.get("height", 1.0)), 0.2), 6.0))
            if t == "embankment": c["width"] = float(min(max(float(m.get("width", 10.0)), 4.0), 40.0))
        out.append(c)
    return out


def apply_measures(A, vxy, vz, measures, is_tidal_vertex=None, chan_vertex=None):
    """Raise or lower mesh vertex heights for user defences (vz edited in place and returned).
    Walls and barriers: vertices within 0.75 cell of the line raised to ground + height. Embankments: a crest of
    the given width at ground + height with 1-in-3 side slopes. Basins: a level floor `depth` below the lowest
    ground on the outline's edge, so the basin holds its area times its depth on any slope, with an optional bund
    just outside it. River (estuary) vertices are never changed."""
    import shapely
    from shapely.geometry import Polygon, LineString
    H = A["H"]
    pts = shapely.points(vxy[:, 0], vxy[:, 1])
    ground = vz.copy()
    measures = [d for m in measures for d in ((m.get("dams", []) + ([m] if m["type"] == "remeander" else []))
                                              if m["type"] in DAM_TYPES else [m])]                     # their dams
    for m in measures:
        if m["type"] in ("permeable", "trees", "greenroof", "tank", "pump", "debris", "hedge", "soil", "blueroof", "butts", "resist", "recover", "pfrbld", "culvup", "daylight",
                         "wcross", "wripar", "wflood", "remeander", "saltmarsh", "seagrass"):
            continue                                   # surface, roof or 1D changes only, no change in ground level
        if m["type"] in ("raingarden", "deepen"):
            g = Polygon(m["pts"]); inside = shapely.contains(g, pts)
            if m["type"] == "deepen" and chan_vertex is not None:
                inside &= chan_vertex                  # only the river channel itself is deepened
            vz[inside] = np.minimum(vz[inside], ground[inside] - m["depth"])
            continue
        if m["type"] == "nourish":                          # sand added: the ground raised by `height`
            inside = shapely.contains(Polygon(m["pts"]), pts)
            vz[inside] = np.maximum(vz[inside], ground[inside] + m["height"]); continue
        if m["type"] in ("reconnect", "realign"):
            # floodplain reconnection: the bank along the line lowered by up to `depth` across `width`, never below
            # the lowest ground beside it in that band (no ditch), and never the river channel itself
            g = LineString(m["pts"]); d = shapely.distance(g, pts)
            near = d <= max(m["width"] / 2, H * 0.75)
            land = near & ~chan_vertex if chan_vertex is not None else near
            if land.any():
                floor = ground[land].min()
                vz[land] = np.minimum(vz[land], np.maximum(ground[land] - m["depth"], floor))
            continue
        if m["type"] == "swale":
            g = LineString(m["pts"]); d = shapely.distance(g, pts)
            near = d <= max(m["width"] / 2, H * 0.75)
            vz[near] = np.minimum(vz[near], ground[near] - m["depth"] * np.clip(1 - d[near] / (m["width"] / 2 + H), 0.3, 1))
            continue
        if m["type"] == "trench":
            # the water its gravel holds, spread over the band of model cells it lies in (a trench is narrower
            # than a cell): the ground there lowered by depth x voids x width / band
            g = LineString(m["pts"]); d = shapely.distance(g, pts); band = 2 * max(m["width"] / 2, H * 0.75)
            near = d <= band / 2
            vz[near] = np.minimum(vz[near], ground[near] - m["depth"] * TRENCH_VOIDS * m["width"] / band)
            continue
        if m["type"] == "offline":
            # a bund round the area, lower at an inlet on the side nearest the river: it fills only once the river
            # rises over the inlet, and drains back over it as the river falls
            g = Polygon(m["pts"]); inside = shapely.contains(g, pts)
            d = shapely.distance(g.exterior, pts); ring = (~inside) & (d <= H * 1.2)
            if not ring.any():
                continue
            vz[ring] = np.maximum(vz[ring], ground[ring] + m["bund"])
            ri = np.nonzero(ring)[0]
            if chan_vertex is not None and chan_vertex.any():
                from scipy.spatial import cKDTree
                dd = cKDTree(vxy[chan_vertex]).query(vxy[ri])[0]; at_ = vxy[ri[np.argmin(dd)]]
            else:
                at_ = vxy[ri[np.argmin(ground[ri])]]                     # no river: the lowest side
            inl = ri[((vxy[ri] - at_) ** 2).sum(1) <= (m["inlet_width"] / 2) ** 2]
            vz[inl] = ground[inl] + m["inlet"]
            continue
        if m["type"] in ("basin", "pond"):
            g = Polygon(m["pts"]); inside = shapely.contains(g, pts)
            if not inside.any():
                continue
            d = shapely.distance(g.exterior, pts); ring = (~inside) & (d <= H * 1.2)
            spill = ground[ring].min() if ring.any() else ground[inside].min()      # where water would first spill out
            vz[inside] = np.minimum(vz[inside], spill - m["depth"])                 # level floor: holds area x depth
            if m.get("bund", 0) > 0:
                vz[ring] = np.maximum(vz[ring], ground[ring] + m["bund"])
            continue
        g = LineString(m["pts"]); d = shapely.distance(g, pts)
        if m["type"] == "leaky":
            near = d <= H * 0.75
            if not near.any():
                continue
            m.update(leaky_levels(m, vxy[near], ground[near]))
            if m.get("single"):                              # a single pipe at the lowest point along the bund
                k_ = np.argmin(ground[near]); m["low_at"] = float(g.project(shapely.Point(*vxy[near][k_])))
            vz[near] = np.maximum(vz[near], m["crest"])     # openings under it are 1D links (_structures)
            continue
        if m["type"] == "embankment":
            half, slope = m["width"] / 2, 3.0
            near = d <= half + m["height"] * slope
            vz[near] = np.maximum(vz[near], ground[near] + m["height"] - np.maximum(d[near] - half, 0) / slope)
        else:                                          # wall, barrier, raised kerb, gate (its openings are 1D links)
            near = d <= H * 0.75
            vz[near] = np.maximum(vz[near], ground[near] + m["height"])
    for m in measures:                                       # river restoration: the new course, cut last as well
        if m["type"] == "remeander": vz = daylight(vxy, vz, ground, dict(pts=m["pts"]), m, H, A["X0"], A["Y1"])
    dls = [m for m in measures if m["type"] == "daylight"]
    if dls and A.get("dir"):                                 # de-culverting last: it cuts through what is built over
        cl = culvert_list(A)
        for m in dls:
            c = nearest_culvert(A, m["pts"][0], cl)
            if c: vz = daylight(vxy, vz, ground, c, m, H, A["X0"], A["Y1"])
    if is_tidal_vertex is not None:
        vz[is_tidal_vertex] = ground[is_tidal_vertex]
    return vz


CULVERT_REACH = 25.0     # m: a culvert measure applies to the nearest culvert within this distance of the click


def culvert_list(A):
    f = Path(A["dir"]) / "cache" / "mesh_meta.json"
    return json.loads(f.read_text()).get("culvert_list", []) if f.exists() else []


def nearest_culvert(A, pt, cl=None):
    """The culvert (from the area's list) nearest a clicked point, if within CULVERT_REACH."""
    from shapely.geometry import LineString, Point
    best = min(((LineString(c["pts"]).distance(Point(pt)), c) for c in (cl if cl is not None else culvert_list(A)) if len(c["pts"]) >= 2),
               key=lambda x: x[0], default=None)
    return best[1] if best and best[0] <= CULVERT_REACH else None


CHANNEL_LINK_MAX = 1.0   # m2, largest exchange opening at each end of a new river course
# lateral weirs along an opened or new stream: coefficient (as the building doors' weirs), exchange opening of the
# node above each (m2), crest length (m), and whether they only spill out of the stream (YES) or work both ways (NO).
# A new river course uses two-way weirs: stable both on a free-flowing synthetic valley and on the drowned backwater
# reach of the preset. De-culverted streams spill one way: two-way, the de-culverting test on that backwater reach
# had a balance error of 1.5%, so floodplain water returns over the surface to their ends.
BANK_WEIR_CD, BANK_LINK, BANK_WEIR_LEN = 1.6, 0.5, 5.0
BANK_WEIR_FLAP = "YES"
DAYLIGHT_N = 0.035   # Manning n of the opened stream: between Chow's clean straight (0.030) and clean winding (0.040)


def daylight_route(c, ground_at, H):
    """Stream bed at each end of a culvert's route: the lowest ground within 1.5 cells (where the stream comes out)."""
    return ground_at(c["pts"][0], 1.5 * H), ground_at(c["pts"][-1], 1.5 * H)


def daylight(vxy, vz, ground, c, m, H, X0, Y1):
    """De-culverting, on the surface: every cell the route passes through (a channel one cell wide, whatever the
    cell size) brought down to the top of the new stream's banks, bed + depth, the bed falling evenly from one end
    to the other. The stream itself, at its real width, is a 1D open channel beneath (_structures)."""
    import shapely
    from shapely.geometry import LineString
    g = LineString(c["pts"])
    def ground_at(p, r):
        r2 = ((vxy - np.asarray(p)) ** 2).sum(1)
        return float(ground[r2 <= r * r].min()) if (r2 <= r * r).any() else float(ground[np.argmin(r2)])
    zu, zd = daylight_route(c, ground_at, H)
    cells = set()
    for f in np.linspace(0, 1, max(2, int(g.length / (H / 4)) + 1)):
        p = g.interpolate(f, normalized=True); cells.add((int((Y1 - p.y) // H), int((p.x - X0) // H)))
    jv = np.floor((Y1 - vxy[:, 1]) / H + 1e-6).astype(int); iv = np.floor((vxy[:, 0] - X0) / H + 1e-6).astype(int)
    near = np.zeros(len(vxy), bool)
    for dj in (0, -1):                                       # a vertex is a corner of the cells to its south-east..
        for di in (0, -1):
            near |= np.array([(a + dj, b + di) in cells for a, b in zip(jv, iv)])
    if not near.any(): return vz
    s_ = shapely.line_locate_point(g, shapely.points(vxy[near]), normalized=True)
    vz[near] = np.minimum(vz[near], zu + (zd - zu) * s_ + m["depth"])
    return vz


# Beavers: defaults from the literature where it gives one, all changeable. Dam density: catchment averages of 0.4 to
# 1.6 dams per km in Great Britain, locally up to 30 (Graham et al. 2020, Eur J Wildl Res 66:42, doi:10.1007/s10344-
# 020-01379-w); 1.0 here. Dam height: four dams in a Scottish beaver site were 0.55 to 0.97 m high (Needham, Beaver
# Trust); 0.6 here. Leakage: no figure found; an opening of 0.1 m at the dam's foot per channel cell is assumed.
# Dams are modelled as leaky weirs (weirs with an opening through them), as Jackson, Puttock et al. (EGU 2024) did
# in HEC-RAS, and placed where dam-building is likelier: gentle and narrow reaches (two of the factors of the Beaver
# Dam Capacity model), at random with a seed so a layout can be repeated or varied.
BEAVER_DENSITY, BEAVER_HEIGHT, BEAVER_LEAK = 1.0, 0.6, 0.1
DAM_TYPES = ("beaver", "raf", "gully", "remeander")
# Coast and estuary: Manning n of reaches of the estuary's 1D model under saltmarsh and mudflats, or under submerged
# vegetation (seagrass). No figure from the evidence directory; these defaults are assumptions, set by the user.
COAST_N = {"saltmarsh": 0.06, "seagrass": 0.04}   # measures made of (or including) dams built up from the ground


def remeander_plug(A, m):
    """River restoration: a plug across the old channel a little way downstream of where the new course leaves it
    (towards where it rejoins), as high as the new course's banks and watertight, so the river takes the new course
    and the old one is left as a backwater."""
    H, X0, Y1 = A["H"], A["X0"], A["Y1"]
    mesh = np.load(Path(A["dir"]) / "cache" / "mesh.npz"); cj = np.argwhere(mesh["is_chan"] & mesh["keep"])
    if not len(cj): return []
    a, e = np.asarray(m["pts"][0], float), np.asarray(m["pts"][-1], float)
    ja, ia = (Y1 - a[1]) / H - .5, (a[0] - X0) / H - .5
    near = cj[((cj - [ja, ia]) ** 2).sum(1) < 36]                   # old channel cells within 6 cells of the start
    if len(near) < 3: return []
    d = np.linalg.eigh(np.cov((near - near.mean(0)).T))[1][:, -1]    # its direction, in (row, col)
    t = np.array([d[1], -d[0]])                                      # as (east, north)
    if np.dot(t, e - a) < 0: t = -t                                  # pointing towards where the new course rejoins
    c_ = a + t * 2 * H; nx, ny = -t[1], t[0]; half = 3 * H
    return [dict(type="leaky", beaver=True, pts=[[c_[0] - nx * half, c_[1] - ny * half], [c_[0] + nx * half, c_[1] + ny * half]],
                 height=m["depth"], gap=0.0, above=0.0, at=0.0)]


def gully_dams(A, m):
    """Gully blocking: a small dam across the gully every `spacing` metres along the line drawn."""
    from shapely.geometry import LineString
    H = A.get("H", 5.0); g = LineString(m["pts"]); out = []
    for s in np.arange(m["spacing"] / 2, g.length, m["spacing"]):
        p = g.interpolate(s); a = g.interpolate(min(s + 1, g.length)); b = g.interpolate(max(s - 1, 0))
        tx, ty = a.x - b.x, a.y - b.y; n_ = np.hypot(tx, ty) or 1; nx, ny = -ty / n_, tx / n_; half = 2 * H
        out.append(dict(type="leaky", beaver=True, pts=[[p.x - nx * half, p.y - ny * half], [p.x + nx * half, p.y + ny * half]],
                        height=m["height"], gap=m["leak"], above=0.0, at=round(float(s), 1)))
    return out
# Woody cover beside the river, as in the Beaver Forage Index (Graham et al. 2020): how much of the ground within 10 m
# (streamside) and 40 m (riparian) of the banks, over 50 m up and down the river, is woodland or scrub. From the
# trees the 3D view finds in the LiDAR surface model (each taken as a crown of BEAVER_CROWN m radius, assumed) and
# OpenStreetMap woods and scrub. Weighted by BEAVER_WOOD_WEIGHT (0: woodland ignored; 1: no woody cover, no dams).
BEAVER_STREAMSIDE, BEAVER_RIPARIAN, BEAVER_CROWN, BEAVER_WOOD_WEIGHT = 10.0, 40.0, 3.0, 0.75


def woody_cover(A):
    """A function (x, y arrays in BNG) -> True where woodland or scrub: LiDAR trees from the 3D scene, if it has been
    built, and OpenStreetMap natural=wood/scrub polygons. Also returns which sources were found."""
    from scipy.spatial import cKDTree
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    import shapely
    from pyproj import Transformer
    d = Path(A["dir"]); used = []
    tree = None; sc = d / "cache" / "scene.json"
    if sc.exists():
        try:
            t = json.loads(sc.read_text()).get("trees") or []
            if t: tree = cKDTree([[A["X0"] + x, A["Y1"] - z] for x, z, *_ in t]); used.append("LiDAR trees")
        except Exception: tree = None
    woods = []
    try:
        tf = Transformer.from_crs(4326, 27700, always_xy=True).transform
        for e in json.loads((d / "data" / "osm.json").read_text())["elements"]:
            g_, tg = e.get("geometry"), e.get("tags", {})
            if e["type"] == "way" and g_ and tg.get("natural") in ("wood", "scrub") or (e["type"] == "way" and g_ and tg.get("landuse") == "forest"):
                xs, ys = tf([q_["lon"] for q_ in g_], [q_["lat"] for q_ in g_])
                if len(xs) > 3: woods.append(Polygon(list(zip(xs, ys))).buffer(0))
    except Exception:
        woods = []
    wood = unary_union(woods) if woods else None
    if wood is not None: used.append("OpenStreetMap woods")
    def is_woody(x, y):
        x, y = np.asarray(x, float), np.asarray(y, float); out = np.zeros(x.shape, bool)
        if tree is not None: out |= tree.query(np.c_[x, y], distance_upper_bound=BEAVER_CROWN)[0] <= BEAVER_CROWN
        if wood is not None: out |= shapely.contains_xy(wood, x, y)
        return out
    return is_woody, used


def beaver_dams(A, m):
    """Dam lines for beavers on the stretch drawn: as many as the density gives (at least one), across the channel
    at points chosen at random, weighted towards gentle, narrow reaches, at least three cells apart."""
    from shapely.geometry import LineString
    import rasterio
    H, X0, Y1 = A["H"], A["X0"], A["Y1"]
    mesh = np.load(Path(A["dir"]) / "cache" / "mesh.npz"); ch = mesh["is_chan"] & mesh["keep"]
    with rasterio.open(Path(A["dir"]) / "data" / "dtm.tif") as ds:
        dtm = ds.read(1).astype(float); T = ds.transform
    def bed(x, y):                                           # lowest ground within a cell of the point
        r, c = rasterio.transform.rowcol(T, x, y); r0, c0 = max(r - int(H), 0), max(c - int(H), 0)
        w = dtm[r0:r + int(H) + 1, c0:c + int(H) + 1]; w = w[np.isfinite(w)]
        return float(w.min()) if w.size else np.nan
    def chan(x, y):
        j, i = int((Y1 - y) // H), int((x - X0) // H)
        return 0 <= j < ch.shape[0] and 0 <= i < ch.shape[1] and bool(ch[j, i])
    g = LineString(m["pts"]); L = g.length; cand = []
    is_woody, m["wood_sources"] = woody_cover(A) if m.get("wood_weight", BEAVER_WOOD_WEIGHT) > 0 else (None, [])
    for s in np.arange(H, L - H + 1e-9, H):
        p = g.interpolate(s); a = g.interpolate(min(s + H, L)); b = g.interpolate(max(s - H, 0))
        tx, ty = a.x - b.x, a.y - b.y; nrm = np.hypot(tx, ty) or 1; nx, ny = -ty / nrm, tx / nrm
        if not any(chan(p.x + nx * k * H, p.y + ny * k * H) for k in (-1, 0, 1)): continue
        width = H * sum(chan(p.x + nx * k * H, p.y + ny * k * H) for k in range(-6, 7))
        zb_, za_ = bed(b.x, b.y), bed(a.x, a.y)
        grad = abs(za_ - zb_) / max(np.hypot(a.x - b.x, a.y - b.y), 1.0) if np.isfinite(za_ + zb_) else 0.05
        score = 1.0 / (1 + grad / 0.02) / (1 + width / 10.0)
        if is_woody is not None:                             # woody cover beside the banks, 50 m up and down
            ww = m.get("wood_weight", BEAVER_WOOD_WEIGHT); tx_, ty_ = -ny, nx; cov = []
            for far in (BEAVER_STREAMSIDE, BEAVER_RIPARIAN):
                al = np.arange(-50, 51, 5.0); off = np.arange(width / 2 + 1, width / 2 + far + 1e-9, 2.0)
                A_, O_ = np.meshgrid(al, off); A_, O_ = A_.ravel(), O_.ravel()
                xs = np.r_[p.x + tx_ * A_ + nx * O_, p.x + tx_ * A_ - nx * O_]
                ys = np.r_[p.y + ty_ * A_ + ny * O_, p.y + ty_ * A_ - ny * O_]
                cov.append(float(is_woody(xs, ys).mean()))
            score *= (1 - ww) + ww * (0.5 * cov[0] + 0.5 * cov[1])
        cand.append((s, p.x, p.y, nx, ny, width, score))
    n = max(1, int(round(L / 1000.0 * m["density"])))
    rng = np.random.default_rng(m["seed"]); out = []
    cand = [c for c in cand if c[-1] > 0]                  # no woody cover at all with full weight: no dams there
    while cand and len(out) < n:
        w_ = np.array([c[-1] for c in cand]); k = rng.choice(len(cand), p=w_ / w_.sum())
        s, x, y, nx, ny, width, _ = cand[k]
        half = width / 2 + 2 * H                               # across the channel and onto both banks
        out.append(dict(type="leaky", beaver=True, pts=[[x - nx * half, y - ny * half], [x + nx * half, y + ny * half]],
                        height=m["height"], gap=m["leak"], above=0.0, at=round(float(s), 1)))
        cand = [c for c in cand if abs(c[0] - s) >= 3 * H]
    return sorted(out, key=lambda d: d["at"])


def leaky_levels(m, xy, z):
    """Levels of a leaky barrier from the ground along its line: the lower of the two bank tops (the ground at the
    line's ends), the bed (lowest ground), the crest (bank top + above) and the gap under it (half the bank height
    unless set). xy, z: points near the line and their ground heights."""
    a, b = np.asarray(m["pts"][0]), np.asarray(m["pts"][-1])
    za = z[np.argmin(((xy - a) ** 2).sum(1))]; zb = z[np.argmin(((xy - b) ** 2).sum(1))]
    bank, bed = float(min(za, zb)), float(z.min())
    if m.get("beaver"):                                  # a beaver dam: built up from the bed, leaking at its foot
        crest = bed + m["height"]
        return dict(bank=round(crest, 3), bed=round(bed, 3), crest=round(crest, 3), gap_used=round(float(m.get("gap", 0.0)), 3))
    gap = m.get("gap") or max(0.1, (bank - bed) / 2)
    return dict(bank=round(bank, 3), bed=round(bed, 3), crest=round(bank + m.get("above", 0.3), 3),
                gap_used=round(float(min(gap, max(bank - bed, 0.1))), 3))


def validate(A, p):
    """Normalise and check user parameters for area A. Returns (params, warnings) or raises ValueError."""
    g = lambda k, d=None: p.get(k, d)
    F = A["features"]
    q = dict(area=A["id"], depth=float(g("depth", 30)), duration=int(g("duration", 60)), profile=g("profile", "centre"),
             uplift=float(g("uplift", 0)), inflow=g("inflow", "base" if F.get("river_inflow") else "none"),
             base_q=float(g("base_q", 0.5)), factor=float(g("factor", 1.0)), wave_base=float(g("wave_base", 0.5)),
             wave_peak=float(g("wave_peak", 15)), wave_start=float(g("wave_start", 0)), wave_rise=float(g("wave_rise", 45)),
             wave_fall=float(g("wave_fall", 120)), burst=bool(g("burst", False)), burst_lat=g("burst_lat"),
             burst_lng=g("burst_lng"), burst_q=float(g("burst_q", 0.3)), burst_start=float(g("burst_start", 0)),
             burst_dur=float(g("burst_dur", 60)), blockage=float(g("blockage", 0)), soil=g("soil", "normal"),
             sim=float(g("sim", 3.0)))
    names = dict(depth="Rain", duration="Storm duration", sim="Simulation length", base_q="Steady flow", factor="Scale factor",
                 uplift="Climate uplift", wave_base="Base flow", wave_peak="Peak flow", wave_start="Wave start",
                 wave_rise="Time to peak", wave_fall="Fall time", burst_q="Burst flow", burst_start="Burst start",
                 burst_dur="Burst duration", blockage="Blockage")
    if q["profile"] == "custom":                 # the pattern itself: mm/h in each 5-minute step; depth and duration follow
        rain, step = p.get("rain"), p.get("rain_step", STEP_MIN)
        try:
            step = int(step)
        except (TypeError, ValueError):
            step = 0
        if step not in RAIN_STEPS:
            raise ValueError(f"Custom rain must be given every {', '.join(map(str, RAIN_STEPS[:-1]))} or {RAIN_STEPS[-1]} minutes")
        if not isinstance(rain, list) or not rain:
            raise ValueError("Draw or paste the custom rain pattern")
        try:
            rain = [float(v) for v in rain]
        except (TypeError, ValueError):
            raise ValueError("Custom rain values must be numbers (mm/h)")
        if len(rain) * step > LIMITS["duration"][1]:
            raise ValueError(f"A custom pattern can be at most {LIMITS['duration'][1] // 60:g} hours "
                             f"({LIMITS['duration'][1] // step} values every {step} minutes)")
        if not all(0 <= v <= RAIN_MAX for v in rain):
            raise ValueError(f"Custom rain must be between 0 and {RAIN_MAX:g} mm/h in each step")
        q["rain"] = [round(v, 1) for v in rain]
        q["rain_step"] = step
        q["duration"] = len(rain) * step
        q["depth"] = round(sum(q["rain"]) * step / 60, 1)
    for k, (lo, hi) in LIMITS.items():
        if not lo <= q[k] <= hi:
            raise ValueError(f"{names[k]} must be between {lo:g} and {hi:g}")
    if q["profile"] not in PROFILES: raise ValueError("unknown storm profile")
    if q["inflow"] not in INFLOWS: raise ValueError("unknown inflow option")
    if q["soil"] not in SOILS: raise ValueError("unknown ground condition")
    if not F.get("river_inflow"): q["inflow"] = "none"
    q["rivers"] = []
    known = {f["id"]: f for f in areas.mesh_meta(A).get("inflows", [])}
    for r in (p.get("rivers") or []):
        rid, mode = r.get("id"), r.get("mode", "none")
        if rid not in known or mode not in ("none", "base", "wave", "recorded"):
            continue
        if mode == "recorded":                  # a measured hydrograph: m3/s every 5, 15 or 60 minutes from the start
            nm, vals, step = known[rid]["name"], r.get("values"), r.get("step", 15)
            try:
                vals, step = [float(v) for v in vals], int(step)
            except (TypeError, ValueError):
                raise ValueError(f"{nm}: recorded flows must be a list of numbers (m³/s)")
            if step not in RAIN_STEPS or not vals or (len(vals) - 1) * step > LIMITS["sim"][1] * 60:
                raise ValueError(f"{nm}: recorded flows must be given every 5, 15 or 60 minutes, for up to 72 hours")
            if not all(0 <= v <= RIVER_LIMIT for v in vals):
                raise ValueError(f"{nm}: flows must be between 0 and {RIVER_LIMIT:g} m³/s")
            q["rivers"].append(dict(id=rid, name=nm, mode="recorded", values=[round(v, 3) for v in vals], step=step,
                                    base=min(vals), peak=max(vals)))
            continue
        base, peak = float(r.get("base", 0)), float(r.get("peak", 0))
        nm = known[rid]["name"]
        if not (0 <= base <= RIVER_LIMIT and 0 <= peak <= RIVER_LIMIT):
            raise ValueError(f"{nm}: flows must be between 0 and {RIVER_LIMIT:g} m³/s")
        if mode == "wave" and peak < base:
            raise ValueError(f"{nm}: peak flow must be above the base flow")
        if mode != "none":
            q["rivers"].append(dict(id=rid, name=nm, mode=mode, base=base, peak=peak))
    if not F.get("culvert") and not areas.mesh_meta(A).get("culvert_list"): q["blockage"] = 0.0
    if q["inflow"] == "wave" and q["wave_peak"] < q["wave_base"]: raise ValueError("Peak flow must be above the base flow")
    q["duration"] = int(round(q["duration"] / STEP_MIN) * STEP_MIN)
    if q["depth"] > 0 and q["sim"] * 60 < q["duration"]:
        raise ValueError("Simulation must be at least as long as the storm")
    warn = []
    if q["burst"]:
        if q["burst_lat"] is None or q["burst_lng"] is None:
            raise ValueError("Pick the burst location on the map")
        q["burst_lat"], q["burst_lng"] = float(q["burst_lat"]), float(q["burst_lng"])
        q["burst_cell"] = burst_cell(A, q["burst_lat"], q["burst_lng"])
        if q["burst_start"] >= q["sim"] * 60: raise ValueError("The burst starts after the simulation ends")
        if q["burst_start"] + q["burst_dur"] > q["sim"] * 60: warn.append("The burst is still running when the simulation ends.")
    if q["depth"] == 0 and not q["burst"] and q["inflow"] in ("none", "base") and not any(r["mode"] in ("wave", "recorded") for r in q["rivers"]) \
            and not areas.mesh_meta(A).get("estuary"):
        warn.append("No rain, no burst and no flood wave: little will happen.")
    if q["depth"] > 0 and q["sim"] * 60 < q["duration"] + 60:
        warn.append("Less than an hour after the rain stops: water will still be draining at the end.")
    if q["inflow"] == "gauge2012" and q["sim"] > GAUGE_HOURS:
        warn.append(f"The 2012 river record covers {GAUGE_HOURS:g} hours; after that the flow is held at its last value.")
    meta = areas.mesh_meta(A)
    if meta.get("estuary"):
        import estuary as _est
        ecfg = _est.config(meta["estuary"]["id"]); dflt = ecfg.get("defaults", {})
        for old_, new_ in (("tyne_mode", "river_mode"), ("tyne_base", "river_base"), ("tyne_peak", "river_peak")):
            if old_ in p and new_ not in p: p = dict(p, **{new_: p[old_]})
        g = lambda k, d=None: p.get(k, d)
        import datetime as dt
        q.update(tide_mode=g("tide_mode", "synthetic"), tide_start=g("tide_start"), river_mode=g("river_mode", "base"))
        for k in TIDE_LIMITS:
            q[k] = float(g(k, dict(tide_hw=2.3, tide_lw=-1.3, tide_hw_time=120, surge_peak=0, surge_time=120,
                                   surge_dur=360, slr=0, river_base=dflt.get("river_base", 40), river_peak=dflt.get("river_peak", 400))[k]))
            lo, hi = TIDE_LIMITS[k]
            if not lo <= q[k] <= hi:
                raise ValueError(f"{k.replace('_', ' ').capitalize()} must be between {lo:g} and {hi:g}")
        if q["tide_mode"] not in ("synthetic", "recorded"): raise ValueError("unknown tide option")
        if q["tide_mode"] == "synthetic" and q["tide_hw"] <= q["tide_lw"]: raise ValueError("High water must be above low water")
        if q["river_mode"] == "wave" and q["river_peak"] < q["river_base"]: raise ValueError(f"{ecfg['river_label']} peak flow must be above its base flow")
        if q["tide_mode"] == "recorded":
            try:
                t0 = dt.datetime.fromisoformat(str(q["tide_start"]).replace("Z", ""))
            except ValueError:
                raise ValueError("Choose a start date and time for the recorded tide")
            if t0 + dt.timedelta(hours=q["sim"]) > dt.datetime.utcnow():
                raise ValueError("The recorded period must be in the past")
            q["tide_start"] = t0.strftime("%Y-%m-%dT%H:%M")
        q["estuary"] = meta["estuary"]["id"]
    est = estimate_s(A, effective_hours(q))
    shorter = ("simulate fewer hours (for a storm lasting days, the part that matters, with the ground set to saturated), "
               "draw the area again with larger cells (doubling the cell size is typically 4 to 8 times faster), "
               "or draw a smaller area")
    if est > MAX_RUN_HARD_S:
        raise ValueError(f"This run is estimated to take about {est / 60:.0f} minutes on this computer, over the "
                         f"{MAX_RUN_HARD_S // 60} minute limit. To shorten it, {shorter}.")
    if est > MAX_RUN_S:                       # a warning: the user decides whether to wait
        warn.append(f"Long run: estimated about {est / 60:.0f} minutes on this computer. To shorten it, {shorter}.")
    q["est_s"] = round(est)
    q["measures"] = check_measures(A, p.get("measures")) if p.get("use_measures", True) else []
    try:
        q["damage_factor"] = min(max(float(p.get("damage_factor", 1.0)), 0.1), 10.0)
    except (TypeError, ValueError):
        q["damage_factor"] = 1.0
    q["sewer"] = bool(p.get("sewer")) and sewer.load(A) is not None    # an imported drainage network, if the user ticks it
    q["bld_doors"] = p.get("bld_doors") if p.get("bld_doors") in ("closed", "open") else "closed"   # IFC buildings
    q["bld_windows"] = p.get("bld_windows") if p.get("bld_windows") in ("watertight", "break") else "watertight"
    q["bld_door_type"] = p.get("bld_door_type") if p.get("bld_door_type") in ("typical", "outward", "custom") else "typical"
    for k_, d_, lo, hi in (("bld_leak_06", 4000.0, 0.0, 100000.0), ("bld_door_fail", 0.0, 0.0, 3.0), ("bld_barrier", 0.0, 0.0, 2.0),
                           ("bld_window_break", 0.0, 0.0, 3.0)):
        try:
            q[k_] = min(max(float(p.get(k_) if p.get(k_) not in (None, "") else d_), lo), hi)
        except (TypeError, ValueError):
            q[k_] = d_
    if q["bld_windows"] == "break" and q["bld_window_break"] <= 0:
        warn.append("Windows set to break but no breaking height given: they are treated as watertight.")
    q["sewer_cover"] = p.get("sewer_cover") if p.get("sewer_cover") in ("solid", "grated", "sealed") else "solid"
    for k_, d_, lo, hi in (("sewer_cover_area", 0.3, 0.05, 2.0), ("sewer_grate_area", 0.1, 0.01, 2.0),
                           ("sewer_gully_lps", 20.0, 0.0, 500.0), ("sewer_chamber", 1.13, 0.2, 30.0)):
        try:
            q[k_] = min(max(float(p.get(k_, d_)), lo), hi)
        except (TypeError, ValueError):
            q[k_] = d_
    if p.get("sewer") and not q["sewer"]:
        warn.append("No drainage network has been imported for this area, so the run has none.")
    return q, warn


def burst_cell(A, lat, lng):
    """Nearest open (non-building, non-inflow) model square to a clicked point, as (row, col)."""
    from pyproj import Transformer
    H, X0, Y1 = A["H"], A["X0"], A["Y1"]
    x, y = Transformer.from_crs(4326, 27700, always_xy=True).transform(lng, lat)
    m = np.load(Path(A["dir"]) / "cache" / "mesh.npz"); open_ = m["keep"].copy() if "keep" in m else ~m["is_bld"]
    if A["features"].get("river_inflow"):
        open_[:2, :] = False                                 # keep clear of the river inflow cells
    for r_ in areas.mesh_meta(A).get("roofs", []):
        open_[r_["cell"][0], r_["cell"][1]] = False          # and of roof downpipe cells
    j0, i0 = int((Y1 - y) // H), int((x - X0) // H)
    jj, ii = np.nonzero(open_)
    k = np.argmin((jj - j0) ** 2 + (ii - i0) ** 2)
    if (jj[k] - j0) ** 2 + (ii[k] - i0) ** 2 > (50 / H) ** 2:
        raise ValueError("The burst must be inside the model area")
    return [int(jj[k]), int(ii[k])]


def hyetograph(q):
    """Rain intensity (mm/h) per 5-min step over the storm."""
    if q["profile"] == "custom":                 # each value held for its step, as 5-minute values
        rep_ = q.get("rain_step", STEP_MIN) // STEP_MIN
        return np.repeat(np.asarray(q["rain"], float), rep_) * (1 + q["uplift"] / 100)
    n = q["duration"] // STEP_MIN
    edges = _cdf(q["profile"], np.linspace(0, 1, n + 1))
    return np.diff(edges) * q["depth"] * (1 + q["uplift"] / 100) * 60 / STEP_MIN


def inflow_series(q):
    """River inflow (m3/s) at 5-min resolution over the simulation."""
    n = int(round(q["sim"] * 60 / STEP_MIN)) + 1
    t = np.arange(n) * STEP_MIN
    if q["inflow"] == "none":
        return t, np.zeros(n)
    if q["inflow"] == "base":
        return t, np.full(n, q["base_q"])
    if q["inflow"] == "wave":
        b, pk, ts, tr, tf = q["wave_base"], q["wave_peak"], q["wave_start"], q["wave_rise"], q["wave_fall"]
        r = np.clip((t - ts) / tr, 0, 1); f = np.clip((t - ts - tr) / tf, 0, 1)
        shape = np.where(t < ts + tr, 0.5 * (1 - np.cos(np.pi * r)), 0.5 * (1 + np.cos(np.pi * f)))
        return t, b + (pk - b) * shape
    flow = json.load(open(DATA / "obs_2012-06-28.json"))["flow"]
    ks = sorted(k for k in flow if k >= GAUGE_START)
    gq = np.array([flow[k] for k in ks]); gt = np.arange(len(gq)) * 15.0
    return t, np.interp(t, gt, gq) * q["factor"]


def wave_shape(q, t):
    ts, tr, tf = q["wave_start"], q["wave_rise"], q["wave_fall"]
    r = np.clip((t - ts) / tr, 0, 1); f = np.clip((t - ts - tr) / tf, 0, 1)
    return np.where(t < ts + tr, 0.5 * (1 - np.cos(np.pi * r)), 0.5 * (1 + np.cos(np.pi * f)))


def river_series(q, r):
    """Inflow (m3/s) for one detected watercourse in a drawn area, at 5-min resolution."""
    n = int(round(q["sim"] * 60 / STEP_MIN)) + 1
    t = np.arange(n) * STEP_MIN
    if r["mode"] == "base":
        return t, np.full(n, r["base"])
    if r["mode"] == "recorded":                  # interpolated to 5 minutes; held at the last value if the record ends early
        return t, np.interp(t, np.arange(len(r["values"])) * r["step"], r["values"])
    return t, r["base"] + (r["peak"] - r["base"]) * wave_shape(q, t)


def total_inflow(q):
    """Total river inflow for charts: the preset's river, or the sum of drawn-area inflows."""
    t, qq = inflow_series(q)
    for r in q.get("rivers", []):
        qq = qq + river_series(q, r)[1]
    return t, qq


def burst_series(q):
    """Burst flow (m3/s): off, then on for the burst duration (1-min ramps)."""
    if not q["burst"]:
        return [], []
    a, b, v = q["burst_start"], q["burst_start"] + q["burst_dur"], q["burst_q"]
    pts = ([(0, 0)] if a > 0 else []) + [(a, 0 if a > 0 else v), (a + 1, v), (b, v), (b + 1, 0)]
    return [float(t) for t, _ in pts], [float(y) for _, y in pts]


def forcing_preview(q):
    tq, qq = total_inflow(q); bt, bq = burst_series(q)
    f = dict(rain=hyetograph(q).round(2).tolist(), rain_step=STEP_MIN, q_t=tq.tolist(), q=qq.round(3).tolist(),
             burst_t=bt, burst_q=bq)
    if q.get("estuary") and q["tide_mode"] == "synthetic":
        import estuary
        m, tide, flows, _ = estuary.boundary_series(q["estuary"], q, 0)
        f.update(tide_t=m.tolist(), tide=tide.round(3).tolist())
    return f


def culvert_rating(z_inv, blockage, L_out):
    """Inlet-control rating of the elliptical culvert: stage (m) -> discharge per metre of boundary edge.
    Unsubmerged: critical flow through the ellipse (minimum specific energy). Submerged: orifice.
    Blockage reduces the effective opening width in proportion."""
    B, D, g = CULVERT_B, CULVERT_D, 9.81
    yc = np.linspace(0.01, 0.95 * D, 120)
    th = np.arccos(1 - 2 * yc / D)
    Aseg = B * D / 4 * (th - np.sin(th) * np.cos(th))
    T = B * np.sin(th)
    E = yc + Aseg / (2 * T); Qc = np.sqrt(g * Aseg ** 3 / T)
    Afull = np.pi * B * D / 4
    hs = np.concatenate([[0], E[E < 1.2 * D], np.linspace(1.2 * D, 4 * D, 12)])
    def Q(h):
        if h <= 0: return 0.0
        qw = np.interp(h, E, Qc) if h <= E[-1] else Qc[-1]
        qo = 0.6 * Afull * np.sqrt(2 * g * max(h - D / 2, 0))
        if h <= D: return qw
        if h >= 1.2 * D: return qo
        w = (h - D) / (0.2 * D); return (1 - w) * qw + w * qo
    hs = np.unique(np.round(hs, 3))
    return [(z_inv + h, (1 - blockage / 100) * Q(h) / L_out) for h in hs]


def write_inp(A, q, path, h5name, est=None):
    meta = areas.mesh_meta(A); F = A["features"]
    H, X0, Y1, NY = A["H"], A["X0"], A["Y1"], A["NY"]
    Y0 = Y1 - NY * H
    cache = Path(A["dir"]) / "cache"
    hhmm = lambda m: f"{m // 60:02d}:{m % 60:02d}"
    day = lambda m: f"01/{1 + m // 1440:02d}/2030"
    rain, (tq, qq) = hyetograph(q), inflow_series(q)
    bt, bq = burst_series(q)
    lines = (cache / "mesh_block.txt").read_text().split("\n")
    if q.get("measures"):                                  # user-placed defences: edit this run's copy of the mesh
        v0_ = lines.index("[2D_VERTICES]") + 1; t0_ = lines.index("[2D_TRIANGLES]")
        vl = [l.split() for l in lines[v0_:t0_]]
        idx_ = [k for k, p_ in enumerate(vl) if len(p_) >= 3]
        vxy = np.array([[float(vl[k][0]), float(vl[k][1])] for k in idx_]); vzz = np.array([float(vl[k][2]) for k in idx_])
        mm_ = np.load(cache / "mesh.npz"); tidal_v = None
        if "is_tyne" in mm_ and mm_["is_tyne"].any():
            jj = np.clip(np.floor((A["Y1"] - vxy[:, 1]) / A["H"]).astype(int), 0, A["NY"] - 1)
            ii = np.clip(np.floor((vxy[:, 0] - A["X0"]) / A["H"]).astype(int), 0, A["NX"] - 1)
            tidal_v = mm_["is_tyne"][jj, ii]
        jj = np.clip(np.floor((A["Y1"] - vxy[:, 1]) / A["H"]).astype(int), 0, A["NY"] - 1)
        ii = np.clip(np.floor((vxy[:, 0] - A["X0"]) / A["H"]).astype(int), 0, A["NX"] - 1)
        chan_v = (mm_["is_chan"] | mm_["is_water"])[jj, ii] if "is_water" in mm_ else mm_["is_chan"][jj, ii]
        vzz = apply_measures(A, vxy, vzz, q["measures"], tidal_v, chan_v)
        for n_, k in enumerate(idx_):
            p_ = vl[k]; p_[2] = f"{vzz[n_]:.3f}"; lines[v0_ + k] = " ".join(p_)
    suds_used = _apply_surface_measures(A, q, lines, cache)
    st1d = _structures(A, q, lines, cache)
    import ifcbuilding                                               # which IFC buildings are in this run's mesh
    Path(path).with_name("ifc_buildings.json").write_text(json.dumps([b["id"] for b in ifcbuilding.load_all(A)]))
    known = {f["id"]: f for f in meta.get("inflows", [])}
    rheads = ([dict(id="inflow", x=meta["ent"][0], y=meta["ent"][1], q0=float(qq[0]) if len(qq) else 0.0)]
              if F.get("river_inflow") else []) + \
             [dict(id=r["id"], x=known[r["id"]]["x"], y=known[r["id"]]["y"], q0=float(river_series(q, r)[1][0]))
              for r in q.get("rivers", [])]
    sw = sewer.model_lines(A, q, lines, cache, sewer.load(A), Path(path).with_name("sewer_nodes.json"),
                           heads=rheads) if q.get("sewer") else None
    captured = sw["captured"] if sw else {}             # river inflows taken by an imported open channel
    if captured:                                         # their cells go back to plain channel
        t0c = lines.index("[2D_TRIANGLES]") + 1
        for k_ in range(t0c, len(lines)):
            p_ = lines[k_].split()
            if len(p_) > 5 and p_[5] in captured: p_[5] = "chan"; lines[k_] = " ".join(p_)
    if sw:
        for k_ in ("junctions", "outfalls", "storage", "orifices", "pumps", "curves", "xsections", "coords", "nodemap"):
            st1d[k_] += sw[k_]
    bl = ifcbuilding.model_lines(A, q, lines, cache, Path(path).with_name("ifc_nodes.json"), sewer=sw)   # water inside IFC buildings
    for k_ in ("junctions", "storage", "orifices", "xsections", "coords", "nodemap", "controls", "pumps", "curves"):
        st1d[k_] += bl[k_]
    weirs_all = (sw["weirs"] if sw else []) + bl["weirs"] + st1d.get("weirs", [])
    outlets_all = (sw["outlets"] if sw else []) + bl["outlets"]
    nodemap = ["[2D_TRIANGLE_NODE_MAP]"] + (["inflow OIN 0.65 4.0"] if F.get("river_inflow") and "inflow" not in captured else [])
    nodes, coords, inflows, ts = [], [], [], []
    if q["burst"]:
        tsq = np.load(cache / "mesh.npz")["tsq"]
        j, i = q["burst_cell"]
        ks = np.nonzero((tsq[:, 0] == j) & (tsq[:, 1] == i))[0]
        t0 = lines.index("[2D_TRIANGLES]") + 1
        vstart = lines.index("[2D_VERTICES]") + 1
        zs = []
        for k in ks:
            parts = lines[t0 + k].split()
            zs += [float(lines[vstart + int(v)].split()[2]) for v in parts[:3]]
            parts[5] = "burst"; lines[t0 + k] = " ".join(parts)
        nodemap.append("burst OBURST 0.65 4.0")
        nodes.append(f"OBURST {np.mean(zs):.2f} FREE")
        coords.append(f"OBURST {X0 + (i + .5) * H:.1f} {Y1 - (j + .5) * H:.1f}")
        inflows.append('OBURST FLOW QBURST "" 1.0 1.0')
        ts += [f"QBURST {day(int(t))} {hhmm(int(t) % 1440)} {v:.3f}" for t, v in zip(bt, bq)]
    if F.get("river_inflow") and "inflow" in captured:   # into the imported channel instead of onto the surface
        inflows.insert(0, f'{captured["inflow"]} FLOW QIN "" 1.0 1.0')
        ts = [f"QIN {day(int(m))} {hhmm(int(m) % 1440)} {v:.3f}" for m, v in zip(tq, qq)] + ts
    elif F.get("river_inflow"):
        ex, ey = meta["ent"]
        nodes.insert(0, f"OIN {meta['ent_z']:.2f} FREE"); coords.insert(0, f"OIN {ex:.1f} {ey - 3:.1f}")
        inflows.insert(0, 'OIN FLOW QIN "" 1.0 1.0')
        ts = [f"QIN {day(int(m))} {hhmm(int(m) % 1440)} {v:.3f}" for m, v in zip(tq, qq)] + ts
    # roofs: one downpipe node per drain cell, fed by the rain series scaled to its roof area (mm/h x m2 -> m3/s)
    roof_ts = False
    roofm = _roof_measures(A, q, meta, cache)                 # drain id -> [(measure, roof area m2, buildings)]
    memo, held, rain_total = {}, 0.0, float(np.sum(rain))
    def roof_series(m, a, nb):                               # the same for every roof under one green or blue roof
        key = (id(m), round(a, 3), nb) if m["type"] == "butts" else id(m)
        if key not in memo: memo[key] = _roof_runoff(rain, m, a, nb)
        return memo[key]
    for r_ in meta.get("roofs", []):
        if q["burst"] and list(q.get("burst_cell", [])) == r_["cell"]:
            continue                                         # that cell carries the burst main instead
        node = "O" + r_["id"].upper()
        nodes.append(f"{node} {r_['z']:.2f} FREE"); coords.append(f"{node} {r_['x']:.1f} {r_['y']:.1f}")
        f_ = 1.0 - q.get("green_roof_fraction", 0.0)
        parts = roofm.get(r_["id"], [])
        if parts:                                            # green or blue roofs, or water butts: its own series (m3/s)
            ga = min(sum(a for _, a, _ in parts), r_["area"])
            ordinary = (r_["area"] - ga) * f_ / 3.6e6
            series = [(roof_series(m, a, nb), a) for m, a, nb in parts]
            held += sum((rain_total - s_.sum()) * STEP_MIN / 60 / 1000 * a for s_, a in series)   # m3 still on roofs
            L = max(len(s_) for s_, _ in series)
            inflows.append(f'{node} FLOW G{r_["id"].upper()} "" 1.0 1.0')
            ts += [f"G{r_['id'].upper()} {day(k * STEP_MIN)} {hhmm(k * STEP_MIN % 1440)} "
                   f"{(rain[k] if k < len(rain) else 0) * ordinary + sum(s_[k] * a / 3.6e6 for s_, a in series if k < len(s_)):.6f}"
                   for k in range(L)]
            ts.append(f"G{r_['id'].upper()} {day(L * STEP_MIN)} {hhmm(L * STEP_MIN % 1440)} 0")
        else:
            inflows.append(f'{node} FLOW ROOFRAIN "" 1.0 {r_["area"] * f_ / 3.6e6:.8f}')
        nodemap.append(f"{r_['id']} {node} 0.65 4.0"); roof_ts = True
    if roof_ts:
        ts += [f"ROOFRAIN {day(k * STEP_MIN)} {hhmm(k * STEP_MIN % 1440)} {r:.3f}" for k, r in enumerate(rain)]
        ts.append(f"ROOFRAIN {day(len(rain) * STEP_MIN)} {hhmm(len(rain) * STEP_MIN % 1440)} 0")
    for n_, r in enumerate(q.get("rivers", []), 1):
        f = known[r["id"]]; node = f"OR{n_}"; series = f"QR{n_}"
        if r["id"] in captured:
            inflows.append(f'{captured[r["id"]]} FLOW {series} "" 1.0 1.0')
        else:
            nodes.append(f"{node} {f['z']:.2f} FREE")
            coords.append(f"{node} {f['x']:.1f} {f['y']:.1f}")
            inflows.append(f'{node} FLOW {series} "" 1.0 1.0')
            nodemap.append(f"{r['id']} {node} 0.65 4.0")
        rt, rq = river_series(q, r)
        ts += [f"{series} {day(int(m))} {hhmm(int(m) % 1440)} {v:.3f}" for m, v in zip(rt, rq)]
    tyne = meta.get("estuary")
    tyne_ts, tyne_bc = [], []
    if tyne:
        if est is None:
            raise RuntimeError("the Tyne estuary model must run first")
        mins, heads = est["minutes"], est["heads"]
        for nd in tyne["nodes"]:
            tyne_ts += [f"TY{nd} {day(int(t))} {hhmm(int(t) % 1440)} {h:.3f}" for t, h in zip(mins, heads[:, nd]) if t <= q["sim"] * 60 + 5]
        tyne_bc = [f"{k} {e} TS_STAGE TY{nd} * tidal" for k, e, nd in tyne["edges"]]
        tz = areas.estuary_npz(A)
        t0l = lines.index("[2D_TRIANGLES]") + 1
        h0 = heads[0]
        for k, nd, zb in zip(tz["tris"], tz["nodes"], tz["bed"]):   # start with the river at the tide level
            parts = lines[t0l + int(k)].split(); parts[4] = f"{max(0.0, h0[nd] - zb):.3f}"; lines[t0l + int(k)] = " ".join(parts)
    end = int(round(q["sim"] * 60))
    rep = 5 if end <= 240 else 10 if end <= 720 else 15 if end <= 1440 else 30   # about 150 frames at most
    o = [";; UNITS: SI (m)", ";; SOURCE_CRS: EPSG:27700", "[TITLE]", f"UK Flood Sandbox: {A['name']}", "",
         "[OPTIONS]", "FLOW_UNITS CMS", "INFILTRATION HORTON", "FLOW_ROUTING DYNWAVE", "LINK_OFFSETS ELEVATION"] + \
        (["ALLOW_PONDING YES"] if sw and sw.get("ponding") else []) + [      # open-channel nodes pond over their cell
         "START_DATE 01/01/2030", "START_TIME 00:00:00", "REPORT_START_DATE 01/01/2030", "REPORT_START_TIME 00:00:00",
         f"END_DATE {day(end)}", f"END_TIME {hhmm(end % 1440)}:00", f"REPORT_STEP 00:{rep:02d}:00",
         "WET_STEP 00:01:00", "DRY_STEP 00:05:00", "ROUTING_STEP 00:00:05", "THREADS 0", "",
         # the gauge's SCF (1.0) is SWMM's snow catch factor and scales snowfall only; climate uplift is in the series
         "[RAINGAGES]", f"RG1 INTENSITY 0:{STEP_MIN:02d} 1.0 TIMESERIES RAIN", "", "[TIMESERIES]"]
    for k, r in enumerate(rain):
        o.append(f"RAIN {day(k * STEP_MIN)} {hhmm(k * STEP_MIN % 1440)} {r:.3f}")
    o.append(f"RAIN {day(len(rain) * STEP_MIN)} {hhmm(len(rain) * STEP_MIN % 1440)} 0")
    o += ts + tyne_ts
    bcs = ["[2D_BOUNDARY_CONDITIONS]"] + tyne_bc
    if F.get("culvert"):
        rating = culvert_rating(meta["ext_z"], q["blockage"], H * len(meta["bc"]))
        o += ["", "[CURVES]"] + [f"CULVERT {'RATING ' if k == 0 else ''}{z:.3f} {v:.5f}" for k, (z, v) in enumerate(rating)]
        bcs += [f"{k} {e} RATING_CURVE CULVERT * outlet" for k, e in meta["bc"]]
    bcs += [f"{k} {e} NORMAL_FLOW {s:.4f} * edge" for k, e, s in meta.get("outflow", [])]
    # a detached dummy pipe keeps 1D routing active, which the 2D module needs
    o += ["", "[JUNCTIONS]", "JX 0 1"] + st1d["junctions"] + ["[OUTFALLS]", "OX -1 FREE"] + nodes + st1d["outfalls"] + \
         (["[STORAGE]"] + st1d["storage"] if st1d["storage"] else []) + [
          "[CONDUITS]", "CX JX OX 10 0.013 0 -1"] + st1d["conduits"] + (sw["conduits"] if sw else []) + (["[ORIFICES]"] + st1d["orifices"] if st1d["orifices"] else []) + \
         (["[PUMPS]"] + st1d["pumps"] if st1d["pumps"] else []) + \
         (["[WEIRS]"] + weirs_all if weirs_all else []) + (["[OUTLETS]"] + outlets_all if outlets_all else []) + ["[XSECTIONS]", "CX CIRCULAR 0.3 0 0 0 1"] + st1d["xsections"]
    if sw and sw["transects"]: o += ["[TRANSECTS]"] + sw["transects"]
    if st1d["curves"]: o += ["[CURVES]"] + st1d["curves"]
    if st1d["controls"]: o += ["[CONTROLS]"] + st1d["controls"]
    nodemap += st1d["nodemap"]; coords += st1d["coords"]
    if inflows: o += ["[INFLOWS]"] + inflows
    o += ["[COORDINATES]", f"JX {X0 - 500} {Y0}", f"OX {X0 - 510} {Y0}"] + coords + ["",
          "[2D_OPTIONS]", f"OUTPUT_FILE {h5name}", "RAINFALL_MODE SYSTEM"] + (["BACKEND CUDA"] if calibration().get("backend") == "CUDA" else []) + [
          f"INFILTRATION {'NO' if q['soil'] == 'sealed' else 'YES'}", "MAX_TIMESTEP 10.0", "CFL_NUMBER 0.7", "LTS_TIERS 4", ""]
    if q["soil"] != "sealed":
        (g1, g2, g3), (m1, m2, m3) = SOILS[q["soil"]]
        sc_ = SOIL_SCALE.get(q["soil"], 1.0)
        o += ["[2D_INFILTRATION_DEFAULTS]", f"green HORTON {g1} {g2} {g3} 7 0", f"mixed HORTON {m1} {m2} {m3} 7 0"] + \
             [f"{t} HORTON {SUDS[t][0][0] * sc_:.1f} {SUDS[t][0][1] * sc_:.1f} {SUDS[t][0][2]} 7 0" for t in sorted(suds_used)] + [""]
    Path(path).write_text("\n".join(o) + "\n" + "\n".join(lines) + "\n".join(nodemap) + "\n\n" + "\n".join(bcs) + "\n")
    end_m = q["sim"] * 60
    vol_ = lambda t_, v_: float(np.sum((v_[1:] + v_[:-1]) / 2 * np.diff(t_) * 60)) if len(t_) > 1 else 0.0
    v_river_1d = (vol_(tq, qq) if F.get("river_inflow") and "inflow" in captured else 0.0) + \
        sum(vol_(*river_series(q, r)) for r in q.get("rivers", []) if r["id"] in captured)
    if not F.get("river_inflow"):
        qq = np.zeros_like(qq)
    for r in q.get("rivers", []):
        qq = qq + river_series(q, r)[1]
    v_river = float(np.sum((qq[1:] + qq[:-1]) / 2 * np.diff(tq) * 60)) if len(tq) > 1 else 0.0
    v_burst = q["burst_q"] * min(q["burst_dur"], max(end_m - q["burst_start"], 0)) * 60 if q["burst"] else 0.0
    roof_area = sum(r_["area"] for r_ in meta.get("roofs", []) if not (q["burst"] and list(q.get("burst_cell", [])) == r_["cell"]))
    v_roof = float(np.sum(rain) * STEP_MIN / 60 / 1000 * roof_area)       # mm/h steps -> m of rain x roof area
    v_roof -= float(held)                                    # held on green or blue roofs or in butts at the end
    f = dict(rain=rain.round(2).tolist(), rain_step=STEP_MIN, q_t=tq.tolist(), q=qq.round(3).tolist(),
             burst_t=bt, burst_q=bq, report_step=rep, v_river_in=v_river, v_river_1d=v_river_1d, v_burst_in=v_burst, v_roof_in=v_roof,
             roof_area_m2=round(roof_area))
    if tyne:
        nd_up, nd_dn = tyne["nodes"][0], tyne["nodes"][-1]
        keep = est["minutes"] <= q["sim"] * 60 + 0.1
        f["estuary"] = dict(id=tyne["id"], name=tyne["name"], river=tyne.get("river"), minutes=est["minutes"][keep].tolist(), up=est["heads"][keep, nd_up].round(3).tolist(),
                         down=est["heads"][keep, nd_dn].round(3).tolist(), mouth=est["tide"][keep].round(3).tolist(),
                         limit_flow=next(iter(est["flows"].values()))[keep].round(1).tolist(), routing_error=est["routing_error"],
                         sources=est.get("sources", {}))
    return f


# ------------------------------------------------------------------ results
_DEPTH_STOPS = np.array([0.02, 0.1, 0.3, 0.6, 1.0, 1.8])
_DEPTH_COLS = np.array([[198, 232, 240], [140, 205, 228], [66, 160, 206], [24, 108, 170], [12, 68, 128], [8, 36, 78]])
_SPEED_STOPS = np.array([0.05, 0.5, 1.0, 2.0, 3.0])
_SPEED_COLS = np.array([[250, 232, 200], [240, 190, 110], [214, 130, 50], [160, 70, 30], [90, 30, 20]])
_png = areas._png


def _rgba_depth(a):
    a = np.nan_to_num(a, nan=0); out = np.zeros(a.shape + (4,), np.uint8)
    for k in range(3): out[..., k] = np.interp(a, _DEPTH_STOPS, _DEPTH_COLS[:, k])
    out[..., 3] = np.where(a < 0.02, 0, np.interp(a, [0.02, 0.06, 0.3], [0, 170, 225]))
    return out


def _rgba_speed(v, d):
    v, d = np.nan_to_num(v), np.nan_to_num(d); out = np.zeros(v.shape + (4,), np.uint8)
    for k in range(3): out[..., k] = np.interp(v, _SPEED_STOPS, _SPEED_COLS[:, k])
    out[..., 3] = np.where((d > 0.02) & (v > 0.05), 220, 0)
    return out


def _warper(A):
    from rasterio.warp import reproject, Resampling, calculate_default_transform, transform_bounds
    from rasterio.transform import from_origin
    H, X0, Y1, NX, NY = A["H"], A["X0"], A["Y1"], A["NX"], A["NY"]
    st = from_origin(X0, Y1, H, H)
    res = max(4.0, 0.8 * H, max(NX, NY) * H / 1400)
    dt, w, h = calculate_default_transform("EPSG:27700", "EPSG:3857", NX, NY, X0, Y1 - NY * H, X0 + NX * H, Y1, resolution=res)
    def warp(a):
        out = np.full((h, w), np.nan, np.float32)
        reproject(a.astype(np.float32), out, src_transform=st, src_crs="EPSG:27700", dst_transform=dt,
                  dst_crs="EPSG:3857", resampling=Resampling.nearest, src_nodata=np.nan, dst_nodata=np.nan)
        return out
    b = transform_bounds("EPSG:3857", "EPSG:4326", dt.c, dt.f + dt.e * h, dt.c + dt.a * w, dt.f)
    return warp, [[b[1], b[0]], [b[3], b[2]]]




CULVERT_GUESS = {"drain": ("circular", 0.6, 0.6), "ditch": ("circular", 0.6, 0.6),      # shape, width, height (m) assumed
                 "stream": ("circular", 1.2, 1.2), "river": ("box", 3.0, 2.0)}              # when nothing better is known


def _size_tag(v):
    """A size tag in metres: OpenStreetMap sizes are often in millimetres ("600", "600 mm")."""
    if v is None: return None
    t = str(v).lower().replace(",", ".").strip()
    try:
        x = float(t.replace("mm", "").replace("cm", "").replace("m", "").strip())
    except ValueError:
        return None
    if "mm" in t or ("m" not in t and x > 20): x /= 1000
    elif "cm" in t: x /= 100
    return x if 0.1 <= x <= 20 else None


def culvert_size(c, user=None):
    """(shape, width, height, source) for a culvert: the user's entry, then OpenStreetMap's size tags,
    then an assumed size for the kind of watercourse."""
    u = (user or {}).get(c["id"])
    if u:
        w = float(u["width"]); return u.get("shape", "circular"), w, float(u.get("height") or w), "your entry"
    t = c.get("tags", {}); d, w, h = _size_tag(t.get("diameter")), _size_tag(t.get("width")), _size_tag(t.get("height"))
    if d: return "circular", d, d, "OpenStreetMap"
    if w and h: return "box", w, h, "OpenStreetMap"
    shp, gw, gh = CULVERT_GUESS.get(c.get("waterway"), ("circular", 0.9, 0.9))
    if w: return "box", w, min(gh, w), "OpenStreetMap width, height estimated"
    return shp, gw, gh, "estimated"


def _structures(A, q, lines, cache):
    """Storage tanks, pumps and flood gates as 1D elements linked to the 2D surface. Returns dict of extra
    input-file lines and the triangle tags used for the links."""
    import shapely
    from shapely.geometry import LineString
    ms = [m for m in (q.get("measures") or []) if m["type"] in ("tank", "pump", "gate", "leaky") + DAM_TYPES]
    out = dict(junctions=[], outfalls=[], storage=[], orifices=[], pumps=[], conduits=[], xsections=[], curves=[], controls=[], weirs=[],
               coords=[], nodemap=[], culverts=[])
    mf = cache / "mesh_meta.json"
    cl = json.loads(mf.read_text()).get("culvert_list", []) if mf.exists() else []
    if not ms and not cl and not any(m["type"] == "remeander" for m in (q.get("measures") or [])):
        return out
    H, X0, Y1, NX, NY = A["H"], A["X0"], A["Y1"], A["NX"], A["NY"]
    t0 = lines.index("[2D_TRIANGLES]") + 1; v0 = lines.index("[2D_VERTICES]") + 1
    tsq = np.load(cache / "mesh.npz")["tsq"]
    first = {}
    for k, (j, i) in enumerate(tsq.tolist()): first.setdefault((j, i), k)
    vz = np.array([float(l.split()[2]) for l in lines[v0:t0 - 2] if len(l.split()) >= 3])
    tri = [lines[t0 + k].split() for k in range(len(tsq))]
    def cell_of(x, y):
        return int((Y1 - y) // H), int((x - X0) // H)
    def free_cell(x, y, avoid=(), keep_clear=None):
        j0, i0 = cell_of(x, y)
        for r in range(0, 6):
            best = None
            for j in range(j0 - r, j0 + r + 1):
                for i in range(i0 - r, i0 + r + 1):
                    k = first.get((j, i))
                    if k is None or (j, i) in avoid: continue
                    if keep_clear is not None and keep_clear(X0 + (i + .5) * H, Y1 - (j + .5) * H): continue
                    if tri[k][5] in OPEN_TAGS:
                        d = (j - j0) ** 2 + (i - i0) ** 2
                        if best is None or d < best[0]: best = (d, j, i)
            if best: return best[1], best[2]
        return None
    taken = set()
    def link(tag, j, i, node, area=4.0):
        k = first[(j, i)]
        for kk in (k, k + 1):
            if kk < len(tri) and tuple(tsq[kk]) == (j, i): tri[kk][5] = tag
        taken.add((j, i)); out["nodemap"].append(f"{tag} {node} 0.65 {area:.3f}")      # exchange area (m2)
        out["coords"].append(f"{node} {X0 + (i + .5) * H:.1f} {Y1 - (j + .5) * H:.1f}")
    def zcell(j, i):
        k = first[(j, i)]; return float(np.mean([vz[int(v)] for v in tri[k][:3]]))
    # Culverts: a pipe between a chamber at each end, each chamber topped at its cell's ground and deep enough for the
    # pipe to fit beneath, with the cell-chamber exchange area matched to the pipe's opening (as for gates).
    def open_channel(tag, route, width, depth, link_max=None, flap=None):
        """A stream of its real width as a 1D open channel along `route`, from bed to bank top, between storage nodes
        about every two cells, coupled to the surface at its ends with the exchange matched to its section (coupling
        along the way too oscillated in testing). The surface along the route sits at the bank tops (daylight()).
        Used for de-culverting and for river restoration (a new, meandering course). Returns its nodes."""
        ln = LineString(route); L = ln.length
        nn = max(2, int(L / (2 * H)) + 1); nodes = []
        for kk_ in range(nn):
            p = ln.interpolate(kk_ / (nn - 1), normalized=True)
            cc = free_cell(p.x, p.y, taken)
            if cc is None or (nodes and cc == nodes[-1][1]): continue
            nodes.append((f"DL{tag}_{len(nodes)}", cc))
        if len(nodes) < 2: return nodes
        zb = [zcell(*nodes[0][1]) - depth, zcell(*nodes[-1][1]) - depth]          # cells sit at bank level
        invs = []
        for q_, (nm, cc) in enumerate(nodes):
            inv = zb[0] + (zb[1] - zb[0]) * q_ / (len(nodes) - 1); zt = zcell(*cc); invs.append(inv)
            out["storage"].append(f"{nm} {inv:.3f} {max(0.3, zt - inv):.3f} 0 FUNCTIONAL 0 0 {H * H:.1f} 0 0")
            # (a new course caps it at CHANNEL_LINK_MAX: with its full section the 1D-2D exchange pushed peak flows
            # along a test course to over four times the river's; 1 m2 halved that. De-culverting was tested uncapped)
            if q_ in (0, len(nodes) - 1): link(f"dl{tag}_{q_}", *cc, nm, min(width * depth, link_max or 1e9))
            else:
                # along the way: a lateral weir at bank-top level between the channel and a small node coupled to the
                # cell above it, so the stream spills onto its floodplain along its length once it overtops its banks
                # (and, two-way, takes floodplain water back), as 1D-2D models couple a channel to its floodplain
                # (HEC-RAS lateral structures). See BANK_WEIR_FLAP for which way each kind of stream works
                out["coords"].append(f"{nm} {X0 + (cc[1] + .5) * H:.1f} {Y1 - (cc[0] + .5) * H:.1f}")
                bn, top = f"DB{tag}_{q_}", inv + depth
                out["storage"].append(f"{bn} {zt - 0.3:.3f} 0.3 0 FUNCTIONAL 0 0 {H * H:.1f} 0 0")   # damped, as the chambers
                link(f"db{tag}_{q_}", *cc, bn, BANK_LINK)
                wl = f"DW{tag}_{q_}"; seg_len = BANK_WEIR_LEN
                out["weirs"].append(f"{wl} {nm} {bn} TRANSVERSE {top:.3f} {BANK_WEIR_CD} {flap or BANK_WEIR_FLAP} 0 0")
                out["xsections"].append(f"{wl} RECT_OPEN 2.0 {seg_len:.1f} 0 0")
        for q_ in range(len(nodes) - 1):
            (a_, ca), (b_, cb) = nodes[q_], nodes[q_ + 1]
            seg = max(H, ((ca[0] - cb[0]) ** 2 + (ca[1] - cb[1]) ** 2) ** 0.5 * H)
            out["conduits"].append(f"DC{tag}_{q_} {a_} {b_} {seg:.1f} {DAYLIGHT_N} {invs[q_]:.3f} {invs[q_ + 1]:.3f} 0 0")   # elevations
            out["xsections"].append(f"DC{tag}_{q_} RECT_OPEN {depth:.3f} {width:.3f} 0 0 1")
        return nodes
    for r_, m in enumerate(mm for mm in (q.get("measures") or []) if mm["type"] == "remeander"):   # river restoration
        m["nodes"] = len(open_channel(f"R{r_}", m["pts"], m["width"], m["depth"], CHANNEL_LINK_MAX, flap="NO"))
    b = min(max(q.get("blockage", 0), 0), 95) / 100
    resize, opened = {}, {}                                 # culvert upsizing and de-culverting in this scenario
    for m in (q.get("measures") or []):
        if m["type"] in ("culvup", "daylight"):
            c = nearest_culvert(A, m["pts"][0], cl)
            if c and m["type"] == "culvup": resize[c["id"]] = (m["shape"], m["width"], m["height"] if m["shape"] == "box" else m["width"])
            elif c: opened[c["id"]] = m
    for k, c in enumerate(cl):
        shp, w, h, src = culvert_size(c, A.get("culverts_user"))
        if c["id"] in opened:
            dm = opened[c["id"]]; nodes = open_channel(f"{k}", c["pts"], dm["width"], dm["depth"])
            out["culverts"].append(dict(id=c["id"], name=c["name"], shape=shp, width=w, height=h, source="opened up in this scenario",
                                        modelled=False, opened=True, channel=dict(width=dm["width"], depth=dm["depth"], nodes=len(nodes))))
            continue
        if c["id"] in resize: (shp, w, h), src = resize[c["id"]], "upsized in this scenario"
        up = free_cell(*c["pts"][0], taken); dn = free_cell(*c["pts"][-1], taken | ({up} if up else set()))
        if not up or not dn or up == dn:
            out["culverts"].append(dict(id=c["id"], name=c["name"], shape=shp, width=w, height=h, source=src, modelled=False)); continue
        zu, zd = zcell(*up), zcell(*dn)
        # a blockage reduces the open area (a smaller pipe), and the chambers are sized to that opening
        we, he = (w * (1 - b) ** 0.5, h * (1 - b) ** 0.5) if shp == "circular" else (w, h * (1 - b))
        area = np.pi * we * we / 4 if shp == "circular" else we * he
        cu, cd = f"CU{k}", f"CD{k}"; iu, idn = zu - he - 0.1, zd - he - 0.1
        out["storage"] += [f"{cu} {iu:.3f} {zu - iu:.3f} 0 FUNCTIONAL 0 0 {H * H:.1f} 0 0", f"{cd} {idn:.3f} {zd - idn:.3f} 0 FUNCTIONAL 0 0 {H * H:.1f} 0 0"]
        link(f"cu{k}", *up, cu, area); link(f"cd{k}", *dn, cd, area)
        length = max(LineString(c["pts"]).length, H)
        out["conduits"].append(f"CV{k} {cu} {cd} {length:.1f} 0.015 {iu:.3f} {idn:.3f} 0 0")
        out["xsections"].append(f"CV{k} CIRCULAR {we:.3f} 0 0 0 1" if shp == "circular" else f"CV{k} RECT_CLOSED {he:.3f} {we:.3f} 0 0 1")
        out["culverts"].append(dict(id=c["id"], name=c["name"], shape=shp, width=w, height=h, source=src, modelled=True, link=f"CV{k}"))
    rules, n = [], 0
    ms = [d for m in ms for d in (m.get("dams", []) if m["type"] in DAM_TYPES else [m])]          # their dams
    for m in ms:
        n += 1
        if m["type"] == "tank":
            c = free_cell(*m["pts"][0], taken)
            if not c: continue
            j, i = c; z = zcell(j, i); inlet, tank = f"TI{n}", f"TS{n}"
            out["junctions"].append(f"{inlet} {z - 0.6:.3f} 0.6 0 0 0")
            area = m["volume"] / m["depth"]
            out["storage"].append(f"{tank} {z - 0.6 - m['depth']:.3f} {m['depth']:.2f} 0 FUNCTIONAL 0 0 {area:.1f} 0 0")
            dia = math.sqrt(4 * (m["inflow"] / (0.65 * math.sqrt(2 * 9.81 * 0.6))) / math.pi)      # passes the rate at 0.6 m head
            out["orifices"].append(f"OT{n} {inlet} {tank} SIDE {z - 0.6:.3f} 0.65 YES")
            out["xsections"].append(f"OT{n} CIRCULAR {dia:.3f} 0 0 0")
            out["coords"].append(f"{tank} {X0 + (i + .5) * H + 2:.1f} {Y1 - (j + .5) * H:.1f}")
            link(f"tank{n}", j, i, inlet, max(0.05, math.pi * dia ** 2 / 4 * 1.5))
        elif m["type"] == "pump":
            c = free_cell(*m["pts"][0], taken)
            if not c: continue
            j, i = c; z = zcell(j, i); well, dis = f"PW{n}", f"PD{n}"
            out["storage"].append(f"{well} {z - 3:.3f} 3.0 0 FUNCTIONAL 0 0 20 0 0")
            link(f"pin{n}", j, i, well, max(0.05, 2 * m["rate"] / (0.65 * math.sqrt(2 * 9.81 * 0.3))))
            if len(m["pts"]) > 1 and (c2 := free_cell(*m["pts"][1], taken)):
                j2, i2 = c2; out["outfalls"].append(f"{dis} {zcell(j2, i2):.3f} FREE"); link(f"pout{n}", j2, i2, dis)
            else:
                out["outfalls"].append(f"{dis} {z - 3:.3f} FREE"); out["coords"].append(f"{dis} {X0 + (i + .5) * H + 3:.1f} {Y1 - (j + .5) * H:.1f}")
            out["curves"] += [f"PC{n} PUMP2 0.0 {m['rate']:.4f}", f"PC{n} 3.0 {m['rate']:.4f}"]
            out["pumps"].append(f"P{n} {well} {dis} PC{n} ON {m['start']:.2f} 0.05")
        elif m["type"] == "leaky" and "bank" in m and m.get("gap_used", 0) > 0:      # (no opening: watertight)
            # Openings under the barrier wherever the ground either side is below the bank tops (the channel): a
            # chamber each side joined by an opening the height of the gap, laid out as for gates (always open).
            ln = LineString(m["pts"]); L = ln.length; k = 0
            for s in ([min(max(m.get("low_at", L / 2), H / 2), L - H / 2)] if m.get("single") else np.arange(H / 2, L, H)):
                p = ln.interpolate(s); a = ln.interpolate(min(s + 1, L)); b_ = ln.interpolate(max(s - 1, 0))
                dx, dy = a.x - b_.x, a.y - b_.y; nn = math.hypot(dx, dy) or 1; nx, ny = -dy / nn, dx / nn
                near_line = lambda x, y, ln=ln: ln.distance(shapely.Point(x, y)) < H * 1.6
                side = lambda x, y, sx=p.x, sy=p.y, nx=nx, ny=ny: (x - sx) * nx + (y - sy) * ny
                ca = free_cell(p.x + nx * H * 2.2, p.y + ny * H * 2.2, taken, lambda x, y: near_line(x, y) or side(x, y) <= 0)
                cb = free_cell(p.x - nx * H * 2.2, p.y - ny * H * 2.2, taken, lambda x, y: near_line(x, y) or side(x, y) >= 0)
                if not ca or not cb or ca == cb: continue
                za, zb = zcell(*ca), zcell(*cb)
                if max(za, zb) > m["bank"] - 0.05 and not m.get("beaver"): continue   # on the banks: water goes over it
                if m.get("beaver") and min(za, zb) >= m["crest"]: continue   # a low beaver dam: wherever either side is below it
                la, lb, lid = f"LA{n}_{k}", f"LB{n}_{k}", f"LO{n}_{k}"
                # One opening per channel cell, no larger than a gate's (LEAKY_OPEN_H x LEAKY_OPEN_W): larger or
                # side-by-side openings made the coupling oscillate (tested), so a wide or tall gap passes less here
                # than it would in the river, and the barrier holds back somewhat more than a real one.
                oh, ow = min(m["gap_used"], LEAKY_OPEN_H), (m["pipe"] if m.get("single") else min(LEAKY_OPEN_W, H))
                inv = min(za, zb) - oh - 0.1
                out["storage"] += [f"{la} {inv:.3f} {za - inv:.3f} 0 FUNCTIONAL 0 0 {H * H:.1f} 0 0",
                                   f"{lb} {inv:.3f} {zb - inv:.3f} 0 FUNCTIONAL 0 0 {H * H:.1f} 0 0"]
                link(f"l{n}a{k}", *ca, la, oh * ow); link(f"l{n}b{k}", *cb, lb, oh * ow)
                out["orifices"].append(f"{lid} {la} {lb} SIDE {inv:.3f} 0.65 NO")
                out["xsections"].append(f"{lid} RECT_CLOSED {oh:.2f} {ow:.2f} 0 0")
                k += 1
        elif m["type"] == "gate":
            ln = LineString(m["pts"]); L = ln.length; pairs = []
            for s in np.arange(H / 2, L, H):
                p = ln.interpolate(s); a = ln.interpolate(min(s + 1, L)); b_ = ln.interpolate(max(s - 1, 0))
                dx, dy = a.x - b_.x, a.y - b_.y; nn = math.hypot(dx, dy) or 1; nx, ny = -dy / nn, dx / nn
                near_wall = lambda x, y, ln=ln: ln.distance(shapely.Point(x, y)) < H * 1.6     # cells raised by the wall itself
                side = lambda x, y, sx=p.x, sy=p.y, nx=nx, ny=ny: (x - sx) * nx + (y - sy) * ny
                ca = free_cell(p.x + nx * H * 2.2, p.y + ny * H * 2.2, taken, lambda x, y: near_wall(x, y) or side(x, y) <= 0)
                cb = free_cell(p.x - nx * H * 2.2, p.y - ny * H * 2.2, taken, lambda x, y: near_wall(x, y) or side(x, y) >= 0)
                if not ca or not cb or ca == cb: continue
                ga, gb, gid = f"GA{n}_{len(pairs)}", f"GB{n}_{len(pairs)}", f"GO{n}_{len(pairs)}"
                # The engine exchanges water between a cell and a node only if the node's links fit beneath its top,
                # and large openings between small nodes oscillate. So each opening is a chamber either side with its
                # top at that side's ground, joined by a modest opening (GATE_OPEN_H x GATE_OPEN_W) that fits beneath
                # it, with the cell-chamber exchange area matched to the opening (tested: continuity well under 1%).
                za, zb = zcell(*ca), zcell(*cb); oh, ow = GATE_OPEN_H, min(GATE_OPEN_W, H)
                inv = min(za, zb) - oh - 0.1
                out["storage"] += [f"{ga} {inv:.3f} {za - inv:.3f} 0 FUNCTIONAL 0 0 {H * H:.1f} 0 0",
                                   f"{gb} {inv:.3f} {zb - inv:.3f} 0 FUNCTIONAL 0 0 {H * H:.1f} 0 0"]
                link(f"g{n}a{len(pairs)}", *ca, ga, oh * ow); link(f"g{n}b{len(pairs)}", *cb, gb, oh * ow)
                out["orifices"].append(f"{gid} {ga} {gb} SIDE {inv:.3f} 0.65 NO")
                out["xsections"].append(f"{gid} RECT_CLOSED {oh:.2f} {ow:.2f} 0 0")
                pairs.append((gid, ga, za - inv))            # chamber depth when water just covers the upstream ground
            if not pairs: continue
            if m["mode"] == "closed":
                rules.append(f"RULE R{n}\nIF SIMULATION TIME >= 0\nTHEN " + "\nAND ".join(f"ORIFICE {g} SETTING = 0" for g, *_ in pairs))
            elif m["mode"] == "time":
                hrs = m["close_min"] / 60
                rules.append(f"RULE R{n}\nIF SIMULATION TIME >= {hrs:.3f}\nTHEN " + "\nAND ".join(f"ORIFICE {g} SETTING = 0" for g, *_ in pairs)
                             + "\nELSE " + "\nAND ".join(f"ORIFICE {g} SETTING = 1" for g, *_ in pairs))
            elif m["mode"] == "level":
                # close once the water is close_level deep over the upstream ground at any of its openings
                cond = "\nOR ".join(f"NODE {a} DEPTH > {m['close_level'] + off:.2f}" for _, a, off in pairs)
                rules.append(f"RULE R{n}\nIF {cond}\nTHEN " + "\nAND ".join(f"ORIFICE {g} SETTING = 0" for g, *_ in pairs))
    out["controls"] = rules
    for k, parts in enumerate(tri): lines[t0 + k] = " ".join(parts)
    return out



def _structure_stats(rpt):
    """Tanks (largest volume held) and pumps (volume pumped) from the engine's report."""
    try:
        lines = Path(rpt).read_text(errors="ignore").split("\n")
    except Exception:
        return {}
    tank, pumped = 0.0, 0.0
    for l in lines:
        p = l.split()
        if len(p) >= 6 and p[0].startswith("TS"):
            try: tank += float(p[5]) * 1000
            except ValueError: pass
        if len(p) >= 7 and p[0].startswith("P") and p[0][1:].isdigit():
            try: pumped += float(p[6]) * 1000
            except ValueError: pass
    return dict(v_tanks=round(tank), v_pumped=round(pumped)) if (tank or pumped) else {}


def _measure_cells(A, m, shape):
    """Cells whose centres lie in an area measure, or within the width of a line measure."""
    from rasterio import features
    from rasterio.transform import from_origin
    from shapely.geometry import Polygon, LineString
    g = Polygon(m["pts"]) if m["type"] in AREA_TYPES else LineString(m["pts"]).buffer(max(m.get("width", A["H"]) / 2, A["H"] * 0.6))
    return features.rasterize([(g, 1)], out_shape=shape, transform=from_origin(A["X0"], A["Y1"], A["H"], A["H"])).astype(bool)


def _apply_surface_measures(A, q, lines, cache):
    """Permeable surfaces, rain gardens, swales, tree planting, hedges, buffer strips and soil management (soil:
    unpaved ground only): retag the cells they cover (infiltration and
    roughness). Only ordinary ground is changed (not rivers, roof drains, inflows or the burst). Woody debris dams
    only raise the roughness, of river cells too."""
    tagfor = {"permeable": "perm", "raingarden": "raing", "swale": "swale", "trees": "wood", "hedge": None, "soil": "soil",
              "pond": None, "trench": "trench", "wcross": "wood", "wripar": "wood", "wflood": "fwood"}
    ms = [m for m in (q.get("measures") or []) if m["type"] in tagfor]
    dams = [m for m in (q.get("measures") or []) if m["type"] == "debris"]
    if not ms and not dams:
        return set()
    tsq = np.load(cache / "mesh.npz")["tsq"]
    t0 = lines.index("[2D_TRIANGLES]") + 1
    used = set()
    # debris dams: rougher channel and banks under the band (infiltration unchanged, river cells included)
    for m in dams:
        n_ = DEBRIS_N[m["density"]]; cells = _measure_cells(A, m, (A["NY"], A["NX"]))
        for k in np.nonzero(cells[tsq[:, 0], tsq[:, 1]])[0]:
            parts = lines[t0 + k].split()
            if len(parts) >= 6 and parts[5] in OPEN_TAGS:
                parts[3] = f"{max(float(parts[3]), n_):.3f}"; lines[t0 + k] = " ".join(parts)
    for m in ms:
        tag = tagfor[m["type"]] or {"wetland": "wetl"}.get(m["kind"], m["kind"]); cells = _measure_cells(A, m, (A["NY"], A["NX"]))
        for k in np.nonzero(cells[tsq[:, 0], tsq[:, 1]])[0]:
            parts = lines[t0 + k].split()
            if len(parts) >= 6 and parts[5] in (("mixed", "green") if tag == "soil" else ("mixed", "green", "paved")):
                parts[5] = tag; parts[3] = f"{SUDS[tag][1]:.3f}"; lines[t0 + k] = " ".join(parts); used.add(tag)
    return used


def _roof_measures(A, q, meta, cache):
    """Drain id -> [(measure, roof area m2, buildings)] for green roofs, blue roofs and water butts: the buildings
    whose footprint cells lie in the measure's outline. A building takes the first such measure drawn over it."""
    ms = [m for m in (q.get("measures") or []) if m["type"] in ROOF_TYPES]
    p = cache / "roof_grp.npy"
    if not ms or not p.exists():
        return {}
    grp = np.load(p); H = A["H"]
    cnt = {int(g): int(n) for g, n in zip(*np.unique(grp[grp > 0], return_counts=True))}
    out, claimed = {}, set()
    for m in ms:
        sel = _measure_cells(A, m, grp.shape)
        gids = set(np.unique(grp[sel & (grp > 0)]).tolist()) - claimed; claimed |= gids
        for r_ in meta.get("roofs", []):
            gin = [g for g in r_.get("gids", []) if g in gids]
            if gin:
                out.setdefault(r_["id"], []).append((m, float(sum(cnt.get(g, 0) for g in gin) * H * H), len(gin)))
    return out


def _roof_runoff(rain, m, area=None, nb=1):
    """Runoff (mm/h per step) from roofs under a roof measure, from the rain (mm/h per step):
    green roofs: the substrate retains the first `retention` mm; what drains is delayed through a linear store
      (time constant 30 minutes). Indicative extensive green roof.
    blue roofs: water is held up to `storage` mm and let out at no more than `release` mm/h through a restricted
      outlet; above that it overflows at once. All of it is released in the end.
    water butts: `litres` per building, empty at the start, fill first (litres x buildings / roof area mm); once
      full the rest runs off as usual. What they hold stays in them during the event."""
    dt = STEP_MIN / 60.0; out = []
    t = m["type"]
    if t == "blueroof":
        S, qmax = m.get("storage", 50.0), m.get("release", 5.0)
        tail = int(min(np.ceil(S / qmax / dt), 24 * 60 / STEP_MIN))      # long enough to empty, at most a day
        store = 0.0
        for r in list(rain) + [0.0] * tail:
            store += r * dt; q_ = min(store, qmax * dt); store -= q_
            over = max(0.0, store - S); store -= over
            out.append((q_ + over) / dt)
        return np.array(out)
    if t == "butts":
        R = m.get("litres", 200.0) * nb / max(area or 1.0, 1.0)            # litres per m2 of roof = mm
        store = 0.0
        for r in rain:
            store += r * dt; spill = max(0.0, store - R); store -= spill
            out.append(spill / dt)
        return np.array(out)
    ret = m.get("retention", 15.0); k = 0.5                                  # green roof; hours
    store, slow = 0.0, 0.0
    for r in list(rain) + [0.0] * 12:                              # an hour of tail after the rain
        store += r * dt
        spill = max(0.0, store - ret); store -= spill
        slow += spill; q_ = slow * (1 - np.exp(-dt / k)); slow -= q_
        out.append(q_ / dt)
    return np.array(out)


def _green_roof_runoff(rain, q):
    """Runoff from green roofs (mm/h per step), with the largest retention among the green roofs drawn."""
    ms = [m for m in (q.get("measures") or []) if m["type"] == "greenroof"]
    return _roof_runoff(rain, dict(type="greenroof", retention=max(m.get("retention", 15.0) for m in ms) if ms else 15.0))



HAZ_RGBA = [(0, 0, 0, 0), (250, 220, 120, 190), (240, 150, 60, 210), (205, 70, 50, 225), (120, 20, 60, 235)]
HAZ_NAMES = ["", "Low (caution)", "Moderate (danger for some)", "Significant (danger for most)", "Extreme (danger for all)"]


def _rgba_hazard(cls):
    c = np.clip(np.nan_to_num(np.round(cls)), 0, 4).astype(int)
    return np.array(HAZ_RGBA, np.uint8)[c]


def _hazard_stats(HZC, excl, H):
    land = ~excl
    return {f"hazard{k}_ha": round(float(((HZC == k) & land).sum() * H * H / 1e4), 2) for k in range(1, 5)}


SITE_KINDS = {"school": "School", "kindergarten": "Nursery", "college": "College", "university": "University",
              "hospital": "Hospital", "clinic": "Clinic", "doctors": "GP surgery", "nursing_home": "Care home",
              "social_facility": "Care or social facility", "fire_station": "Fire station", "police": "Police station",
              "station": "Railway station", "townhall": "Town hall"}


from areas import ROADW  # noqa: E402  (road widths by OpenStreetMap highway type)


def _roads_and_sites(A, MD, excl):
    """Roads impassable to cars (max depth over 0.3 m) and key sites with water over 0.3 m at their entrance
    (within 15 m), from the area's OpenStreetMap data."""
    import json as _j
    from shapely.geometry import LineString, Point, Polygon
    from pyproj import Transformer
    d = Path(A["dir"]); H, X0, Y1, NX, NY = A["H"], A["X0"], A["Y1"], A["NX"], A["NY"]
    try:
        osm = _j.loads((d / "data" / "osm.json").read_text())["elements"]
    except Exception:
        return {}
    tf = Transformer.from_crs(4326, 27700, always_xy=True).transform
    md = np.where(excl, np.nan, MD)
    cell = lambda x, y: (int((Y1 - y) // H), int((x - X0) // H))
    roads, length = {}, {"over_0_3": 0.0, "over_0_1": 0.0, "total": 0.0}
    sites = []
    for e in osm:
        tg = e.get("tags", {})
        g = e.get("geometry")
        if e["type"] == "way" and g and tg.get("highway") in ROADW and not tg.get("bridge") and not tg.get("tunnel"):
            xs, ys = tf([p["lon"] for p in g], [p["lat"] for p in g]); ln = LineString(list(zip(xs, ys)))
            for s in np.arange(1.25, ln.length, 2.5):
                p = ln.interpolate(s); j, i = cell(p.x, p.y)
                if not (0 <= j < NY and 0 <= i < NX) or not np.isfinite(md[j, i]): continue
                length["total"] += 2.5; dv = md[j, i]
                if dv > 0.1: length["over_0_1"] += 2.5
                if dv > 0.3:
                    length["over_0_3"] += 2.5; nm = tg.get("name") or tg.get("ref") or "Unnamed road"
                    r = roads.setdefault(nm, [0.0, 0.0]); r[0] += 2.5; r[1] = max(r[1], float(dv))
        kind = tg.get("amenity") if tg.get("amenity") in SITE_KINDS else ("station" if tg.get("railway") == "station" else
               ("nursing_home" if tg.get("social_facility") == "nursing_home" else None))
        if kind:
            if e["type"] == "node": x, y = tf(e["lon"], e["lat"])
            elif g:
                xs, ys = tf([p["lon"] for p in g], [p["lat"] for p in g])
                c_ = Polygon(list(zip(xs, ys))).centroid if len(g) > 3 else Point(xs[0], ys[0]); x, y = c_.x, c_.y
            else: continue
            j, i = cell(x, y); r_ = int(np.ceil(15 / H))
            if not (0 <= j < NY and 0 <= i < NX): continue
            win = md[max(j - r_, 0):j + r_ + 1, max(i - r_, 0):i + r_ + 1]
            dv = float(np.nanmax(win)) if np.isfinite(win).any() else 0.0
            sites.append(dict(name=tg.get("name") or SITE_KINDS[kind], kind=SITE_KINDS[kind], depth=round(dv, 2)))
    hit = sorted([s for s in sites if s["depth"] > 0.3], key=lambda s: -s["depth"])
    top = sorted(roads.items(), key=lambda kv: -kv[1][0])[:8]
    return dict(roads_km=round(length["total"] / 1000, 2), roads_over_0_3_km=round(length["over_0_3"] / 1000, 2),
                roads_over_0_1_km=round(length["over_0_1"] / 1000, 2),
                roads_worst=[dict(name=k, m=round(v[0]), depth=round(v[1], 2)) for k, v in top],
                sites_total=len(sites), sites_affected=len(hit), sites_list=hit[:12])



# Direct flood damage to buildings: JRC global flood depth-damage functions (Huizinga, de Moel and Szewczyk 2017,
# EUR 28552 EN, doi:10.2760/16510), European damage curves and the United Kingdom's building-based maximum damage
# values (structure + content, euros per m2 of building, 2010 price level), read from the JRC database
# (copy_of_global_flood_depth-damage_functions__30102017.xlsx).
JRC_DEPTH = [0, 0.5, 1, 1.5, 2, 3, 4, 5, 6]
JRC_EUROPE = {"residential": [0, 0.25, 0.40, 0.50, 0.60, 0.75, 0.85, 0.95, 1.00],
              "commercial":  [0, 0.15, 0.30, 0.45, 0.55, 0.75, 0.90, 1.00, 1.00],
              "industrial":  [0, 0.15, 0.27, 0.40, 0.52, 0.70, 0.85, 1.00, 1.00]}
JRC_UK_MAX = {"residential": 758.12, "commercial": 1053.19, "industrial": 855.95}      # EUR/m2, 2010 prices


def pfr_by_building(A, measures, shape):
    """Building id (in bld_ids.npy) -> (resistance height m, damage reduction %) from the property resilience
    measures drawn over it; the highest of each where several overlap."""
    out = {}
    if not measures or not (Path(A["dir"]) / "cache" / "bld_ids.npy").exists():
        return out
    bid = np.load(Path(A["dir"]) / "cache" / "bld_ids.npy")
    for m in measures:
        if m["type"] not in ("resist", "recover"): continue
        cells = _measure_cells(A, m, bid.shape)
        for k in np.unique(bid[cells & (bid > 0)]).tolist():
            h, r = out.get(k, (0.0, 0.0))
            out[k] = (max(h, m.get("height", 0.0)) if m["type"] == "resist" else h,
                      max(r, m.get("reduction", 0.0)) if m["type"] == "recover" else r)
    return out


def building_damage(dv, b, factor=1.0, pfr=(0.0, 0.0)):
    """Damage (EUR) to one building with water `dv` m deep beside it: JRC curve for its type x footprint area. With
    resistance, none while the water stays below its height (above it, water gets in and the damage is as without);
    with recoverability, that much less once water is in."""
    if dv <= 0.02 or dv <= pfr[0]:
        return 0.0
    t = b.get("type", "residential")
    return float(np.interp(min(dv, 6.0), JRC_DEPTH, JRC_EUROPE[t])) * JRC_UK_MAX[t] * b["area"] * factor * (1 - pfr[1] / 100)


def _damage(A, MD, keep_mask, factor=1.0, measures=None):
    """Estimated direct damage to buildings for this run: for each building, the deepest water on the open ground
    beside it, the JRC European curve for its type (from OpenStreetMap tags) and its footprint area, less what
    property resilience measures save."""
    from scipy import ndimage
    import json as _j
    cache = Path(A["dir"]) / "cache"
    if not (cache / "bld_ids.npy").exists() or not (cache / "bld_meta.json").exists():
        return {}
    bid = np.load(cache / "bld_ids.npy"); meta = _j.loads((cache / "bld_meta.json").read_text())
    if bid.shape != MD.shape or not bid.any():
        return {}
    md = np.nan_to_num(MD, nan=0.0)
    if keep_mask is not None: md = np.where(keep_mask, md, 0)
    around = ndimage.maximum_filter(md, size=3)
    ids = np.unique(bid[bid > 0]); depth = np.asarray(ndimage.maximum(around, labels=bid, index=ids))
    pfr = pfr_by_building(A, measures, bid.shape)
    total, by_type, n, saved, kept_dry = 0.0, {}, 0, 0.0, 0
    for k, dv in zip(ids, depth):
        if dv <= 0.02 or k - 1 >= len(meta): continue
        b = meta[k - 1]; t = b.get("type", "residential"); p_ = pfr.get(int(k), (0.0, 0.0))
        eur = building_damage(dv, b, factor, p_)
        if p_ != (0.0, 0.0):
            saved += building_damage(dv, b, factor) - eur; kept_dry += int(dv <= p_[0])
        if eur <= 0: continue
        total += eur; by_type[t] = by_type.get(t, 0) + eur; n += 1
    out = dict(damage_eur=round(total), damage_by_type={t: round(v) for t, v in by_type.items()}, buildings_damaged=n,
               damage_factor=factor)
    if pfr:
        out.update(pfr_buildings=len(pfr), pfr_kept_dry=kept_dry, pfr_saved_eur=round(saved))
    return out



def _write_cf(path, A, q, f, grid, minutes, MD, MV, HZC):
    """Time series of the run on the model's grid as CF-1.8 NetCDF: depth, water level and speed at every saved
    frame, plus maxima, hazard class and ground level. British National Grid; opens in QGIS, ArcGIS Pro, xarray."""
    import netCDF4, datetime as _dt
    from pyproj import CRS
    H, X0, Y1, NX, NY = A["H"], A["X0"], A["Y1"], A["NX"], A["NY"]
    nc = netCDF4.Dataset(str(path), "w", format="NETCDF4")
    try:
        nc.createDimension("time", None); nc.createDimension("y", NY); nc.createDimension("x", NX)
        x = nc.createVariable("x", "f8", ("x",)); x[:] = X0 + (np.arange(NX) + 0.5) * H
        x.standard_name, x.long_name, x.units, x.axis = "projection_x_coordinate", "easting", "m", "X"
        y = nc.createVariable("y", "f8", ("y",)); y[:] = Y1 - (np.arange(NY) + 0.5) * H
        y.standard_name, y.long_name, y.units, y.axis = "projection_y_coordinate", "northing", "m", "Y"
        crs = nc.createVariable("crs", "i4")
        for k, v in CRS.from_epsg(27700).to_cf().items(): setattr(crs, k, v)
        t = nc.createVariable("time", "f8", ("time",)); t[:] = np.asarray(minutes, float)
        if q.get("tide_mode") == "recorded" and q.get("tide_start"):
            t.units = f"minutes since {_dt.datetime.fromisoformat(q['tide_start']).strftime('%Y-%m-%d %H:%M:%S')}"
        else:
            t.units = "minutes since 2000-01-01 00:00:00"
            t.comment = "Minutes from the start of the scenario; the date is nominal (designed storm)."
        t.standard_name, t.calendar, t.axis = "time", "standard", "T"
        def var(name, dims, dtype="f4", **att):
            v = nc.createVariable(name, dtype, dims, zlib=True, complevel=4, shuffle=True,
                                  fill_value=(np.float32(-9999.0) if dtype == "f4" else np.int8(-1)),
                                  least_significant_digit=(3 if dtype == "f4" else None))
            v.grid_mapping = "crs"
            for k, val in att.items(): setattr(v, k, val)
            return v
        datum = "Ordnance Datum Belfast" if A["Y1"] < 600000 and A["X0"] < 200000 else "Ordnance Datum Newlyn"
        dv = var("depth", ("time", "y", "x"), long_name="water depth", units="m")
        hv = var("water_level", ("time", "y", "x"), long_name="water surface level", units="m",
                 standard_name="water_surface_height_above_reference_datum", reference_datum=datum)
        sv = var("speed", ("time", "y", "x"), long_name="water speed (depth-averaged)", units="m s-1")
        depth, head = f["Mesh2_face_depth"], f["Mesh2_face_head"]
        vx, vy = (f["Mesh2_face_vx"], f["Mesh2_face_vy"]) if "Mesh2_face_vx" in f else (None, None)
        for k in range(depth.shape[0]):
            dk = np.asarray(depth[k]); g = grid(dk)
            dv[k] = np.where(np.isfinite(g), g, -9999.0)
            hk = grid(np.asarray(head[k])); hv[k] = np.where(np.isfinite(hk), hk, -9999.0)
            if vx is not None:
                sk = grid(np.where(dk > 0.001, np.hypot(np.asarray(vx[k]), np.asarray(vy[k])), 0.0)); sv[k] = np.where(np.isfinite(sk), sk, -9999.0)
        for name, arr, att in (("max_depth", MD, dict(long_name="maximum water depth", units="m")),
                               ("max_speed", MV, dict(long_name="maximum water speed", units="m s-1")),
                               ("ground_level", grid(np.asarray(f["Mesh2_face_z"][:])), dict(long_name="ground level of the model cell",
                                standard_name="surface_altitude", units="m", reference_datum=datum))):
            v = var(name, ("y", "x"), **att); v[:] = np.where(np.isfinite(arr), arr, -9999.0)
        hz = var("hazard_class", ("y", "x"), dtype="i1", long_name="hazard to people (Defra/EA FD2320)",
                 flag_values=np.array([0, 1, 2, 3, 4], np.int8), flag_meanings="none low moderate significant extreme")
        hz[:] = np.where(np.isfinite(MD), HZC.astype(np.int8), np.int8(-1))
        nc.Conventions = "CF-1.8"
        nc.title = f"UK Flood Sandbox: {A['name']}"
        nc.institution = "UK Flood Sandbox (local run)"
        nc.source = "OpenSWMM 6 two-dimensional surface model; triangle results averaged to the model's square cells"
        nc.history = f"{_dt.datetime.now().strftime('%Y-%m-%d %H:%M')} written by UK Flood Sandbox"
        nc.references = "Hazard: Defra/EA FD2320. Terrain: national LiDAR (Open Government Licence). Map data (c) OpenStreetMap contributors."
        nc.comment = (f"Scenario: {q.get('depth', 0)} mm of rain in {q.get('duration', 0)} min ({q.get('profile', '')}), "
                      f"{q.get('sim', 0)} h simulated; {len(q.get('measures') or [])} user defences. Indicative results.")
        nc.scenario_json = json.dumps({k: v for k, v in q.items() if k not in ("measures",)})[:20000]
    finally:
        nc.close()


def _buildings_affected(A, MD, keep_mask=None, threshold=0.3):
    """Buildings with water deeper than `threshold` m on the open ground right beside them."""
    from scipy import ndimage
    p = Path(A["dir"]) / "cache" / "bld_ids.npy"
    if not p.exists():
        return {}
    bid = np.load(p)
    if bid.shape != MD.shape or not bid.any():
        return {}
    md = np.nan_to_num(MD, nan=0.0)
    if keep_mask is not None: md = np.where(keep_mask, md, 0)
    around = ndimage.maximum_filter(md, size=3)
    ids = np.unique(bid[bid > 0])
    mx = ndimage.maximum(around, labels=bid, index=ids)
    return dict(buildings_total=int(len(ids)), buildings_affected=int((np.asarray(mx) > threshold).sum()))


def postprocess(A, h5path, q, forcing, runtime_s):
    import h5py
    from pyproj import Transformer
    H, X0, Y1, NX, NY = A["H"], A["X0"], A["Y1"], A["NX"], A["NY"]
    m = np.load(Path(A["dir"]) / "cache" / "mesh.npz"); tsq, is_chan = m["tsq"], m["is_chan"]
    meta = areas.mesh_meta(A); F = A["features"]
    def grid(vals):
        g, c = np.zeros((NY, NX)), np.zeros((NY, NX))
        np.add.at(g, (tsq[:, 0], tsq[:, 1]), vals); np.add.at(c, (tsq[:, 0], tsq[:, 1]), 1)
        out = np.full((NY, NX), np.nan); k = c > 0; out[k] = g[k] / c[k]; return out
    f = h5py.File(h5path, "r")
    t = f["time"][:]; minutes = np.round((t - t[0]) * 1440 + forcing["report_step"]).astype(int)
    depth = f["Mesh2_face_depth"]; flux = f["Mesh2_edge_flux"]
    mdt = f["Mesh2_face_max_depth"][:]
    MD, MV = grid(mdt), grid(f["Mesh2_face_max_velocity"][:])
    # hazard to people (Defra/EA FD2320): HR = d (v + 0.5) + DF, with DF = 1 where d > 0.25 m (urban debris factor);
    # worked out at every saved frame from that frame's depth and speed, and the highest value kept
    HZ = np.zeros_like(MD)
    if "Mesh2_face_vx" in f:
        vx_, vy_ = f["Mesh2_face_vx"], f["Mesh2_face_vy"]
        for k in range(depth.shape[0]):
            dk = np.asarray(depth[k]); vk = np.hypot(np.asarray(vx_[k]), np.asarray(vy_[k]))
            hr = dk * (np.minimum(vk, 10.0) + 0.5) + np.where(dk > 0.25, 1.0, 0.0)
            HZ = np.fmax(HZ, grid(np.where(dk > 0.1, hr, 0.0)))     # rated where at least 0.1 m deep
    else:
        HZ = np.nan_to_num(MD) * (np.minimum(np.nan_to_num(MV), 10) + 0.5) + np.where(np.nan_to_num(MD) > 0.25, 1.0, 0.0)
    HZC = np.digitize(np.nan_to_num(HZ), [0.001, 0.75, 1.25, 2.0]).astype(np.uint8)   # 0 none, 1 low .. 4 extreme
    warp, bounds = _warper(A)
    frames, cells_u8 = [], []
    q8 = lambda a, step: base64.b64encode(np.clip(np.round(np.nan_to_num(a, nan=0) / step), 0, 255).astype(np.uint8).tobytes()).decode()
    for k in range(depth.shape[0]):
        gk = grid(depth[k])
        frames.append(_png(_rgba_depth(warp(gk))))
        cells_u8.append(q8(gk, 0.02))                      # depth per model cell, 2 cm steps (for the 3D view)
    outlet = [(c, e) for c, e in meta.get("bc", [])] + [(c, e) for c, e, s in meta.get("outflow", [])]
    if outlet:
        cs = np.array([c for c, e in outlet]); es = np.array([e for c, e in outlet])
        qout = np.array([float(flux[k][cs, es].sum()) for k in range(flux.shape[0])])
    else:
        qout = np.zeros(len(minutes))
    mb = {k: float(f[f"mass_balance_2d/{k}"][()]) for k in f["mass_balance_2d"]}
    # every inflow and outflow term of the 2D surface, including exchanges with 1D elements (tanks, pumps, gates)
    vin = mb.get("init_storage", 0.0) + sum(v for k, v in mb.items() if k.endswith("_in"))
    vout = mb.get("final_storage", 0.0) + sum(v for k, v in mb.items() if k.endswith("_out"))
    v1d_net = sum(v for k, v in mb.items() if k.endswith("_out") and ("drain" in k or "1d" in k.lower())) - \
              sum(v for k, v in mb.items() if k.endswith("_in") and ("spill" in k or "1d" in k.lower()))
    from scipy import ndimage
    is_tyne = m["is_tyne"] if "is_tyne" in m else np.zeros_like(is_chan)
    is_water = m["is_water"] if "is_water" in m else np.zeros_like(is_chan)
    # permanent water (the Tyne, mapped ponds, basins and docks) is not "flooding": keep it and its edge cells
    # out of the land statistics
    # a 15 m margin also covers unmapped foreshore and quay-wall cells along tidal rivers
    is_tyne = ndimage.binary_dilation(is_tyne | is_water, iterations=max(1, round(15 / H))) if (is_tyne.any() or is_water.any()) else is_tyne
    # user storage basins hold water on purpose: not counted as flooding either
    basins = [mm_ for mm_ in (q.get("measures") or []) if mm_["type"] in ("basin", "pond")]
    if basins:
        from rasterio import features as _f
        from rasterio.transform import from_origin as _fo
        from shapely.geometry import Polygon as _P
        bm = _f.rasterize([(_P(b["pts"]), 1) for b in basins], out_shape=MD.shape, transform=_fo(A["X0"], A["Y1"], H, H)).astype(bool)
        is_tyne = is_tyne | bm
    MDl = np.where(is_tyne, np.nan, MD); MVl = np.where(is_tyne, np.nan, MV)
    if "inside" in m and A["features"].get("auto_outflow"):       # boundary cells: drawdown at open edges
        rim = m["inside"] & ~ndimage.binary_erosion(m["inside"], iterations=2)
        MVl = np.where(rim, np.nan, MVl)
    off = np.where(is_chan | is_tyne, np.nan, MD)
    if np.all(np.isnan(off)): off = np.nan_to_num(MD)
    jo, io_ = np.unravel_index(np.nanargmax(off), off.shape)
    area_ha = lambda a, th: round(float(np.nansum(a > th)) * H * H / 1e4, 2)
    kpk = int(np.argmax(qout))
    culv_depth = float(max(mdt[c] for c, e in meta["bc"])) if F.get("culvert") else None
    rain_mm = q["depth"] * (1 + q["uplift"] / 100)
    v_r1d = forcing.get("v_river_1d", 0.0)                  # river water fed into an imported open channel
    tot_in = forcing["v_river_in"] - v_r1d + forcing["v_burst_in"] + forcing.get("v_roof_in", 0)
    share = mb["outfall_in"] / tot_in if tot_in > 0 else 0
    spd = np.where(MDl > 0.05, MVl, np.nan)
    if F.get("culvert"): spd = spd[:NY - 3]          # skip the outlet drawdown rows
    stats = dict(
        rain_mm=round(rain_mm, 1), peak_mm_h=round(float(max(forcing["rain"], default=0)), 1), culvert_depth=
        round(culv_depth, 2) if culv_depth is not None else None,
        wet10_ha=area_ha(MDl, 0.1), wet30_ha=area_ha(MDl, 0.3), wet30_off_ha=area_ha(off, 0.3),
        max_depth=round(float(np.nanmax(MDl)), 2), max_depth_off=round(float(np.nanmax(off)), 2),
        max_speed=round(float(np.nanmax(np.where(spd > 10, np.nan, spd))) if (np.isfinite(spd) & (spd <= 10)).any() else 0.0, 2),
        **_buildings_affected(A, MD, m["keep"] if "keep" in m else None),
        **_hazard_stats(HZC, is_tyne, H),
        **_damage(A, MD, m["keep"] if "keep" in m else None, float(q.get("damage_factor", 1.0)), q.get("measures")),
        measures_cost=round(sum(float(mm_.get("cost") or 0) for mm_ in (q.get("measures") or []))),
        **_roads_and_sites(A, MD, is_tyne),
        measures=len(q.get("measures") or []),
        speed_artefact_cells=int(np.nansum(spd > 10)),   # unphysical speeds at steep drops (engine instability), excluded
        peak_out=round(float(qout.max()), 2), peak_out_min=int(minutes[kpk]),
        v_rain=round(mb["rainfall_in"]), v_river=round((forcing["v_river_in"] - v_r1d) * share + v_r1d), v_burst=round(forcing["v_burst_in"] * share),
        v_roof=round(forcing.get("v_roof_in", 0) * share), roof_area_ha=round(forcing.get("roof_area_m2", 0) / 1e4, 2),
        v_out=round(mb["boundary_out"]), v_infil=round(mb["infil_out"]), v_stored=round(mb["final_storage"]),
        v_est_in=round(mb["boundary_in"]), v_init=round(mb["init_storage"]),
        mb_error_pct=round(100 * (vin - vout) / vin, 3) if vin else 0.0,
        v_1d_held=round(v1d_net), mb_terms={k: round(v) for k, v in mb.items()},
        **_structure_stats(Path(h5path).with_suffix(".rpt")),
        **(sewer.stats(Path(h5path).with_suffix(".rpt"), Path(h5path).with_name("sewer_nodes.json")) if q.get("sewer") else {}),
        runtime_s=round(runtime_s, 1), cells=meta["n_cells"],
        est_max=round(max(max(forcing["estuary"]["up"]), max(forcing["estuary"]["down"])), 2) if forcing.get("estuary") else None,
        est_min=round(min(min(forcing["estuary"]["up"]), min(forcing["estuary"]["down"])), 2) if forcing.get("estuary") else None,
        est_river=forcing["estuary"]["river"] if forcing.get("estuary") else None)
    tf = Transformer.from_crs(27700, 4326, always_xy=True)
    lon, lat = tf.transform(X0 + (io_ + .5) * H, Y1 - (jo + .5) * H)
    bl = None
    if q["burst"]:
        j, i = q["burst_cell"]; lon_b, lat_b = tf.transform(X0 + (i + .5) * H, Y1 - (j + .5) * H); bl = [lat_b, lon_b]
    cells = dict(depth_u8=cells_u8, maxd_u8=q8(MD, 0.02), maxv_u8=q8(MV, 0.05), hazard_u8=q8(HZC.astype(float), 1.0), NX=NX, NY=NY)
    try:                                                    # full time series for GIS and analysis (CF NetCDF)
        _write_cf(Path(h5path).with_name("time_series.nc"), A, q, f, grid, minutes, MD, MV, HZC)
    except Exception as ex:
        print("time series not written:", ex)
    return dict(area=A["id"], params=q, stats=stats, burst_at=bl, frames=frames, cells=cells, minutes=minutes.tolist(),
                qout=qout.round(2).tolist(), maxd=_png(_rgba_depth(warp(MD))), speed=_png(_rgba_speed(warp(MV), warp(MD))),
                hazard=_png(_rgba_hazard(warp(HZC.astype(float)))),
                bounds=bounds, deepest_off=[lat, lon], forcing=forcing)
