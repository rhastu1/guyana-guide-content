#!/usr/bin/env python3
"""Refreshes weather.json for the Guyana Guide app.

Weather data: MET Norway Locationforecast 2.0 (https://api.met.no), licensed
CC BY 4.0. The app credits "Weather data: MET Norway (CC BY 4.0)".

Runs inside the cricket workflow, which fires every 10 minutes. To follow
MET Norway's terms of service, the script:
  * identifies itself with a User-Agent that names the app and a contact;
  * fetches at most about once an hour (with a random extra delay, so the
    requests don't land on the hour), and never before a response's Expires;
  * sends If-Modified-Since so unchanged data isn't downloaded again;
  * keeps coordinates to 4 decimals;
  * backs off for an hour after a 429 or other error.
The app never contacts MET Norway: it reads the saved weather.json.

Usage: weather_update.py PREVIOUS_JSON OUTPUT_JSON
Writes OUTPUT_JSON only when it fetched something.
"""
import json
import random
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

URL = "https://api.met.no/weatherapi/locationforecast/2.0/complete"
USER_AGENT = "GuyanaGuide/1.6 github.com/rhastu1/guyana-guide-content guyanaguide@gmail.com"
MIN_GAP = timedelta(minutes=55)
LOCAL = timezone(timedelta(hours=-4))   # Guyana time, no daylight saving
DAYS = 4                                # today and the next 3 days

PLACES = [
    {"id": "georgetown", "name": "Georgetown", "note": "Capital and coast",
     "lat": 6.8013, "lon": -58.1551, "altitude": 2},
    {"id": "kaieteur", "name": "Kaieteur Falls", "note": "Morning flights usually see the falls best",
     "lat": 5.1753, "lon": -59.4808, "altitude": 450},
    {"id": "lethem", "name": "Lethem", "note": "Rupununi savannah",
     "lat": 3.3803, "lon": -59.7968, "altitude": 100},
]


