"""One-off check: what does CricketData's live list say about West Indies matches?"""
import json, os, urllib.parse, urllib.request
key = os.environ["CRICKETDATA_API_KEY"].strip()
def get(ep, **p):
    p["apikey"] = key
    url = f"https://api.cricapi.com/v1/{ep}?" + urllib.parse.urlencode(p)
    with urllib.request.urlopen(url, timeout=20) as r:
        return json.load(r)
cur = get("currentMatches", offset=0)
print("status", cur.get("status"), "info", {k: v for k, v in (cur.get("info") or {}).items() if k != "apikey"})
for m in cur.get("data") or []:
    if "West Indies" in (m.get("name") or "") or "Pakistan W" in (m.get("name") or ""):
        print(json.dumps({k: m.get(k) for k in ("id", "name", "status", "matchStarted", "matchEnded", "dateTimeGMT", "score")}))
prev = json.load(open("prev.json"))
mid = prev["matches"][0]["id"]
mi = get("match_info", id=mid)
d = mi.get("data") or {}
print("match_info", mid, json.dumps({k: d.get(k) for k in ("name", "status", "matchStarted", "matchEnded", "score")}))
