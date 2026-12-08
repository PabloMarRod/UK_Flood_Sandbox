"""Flood defences and other measures a user draws: what each takes (check_measures), how it changes the ground
(apply_measures and the helpers for leaky barriers, dams, culverts, new river courses), the ground cover it gives
(_apply_surface_measures, SUDS) and what runs off roofs under it (_roof_measures, _roof_runoff). Moved out of
core.py, which writes and runs the model and still imports all of these under their old names.
"""
import json, math
from pathlib import Path
import numpy as np


LEAKY_OPEN_H, LEAKY_OPEN_W = 0.5, 1.0     # m, opening under a leaky barrier, one per channel cell (as gates)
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
    from core import STEP_MIN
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
