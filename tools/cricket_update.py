#!/usr/bin/env python3
"""Refreshes cricket.json for the Guyana Guide app.

Runs every 10 minutes on GitHub Actions (.github/workflows/cricket.yml).
Data comes from CricketData.org. The free plan allows 100 calls a day, so
the script spends calls only where they matter:

  * every 6 hours: look up current West Indies and Caribbean series and their
    fixtures (about 10 calls);
  * during a match: one call per live match each run;
  * otherwise: nothing, and the previous file stays as it is.

Only matches with West Indies or Guyana teams are kept.

Usage: cricket_update.py PREVIOUS_JSON OUTPUT_JSON
Writes OUTPUT_JSON only when it called the API.
Needs the CRICKETDATA_API_KEY environment variable.
"""
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

API = "https://api.cricapi.com/v1/"
DAILY_CAP = 90           # stay under the free plan's 100 calls a day
REFRESH_MINUTES = 10      # how often the workflow runs; shown in the app
FULL_EVERY = timedelta(hours=6)
SEARCHES = ["West Indies", "Caribbean Premier League", "Super50", "West Indies Championship"]
MAX_SERIES = 6
MAX_LIVE_CALLS = 4


class Budget(Exception):
    pass


class Client:
    def __init__(self, key, calls):
        self.key = key
        self.calls = calls

    def get(self, path, **params):
        if self.calls >= DAILY_CAP:
            raise Budget()
        params["apikey"] = self.key
        url = API + path + "?" + urllib.parse.urlencode(params)
        self.calls += 1
        with urllib.request.urlopen(url, timeout=20) as r:
            body = json.load(r)
        if body.get("status") != "success":
            raise RuntimeError(f"{path}: {body.get('reason') or body.get('status')}")
        return body.get("data")


def now_utc():
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(s):
    if not s:
        return None
    s = str(s).strip().replace("Z", "")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:19] if "T" in s else s[:10], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def tags_for(name):
    n = name.lower()
    tags = set()
    if "west indies" in n:
        tags.add("wi")
    if "amazon warriors" in n:
        tags.add("gaw")
    elif "harpy eagles" in n or n in ("guyana", "guyana women"):
        tags.add("harpy")
    return tags


def initials(name):
    words = [w for w in name.replace("-", " ").split() if w[:1].isalpha()]
    if len(words) == 1:
        return words[0][:3].upper()  # England -> ENG
    return "".join(w[0] for w in words[:4]).upper() or name[:3].upper()


def team_scores(m, team_names):
    """Turns CricAPI's innings list into one score per team: '245 & 130/3'."""
    by_team = {t: [] for t in team_names}
    for s in m.get("score") or []:
        inning = str(s.get("inning", "")).lower()
        best = None
        for t in team_names:
            if inning.startswith(t.lower()) and (best is None or len(t) > len(best)):
                best = t
        if best is None:
            continue
        r, w, o = s.get("r"), s.get("w"), s.get("o")
        if r is None:
            continue
        text = f"{r}" if w in (None, 10) else f"{r}/{w}"
        by_team[best].append((text, o))
    out = {}
    for t, innings in by_team.items():
        if not innings:
            out[t] = ("", "")
        elif len(innings) == 1:
            o = innings[0][1]
            out[t] = (innings[0][0], "" if o in (None, "") else f"{o}")
        else:
            out[t] = (" & ".join(i[0] for i in innings), "")
    return out


def state_for(m):
    if m.get("matchEnded"):
        return "result"
    if m.get("matchStarted"):
        return "live"
    status = str(m.get("status", "")).lower()
    if any(k in status for k in ("won by", "drawn", "match tied", "no result", "abandon")):
        return "result"
    return "upcoming"


def convert(m, series_name=""):
    """CricAPI match -> the app's match, or None if no West Indies/Guyana team plays."""
    teams = [" ".join(str(t).split()) for t in (m.get("teams") or [])][:2]
    if len(teams) < 2:
        return None
    tags = set()
    for t in teams:
        tags |= tags_for(t)
    if not tags:
        return None
    shorts = {}
    for ti in m.get("teamInfo") or []:
        if ti.get("name"):
            shorts[" ".join(str(ti["name"]).split())] = str(ti.get("shortname") or "").strip()
    scores = team_scores(m, teams)
    start = parse_time(m.get("dateTimeGMT")) or parse_time(m.get("date"))
    state = state_for(m)
    return {
        "id": str(m.get("id", "")),
        "name": str(m.get("name", "")),
        "series": series_name or str(m.get("series", "") or ""),
        "type": str(m.get("matchType", "")),
        "venue": str(m.get("venue", "")),
        "start": iso(start) if start else "",
        "state": state,
        "status": "" if state == "upcoming" else str(m.get("status", "")),
        "tags": sorted(tags),
        "teams": [
            {"name": t, "short": shorts.get(t) or initials(t), "score": scores[t][0], "overs": scores[t][1]}
            for t in teams
        ],
    }


