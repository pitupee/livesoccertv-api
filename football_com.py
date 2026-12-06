"""Football fixtures from the football.com public API.

Writes three feeds:
  today.json                   featured matches (unchanged format)
  date/<YYYY>/<YYYYMMDD>.json  every match of a UTC day, 30 days ahead
  football-data.json           matches starting within the next 7 days

TV channels in date/ come from ESPN's open scoreboard API, which lists
broadcasters for the United States only.
"""
import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

try:
    from curl_cffi import requests
    USE_CURL_CFFI = True
except ImportError:
    import requests
    USE_CURL_CFFI = False

API = "https://www.football.com/api/ng/factsCenter"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.football.com/",
    "Origin": "https://www.football.com",
}

PAGE_SIZE = 100
MAX_PAGES = 60
PAGE_DELAY = 1
RETRIES = 3

# date/ keeps yesterday's file and is rewritten from today to LAST_OFFSET.
FIRST_OFFSET = -1
LAST_OFFSET = 30

# football-data.json window
FUTURE_DAYS = 7
LIVE_GRACE_MINUTES = 180

ESPN_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/all/scoreboard"
# ESPN names broadcasters about two weeks ahead.
TV_DAYS = 14
TV_COUNTRY = {"country": "United States", "country_code": "US"}
# Two listings are the same match when they kick off this close together
# and the team names agree.
KICKOFF_TOLERANCE = 30 * 60


def http_json(url, params, headers=None):
    kwargs = {"params": params, "timeout": 60}
    if headers:
        kwargs["headers"] = headers
    if USE_CURL_CFFI:
        kwargs["impersonate"] = "chrome124"
    resp = requests.get(url, **kwargs)
    resp.raise_for_status()
    return resp.json()


def api_get(path, params):
    last_error = None
    for attempt in range(RETRIES):
        try:
            body = http_json(f"{API}/{path}", params, HEADERS)
            if body.get("bizCode") != 10000:
                raise RuntimeError(f"API error: {body.get('message')}")
            return body["data"]
        except Exception as e:
            last_error = e
            time.sleep(2 ** attempt)
    raise RuntimeError(f"{path} failed after {RETRIES} attempts: {last_error}")


def numeric_id(raw):
    """'sr:match:71945452' -> 71945452"""
    tail = str(raw or "").split(":")[-1]
    return int(tail) if tail.isdigit() else tail


# ---------------------------------------------------------------- today.json

def fetch_featured():
    data = api_get("event/firstSearch",
                   {"keyword": "BestOdds", "offset": 0, "pageSize": 500})
    seen = set()
    matches = []
    for m in data.get("live", []) + data.get("preMatch", []):
        match_id = str(m.get("eventId", "")).split(":")[-1]
        if match_id in seen:
            continue
        seen.add(match_id)
        ts = m.get("estimateStartTime", 0) / 1000
        matches.append({
            "matchId": match_id,
            "estimateStartTime": m.get("estimateStartTime"),
            "time": datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "homeTeamName": m.get("homeTeamName"),
            "awayTeamName": m.get("awayTeamName"),
        })
    return matches


# ------------------------------------------------------------- full schedule

def fetch_schedule():
    """All upcoming football events, paged. Returns (events, total reported)."""
    events = {}
    total = 0
    for page in range(1, MAX_PAGES + 1):
        data = api_get("pcUpcomingEvents", {
            "sportId": "sr:sport:1",
            "marketId": "1",
            "pageSize": PAGE_SIZE,
            "pageNum": page,
            "option": 1,
        })
        total = data.get("totalNum") or total
        page_events = [
            e for t in data.get("tournaments") or []
            for e in t.get("events") or []
        ]
        for e in page_events:
            if e.get("eventId") and e.get("estimateStartTime"):
                events[e["eventId"]] = e
        print(f"  page {page}: {len(page_events)} events")
        if not page_events or page * PAGE_SIZE >= total:
            break
        time.sleep(PAGE_DELAY)
    return list(events.values()), total


def league_of(e):
    cat = (e.get("sport") or {}).get("category") or {}
    tour = cat.get("tournament") or {}
    return numeric_id(tour.get("id")), cat.get("name") or "", tour.get("name") or "Football"


# --------------------------------------------------------------- TV channels

