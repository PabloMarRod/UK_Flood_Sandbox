"""A recognisable name for a newly drawn area, such as "Heaton, Newcastle upon Tyne", from OpenStreetMap's reverse
lookup (Nominatim) at the area's centre. One request per drawn area, with the app's User-Agent (net.py), as
Nominatim's usage policy asks; offline or on any error there is simply no suggestion and the person types a name."""
import net  # noqa: F401  (user agent, certificates)
import requests

REVERSE = "https://nominatim.openstreetmap.org/reverse"
LOCAL = ("neighbourhood", "quarter", "suburb", "village", "hamlet")        # the most local name first
SETTLEMENT = ("city", "town", "village", "county")
_cache = {}


def name_from_address(addr):
    """'<local place>, <city or town or county>', or '<town>, <county>', or whatever single name there is."""
    local = next((addr[k] for k in LOCAL if addr.get(k)), None)
    if local:
        wider = next((addr[k] for k in SETTLEMENT if addr.get(k) and addr[k] != local), None)
        return f"{local}, {wider}" if wider else local
    town = next((addr[k] for k in ("city", "town") if addr.get(k)), None)
    county = addr.get("county")
    if town:
        return f"{town}, {county}" if county and county != town else town
    return county or None


def _fetch(url, params, timeout):
    r = requests.get(url, params=params, timeout=timeout)
    r.raise_for_status()
    return r.json()


def suggest_name(lat, lon, fetch=None):
    key = (round(lat, 3), round(lon, 3))
    if key in _cache and fetch is None:
        return _cache[key]
    try:
        d = (fetch or _fetch)(REVERSE, {"format": "jsonv2", "lat": lat, "lon": lon, "zoom": 14,
                                         "addressdetails": 1}, 8)
        name = name_from_address(d.get("address") or {})
    except Exception:
        return None
    if name:
        name = name[:60]
        if fetch is None: _cache[key] = name
    return name