def merge(matches, new):
    if not new or not new["id"]:
        return
    old = matches.get(new["id"])
    if old and not new["series"]:
        new["series"] = old.get("series", "")
    matches[new["id"]] = new


def full_refresh(client, matches, now):
    series = {}
    for term in SEARCHES:
        for s in client.get("series", search=term, offset=0) or []:
            start = parse_time(s.get("startDate"))
            end = parse_time(s.get("endDate")) or (start + timedelta(days=60) if start else None)
            if start and start > now + timedelta(days=60):
                continue
            if end and end < now - timedelta(days=10):
                continue
            series[str(s.get("id"))] = str(s.get("name", ""))
    for sid, name in list(series.items())[:MAX_SERIES]:
        data = client.get("series_info", id=sid) or {}
        sname = (data.get("info") or {}).get("name") or name
        for m in data.get("matchList") or []:
            merge(matches, convert(m, sname))
    for m in client.get("currentMatches", offset=0) or []:
        merge(matches, convert(m))


def live_refresh(client, matches, now):
    due = []
    for m in matches.values():
        start = parse_time(m.get("start"))
        if m["state"] == "live":
            due.append(m)
        elif m["state"] == "upcoming" and start and now - timedelta(days=1) <= start <= now + timedelta(minutes=15):
            due.append(m)
    due.sort(key=lambda m: m.get("start") or "")
    for m in due[:MAX_LIVE_CALLS]:
        data = client.get("match_info", id=m["id"])
        if data:
            merge(matches, convert(data, m.get("series", "")))


def prune(matches, now):
    keep = []
    for m in matches.values():
        start = parse_time(m.get("start"))
        if m["state"] == "result" and start and start < now - timedelta(days=21):
            continue
        if m["state"] == "upcoming" and start and start > now + timedelta(days=60):
            continue
        keep.append(m)
    results = sorted([m for m in keep if m["state"] == "result"], key=lambda m: m["start"], reverse=True)[:15]
    upcoming = sorted([m for m in keep if m["state"] == "upcoming"], key=lambda m: m["start"] or "9")[:20]
    live = [m for m in keep if m["state"] == "live"]
    return live + upcoming + results


def main():
    prev_path, out_path = sys.argv[1], sys.argv[2]
    key = os.environ.get("CRICKETDATA_API_KEY", "").strip()
    if not key:
        print("No CRICKETDATA_API_KEY secret yet: nothing to do.")
        return
    try:
        with open(prev_path) as f:
            prev = json.load(f)
    except (OSError, ValueError):
        prev = {}
    now = now_utc()
    meta = prev.get("meta") or {}
    today = now.strftime("%Y-%m-%d")
    calls = meta.get("calls", 0) if meta.get("day") == today else 0
    client = Client(key, calls)
    matches = {m["id"]: m for m in prev.get("matches") or [] if m.get("id")}
    last_full = parse_time(meta.get("lastFull"))

    ok = False
    try:
        if last_full is None or now - last_full >= FULL_EVERY or not matches:
            last_full = now  # set first, so API trouble doesn't make it retry every run
            full_refresh(client, matches, now)
        else:
            live_refresh(client, matches, now)
        ok = True
    except Budget:
        print(f"Daily limit of {DAILY_CAP} calls reached; keeping what we have.")
    except Exception as e:  # network or API trouble: keep what we already have
        print(f"Cricket update failed: {e}")

    if client.calls == calls:
        print(f"No update needed ({calls} calls used today).")
        return

    out = {
        "v": 1,
        # "updated" only moves when the scores really were refreshed
        "updated": iso(now) if ok else prev.get("updated", iso(now)),
        "refreshMinutes": REFRESH_MINUTES,
        "source": "CricketData.org",
        "matches": prune(matches, now),
        "meta": {"day": today, "calls": client.calls, "lastFull": iso(last_full) if last_full else ""},
    }
    with open(out_path, "w") as f:
        json.dump(out, f, indent=1)
    print(f"Wrote {len(out['matches'])} matches ({client.calls} calls used today).")


if __name__ == "__main__":
    main()