NAME_NOISE = {"fc", "cf", "afc", "sc", "ac", "cd", "ca", "fk", "sk", "if",
              "bk", "club", "de", "the", "1", "women", "w", "u19", "u21", "u23"}
NAME_ALIASES = {"man": "manchester", "utd": "united", "st": "saint",
                "ath": "athletic", "atl": "atletico", "dep": "deportivo"}
PHRASE_ALIASES = {"m gladbach": "monchengladbach",
                  "psg": "paris saint germain",
                  "internazionale": "inter"}


def norm_name(name):
    text = unicodedata.normalize("NFKD", name or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    for short, full in PHRASE_ALIASES.items():
        text = re.sub(rf"\b{short}\b", full, text)
    words = [NAME_ALIASES.get(w, w) for w in text.split()]
    kept = [w for w in words if w not in NAME_NOISE]
    return " ".join(kept or words)


def name_score(a, b):
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ta, tb = set(a.split()), set(b.split())
    if ta <= tb or tb <= ta:
        return 0.9
    return SequenceMatcher(None, a, b).ratio()


def fetch_espn_day(day):
    """Broadcast listings for one UTC day (YYYYMMDD) -> list of dicts."""
    data = http_json(ESPN_URL, {"dates": day, "limit": 1000})
    listings = []
    for e in data.get("events") or []:
        comp = (e.get("competitions") or [{}])[0]
        channels = set()
        for b in comp.get("geoBroadcasts") or []:
            name = ((b.get("media") or {}).get("shortName") or "").strip()
            if name and (b.get("region") or "us") == "us":
                channels.add(name)
        if not channels:
            continue
        teams = {c.get("homeAway"): (c.get("team") or {}).get("displayName")
                 for c in comp.get("competitors") or []}
        try:
            kickoff = int(datetime.strptime(e["date"], "%Y-%m-%dT%H:%MZ")
                          .replace(tzinfo=timezone.utc).timestamp())
        except (KeyError, ValueError):
            continue
        listings.append({
            "kickoff": kickoff,
            "home": norm_name(teams.get("home")),
            "away": norm_name(teams.get("away")),
            "channels": sorted(channels),
        })
    return listings


def fetch_tv_listings(now):
    """Returns (listings, days that could not be fetched)."""
    listings, failed_days = [], set()
    for offset in range(FIRST_OFFSET, TV_DAYS + 1):
        day = (now + timedelta(days=offset)).strftime("%Y%m%d")
        try:
            listings.extend(fetch_espn_day(day))
        except Exception as e:
            failed_days.add(day)
            print(f"::warning::ESPN TV listings failed for {day}: {e}")
        time.sleep(0.3)
    return listings, failed_days


def match_tv(events, listings):
    """event id -> channels, each ESPN listing used for at most one event."""
    candidates = []
    for e in events:
        kickoff = e["estimateStartTime"] / 1000
        home, away = norm_name(e.get("homeTeamName")), norm_name(e.get("awayTeamName"))
        for i, l in enumerate(listings):
            if abs(l["kickoff"] - kickoff) > KICKOFF_TOLERANCE:
                continue
            hs, as_ = name_score(home, l["home"]), name_score(away, l["away"])
            lo, hi = min(hs, as_), max(hs, as_)
            if lo >= 0.6 or (hi >= 0.9 and lo >= 0.4):
                candidates.append((hs + as_, e["eventId"], i))

    tv, used = {}, set()
    for _, event_id, i in sorted(candidates, reverse=True):
        if event_id in tv or i in used:
            continue
        used.add(i)
        tv[event_id] = listings[i]["channels"]
    return tv


def previous_tv(path):
    """match_id -> tv_channels from the file written by the previous run."""
    try:
        with open(path, encoding="utf-8") as f:
            return {m["match_id"]: m.get("tv_channels") or [] for m in json.load(f)}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def write_date_files(events, now, tv, tv_failed_days):
    by_day = {}
    for e in events:
        kickoff = int(e["estimateStartTime"] / 1000)
        league_id, country, league = league_of(e)
        day = datetime.fromtimestamp(kickoff, tz=timezone.utc).strftime("%Y%m%d")
        by_day.setdefault(day, []).append({
            "match_id": numeric_id(e["eventId"]),
            "kickoff": kickoff,
            "fixture": f"{e.get('homeTeamName')} vs {e.get('awayTeamName')}",
            "league_id": league_id,
            "league": league,
            "country": country,
            # football.com has no stadium data; the field stays so existing
            # readers of these files keep working.
            "venue": "TBA",
            "tv_channels": (
                [dict(TV_COUNTRY, channels=tv[e["eventId"]])]
                if e["eventId"] in tv else []
            ),
        })

    window = [(now + timedelta(days=o)).strftime("%Y%m%d")
              for o in range(FIRST_OFFSET, LAST_OFFSET + 1)]
    rewrite = set(window[-FIRST_OFFSET:])  # today onwards
    keep = set()
    written = 0

    for day in window:
        path = os.path.join("date", day[:4], day + ".json")
        if day not in rewrite:
            keep.add(path)  # yesterday: leave as the previous run wrote it
            continue
        matches = sorted(by_day.get(day, []),
                         key=lambda m: (m["kickoff"], m["match_id"]))
        if not matches:
            continue  # stale file for this day, if any, is removed below
        if day in tv_failed_days:
            # ESPN was unreachable for this day: keep what we already had
            # rather than blanking the channels.
            old = previous_tv(path)
            for m in matches:
                m["tv_channels"] = m["tv_channels"] or old.get(m["match_id"], [])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(matches, f, indent=4, ensure_ascii=False)
        keep.add(path)
        written += len(matches)

    for root, _, files in os.walk("date"):
        for name in files:
            path = os.path.join(root, name)
            if name.endswith(".json") and path not in keep:
                os.remove(path)
                print(f"  deleted {path}")

    with_tv = sum(1 for d in rewrite for m in by_day.get(d, []) if m["tv_channels"])
    return written, with_tv


def team_slug(name):
    if not name:
        return "unknown"
    return re.sub(r"[^a-z0-9]", "", name.strip().lower()) or "unknown"


def write_football_data(events, now):
    start_min = now - timedelta(minutes=LIVE_GRACE_MINUTES)
    start_max = now + timedelta(days=FUTURE_DAYS)
    matches = []
    for e in events:
        start = datetime.fromtimestamp(e["estimateStartTime"] / 1000, tz=timezone.utc)
        if start < start_min or start > start_max:
            continue
        team1 = e.get("homeTeamName") or "TBD"
        team2 = e.get("awayTeamName") or "TBD"
        slug = team_slug(team1)
        matches.append({
            "team1": team1,
            "team2": team2,
            "team1_logo": e.get("homeTeamIcon") or "",
            "team2_logo": e.get("awayTeamIcon") or "",
            "league": league_of(e)[2],
            "start": start.strftime("%Y-%m-%dT%H:%MZ"),
            "duration": 2.2,
            "details_url": f"https://home.getemoji.online/?yosintv={slug}",
            "streaming_url": f"https://cdn.singhs.com.np/{slug}.json",
            "event_id": numeric_id(e["eventId"]),
            "football_data": None,
        })
    matches.sort(key=lambda m: (m["start"], m["event_id"]))
    with open("football-data.json", "w", encoding="utf-8") as f:
        json.dump({"matches": matches}, f, ensure_ascii=False, indent=2)
    return len(matches)


def main():
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    now = datetime.now(timezone.utc)

    # Fetch everything first: a failed fetch raises here and leaves the
    # previous files untouched instead of overwriting them with thin ones.
    featured = fetch_featured()
    events, total = fetch_schedule()

    if not events:
        sys.exit("[-] football.com returned no upcoming events")
    if len(events) < total * 0.8:
        sys.exit(f"[-] got only {len(events)} of {total} events, not writing")

    with open("today.json", "w", encoding="utf-8") as f:
        json.dump(featured, f, indent=2, ensure_ascii=False)
    print(f"Saved {len(featured)} matches to today.json")

    listings, tv_failed_days = fetch_tv_listings(now)
    tv = match_tv(events, listings)
    print(f"TV: {len(listings)} ESPN listings, {len(tv)} matched to fixtures")

    written, with_tv = write_date_files(events, now, tv, tv_failed_days)
    print(f"Saved {written} matches to date/ ({with_tv} with TV channels)")
    print(f"Saved {write_football_data(events, now)} matches to football-data.json")


if __name__ == "__main__":
    main()