def parse_time(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def fetch(place, last_modified):
    query = "lat=%.4f&lon=%.4f&altitude=%d" % (place["lat"], place["lon"], place["altitude"])
    req = urllib.request.Request(URL + "?" + query, headers={
        "User-Agent": USER_AGENT,
        "Accept-Encoding": "gzip, deflate",
    })
    if last_modified:
        req.add_header("If-Modified-Since", last_modified)
    try:
        with urllib.request.urlopen(req, timeout=20) as res:
            body = res.read()
            if res.headers.get("Content-Encoding") == "gzip":
                import gzip
                body = gzip.decompress(body)
            return 200, json.loads(body), res.headers
    except urllib.error.HTTPError as e:
        return e.code, None, e.headers


def heat_index_c(t, rh):
    """Feels-like temperature (NOAA heat index) in Celsius; plain temperature when cool."""
    f = t * 9 / 5 + 32
    if f < 80 or rh is None:
        return t
    hi = (-42.379 + 2.04901523 * f + 10.14333127 * rh - 0.22475541 * f * rh
          - 0.00683783 * f * f - 0.05481717 * rh * rh + 0.00122874 * f * f * rh
          + 0.00085282 * f * rh * rh - 0.00000199 * f * f * rh * rh)
    return (hi - 32) * 5 / 9


def summarise(data, now):
    series = data["properties"]["timeseries"]
    first = series[0]
    inst = first["data"]["instant"]["details"]
    temp = inst.get("air_temperature")
    rh = inst.get("relative_humidity")
    n1 = first["data"].get("next_1_hours", {})
    n6 = first["data"].get("next_6_hours", {})
    current = {
        "time": first["time"],
        "temp": round(temp, 1) if temp is not None else None,
        "feels": round(heat_index_c(temp, rh)) if temp is not None else None,
        "humidity": round(rh) if rh is not None else None,
        "wind_kmh": round(inst.get("wind_speed", 0) * 3.6),
        "symbol": n1.get("summary", {}).get("symbol_code") or n6.get("summary", {}).get("symbol_code"),
        "next6_symbol": n6.get("summary", {}).get("symbol_code"),
        "next6_rain_mm": n6.get("details", {}).get("precipitation_amount"),
    }

    days = {}
    covered = None
    today = now.astimezone(LOCAL).date()
    for step in series:
        t = parse_time(step["time"])
        local = t.astimezone(LOCAL)
        d = local.date()
        if (d - today).days >= DAYS:
            break
        day = days.setdefault(d, {"temps": [], "rain": 0.0, "symbols": []})
        temp_i = step["data"]["instant"]["details"].get("air_temperature")
        if temp_i is not None:
            day["temps"].append(temp_i)
        n6s = step["data"].get("next_6_hours")
        if n6s:
            det = n6s.get("details", {})
            for k in ("air_temperature_max", "air_temperature_min"):
                if det.get(k) is not None:
                    day["temps"].append(det[k])
            sym = n6s.get("summary", {}).get("symbol_code")
            if sym and 6 <= local.hour <= 15:
                day["symbols"].append(sym)
        if covered and t < covered:
            continue
        n1s = step["data"].get("next_1_hours")
        if n1s and n1s.get("details", {}).get("precipitation_amount") is not None:
            day["rain"] += n1s["details"]["precipitation_amount"]
            covered = t + timedelta(hours=1)
        elif n6s and n6s.get("details", {}).get("precipitation_amount") is not None:
            day["rain"] += n6s["details"]["precipitation_amount"]
            covered = t + timedelta(hours=6)

    out_days = []
    for d in sorted(days):
        v = days[d]
        if not v["temps"]:
            continue
        sym = v["symbols"][len(v["symbols"]) // 2] if v["symbols"] else None
        # The icon should agree with the day's rain total, not just midday.
        wet = sym and any(w in sym for w in ("rain", "sleet", "thunder"))
        if v["rain"] >= 0.5 and not wet:
            sym = "lightrainshowers_day" if v["rain"] < 5 else "rainshowers_day"
        elif v["rain"] < 0.5 and wet:
            sym = "partlycloudy_day"
        out_days.append({
            "date": d.isoformat(),
            "hi": round(max(v["temps"])),
            "lo": round(min(v["temps"])),
            "rain_mm": round(v["rain"], 1),
            "symbol": sym,
        })
    return current, out_days


def main(prev_path, out_path):
    try:
        prev = json.load(open(prev_path))
    except Exception:
        prev = {}
    now = datetime.now(timezone.utc)
    state = prev.get("state", {})

    # About once an hour, at a drifting minute: skip if the last try was recent.
    last_try = state.get("last_try")
    gap = MIN_GAP + timedelta(minutes=random.randint(0, 10))
    if last_try and now - parse_time(last_try) < gap:
        print("Weather checked recently; nothing to do.")
        return

    places_prev = {p["id"]: p for p in prev.get("places", [])}
    fetched_meta = state.get("places", {})
    places_out = []
    changed = False
    for place in PLACES:
        meta = fetched_meta.get(place["id"], {})
        old = places_prev.get(place["id"])
        expires = meta.get("expires")
        if old and expires and now < parse_time(expires):
            places_out.append(old)
            continue
        status, data, headers = fetch(place, meta.get("last_modified") if old else None)
        if status == 200 and data:
            current, days = summarise(data, now)
            places_out.append({k: place[k] for k in ("id", "name", "note")} | {"now": current, "days": days})
            meta = {
                "last_modified": headers.get("Last-Modified"),
                "expires": None,
            }
            if headers.get("Expires"):
                try:
                    meta["expires"] = parsedate_to_datetime(headers["Expires"]).astimezone(timezone.utc).isoformat()
                except Exception:
                    pass
            changed = True
        else:
            if status == 304 and headers is not None and headers.get("Expires"):
                try:
                    meta = dict(meta, expires=parsedate_to_datetime(headers["Expires"]).astimezone(timezone.utc).isoformat())
                except Exception:
                    pass
            if status not in (304,):
                print("MET Norway returned %s for %s; keeping the last forecast." % (status, place["id"]))
            if old:
                places_out.append(old)
        fetched_meta[place["id"]] = meta

    out = {
        "updated": now.isoformat(timespec="seconds") if changed else prev.get("updated"),
        "source": "MET Norway",
        "credit": "Weather data: MET Norway (CC BY 4.0)",
        "places": places_out,
        "state": {"last_try": now.isoformat(timespec="seconds"), "places": fetched_meta},
    }
    json.dump(out, open(out_path, "w"), indent=1)
    print("Weather updated." if changed else "Weather unchanged.")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
