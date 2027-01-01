#!/usr/bin/env python3
"""Tag WHOOP tennis sessions as singles, doubles or lesson from Google Calendar events.

  autotag.py --calendar events.json [more.json ...] [--audit] [--rows rows.json]

Reads data.json, tags.json, goals.json and auto-tags.json from the repository
root. Each calendar file is a Google Calendar event list ({"events": [...]}).
Writes auto-tags.json, which the sync workflow applies to sessions that have no
tag yet. --decisions takes what was pressed on the dashboard ({id: "singles" |
"doubles" | "lesson" | "skip"}) and puts it in tags.json and skipped.json. This repository is public, so auto-tags.json holds only session ids and
the tag or skip, never anything from the calendar. --rows writes the private dashboard
file, which does include event titles, so keep that file out of the repository.
A tag set by hand always wins.
"""
import argparse, json, re
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
ET = ZoneInfo("America/New_York")
MIN_OVERLAP = timedelta(minutes=10)

IGNORE = re.compile(r"^tonal|activities reservation|birthday|discussion|court report|book .*court|golf|celebration|massage|dinner|\bstay\b", re.I)
LESSON = re.compile(r"\blesson\b", re.I)
SINGLES = re.compile(r"\bsingles\b|serve practice|ball machine|pongbot|tennis plan", re.I)
DOUBLES = re.compile(r"\bdubs\b|\bdoubles\b|robin|clinic|circuit|live ball|live tennis|pb cup|\bmatch\b|social|tennis events?", re.I)
PARTNERS = re.compile(r"\btennis\s+(?:w/?|with)\s+(.+)", re.I)


def classify(title):
    """'singles', 'doubles', 'lesson' or None when the title says nothing about tennis format."""
    t = (title or "").strip()
    if not t or IGNORE.search(t):
        return None
    if LESSON.search(t):
        return "lesson"
    if SINGLES.search(t):
        return "singles"
    if DOUBLES.search(t):
        return "doubles"
    m = PARTNERS.search(t)
    if m:
        who = m.group(1)
        return "doubles" if re.search(r",|&|\band\b|\bguys\b|\bcrew\b", who, re.I) else "singles"
    return "singles" if re.search(r"tennis\b.*\w+/\w+", t, re.I) else None


def load_events(paths):
    out = {}
    for p in paths:
        for e in json.loads(Path(p).read_text()).get("events", []):
            start, end = e.get("start", {}).get("dateTime"), e.get("end", {}).get("dateTime")
            me = next((a for a in e.get("attendees", []) if a.get("self")), {})
            kind = classify(e.get("summary"))
            if e.get("status") == "cancelled" or me.get("responseStatus") == "declined" or not (start and end and kind):
                continue
            s, f = datetime.fromisoformat(start), datetime.fromisoformat(end)
            out[(s, f, kind)] = {"start": s, "end": f, "kind": kind, "title": e["summary"].strip()}
    return sorted(out.values(), key=lambda e: e["start"])


def times(s):
    if not s.get("start"):
        return None
    a = datetime.fromisoformat(s["start"].replace("Z", "+00:00"))
    return a, a + timedelta(minutes=s.get("duration") or 0)


def day_of(s):
    t = times(s)
    return t[0].astimezone(ET).date().isoformat() if t else s["date"]


def match(s, events):
    """The event a session belongs to, or None. Without a start time, only a day whose events all agree."""
    t = times(s)
    if t:
        best = max(events, key=lambda e: min(t[1], e["end"]) - max(t[0], e["start"]), default=None)
        return best if best and min(t[1], best["end"]) - max(t[0], best["start"]) >= MIN_OVERLAP else None
    same = [e for e in events if e["start"].astimezone(ET).date().isoformat() == s["date"]]
    if len({e["kind"] for e in same}) != 1:
        return None
    mins = s.get("duration") or 0
    return min(same, key=lambda e: abs((e["end"] - e["start"]).total_seconds() / 60 - mins))


def read(name, default):
    p = ROOT / name
    return json.loads(p.read_text()) if p.exists() else default


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--calendar", nargs="+", required=True)
    ap.add_argument("--audit", action="store_true", help="list hand tags that disagree with the calendar")
    ap.add_argument("--decisions", help="tags and skips pressed on the dashboard")
    ap.add_argument("--rows", help="write the dashboard rows here")
    a = ap.parse_args()
    events = load_events(a.calendar)
    sessions, tags, auto = read("data.json", {})["sessions"], read("tags.json", {}), read("auto-tags.json", {})
    skipped = set(read("skipped.json", []))
    current = {s["id"]: s.get("type") for s in sessions}
    for sid, d in (json.loads(Path(a.decisions).read_text()) if a.decisions else {}).items():
        if sid not in current or d not in ("singles", "doubles", "lesson", "skip"):
            continue
        skipped.add(sid) if d == "skip" else skipped.discard(sid)
        if current[sid] != d:
            tags[sid] = d
    # The sync stores a start time for every session WHOOP still has. One without it was deleted in WHOOP.
    timed = any(s.get("start") for s in sessions)
    sessions = [s for s in sessions if s.get("start") or s.get("source") != "whoop-api" or not timed]
    goals = read("goals.json", {"hard_from": 11, "stages": []})
    today = datetime.now(ET).date().isoformat()
    goal = next((g for g in goals["stages"] if g["by"] >= today), goals["stages"][-1] if goals["stages"] else {})
    new, left, rows = 0, [], []
    for s in sessions:
        e, sid = match(s, events), s["id"]
        # Without a start time, a day with two separate events can't say which one this was, so leave the name out.
        sure = e and (times(s) or all(x["start"] < e["end"] and e["start"] < x["end"] for x in events if x["start"].astimezone(ET).date() == e["start"].astimezone(ET).date()))
        manual = tags.get(sid) or (s.get("type") if s.get("tagSource") != "calendar" else None)
        if not manual and sid not in auto and e:
            auto[sid] = e["kind"]
            new += 1
        kind = "skip" if sid in skipped else manual or auto.get(sid) or s.get("type")
        if not kind:
            left.append(s)
        if a.audit and manual and manual != "skip" and e and e["kind"] != manual:
            print("CHECK", day_of(s), s["strain"], f'{s.get("duration")}m', "tagged", manual, "| calendar:", e["title"][:70])
        rows.append({"id": sid, "date": day_of(s), "strain": s["strain"], "minutes": s.get("duration"), "recovery": s.get("recovery"),
                     "avg_hr": s.get("avgHr"), "max_hr": s.get("maxHr"), "pct_recorded": None if s.get("pctRecorded") is None else round(s["pctRecorded"] * 100),
                     "type": kind or "", "tagged_by": "you" if manual else "calendar" if kind else "",
                     "event": e["title"][:60] if sure and (not kind or e["kind"] == kind) else "",
                     "goal_by": goal.get("by"), "goal_all": goal.get("all"), "goal_singles": goal.get("singles"), "goal_doubles": goal.get("doubles"),
                     "hard_from": goals["hard_from"], "hard_per_week": goal.get("hard_per_week")})
    (ROOT / "auto-tags.json").write_text(json.dumps(dict(sorted(auto.items())), indent=1) + "\n")
    (ROOT / "skipped.json").write_text(json.dumps(sorted(skipped), indent=1) + "\n")
    if a.decisions:
        (ROOT / "tags.json").write_text(json.dumps(tags, separators=(",", ":")))
    print(f"{len(sessions)} sessions, {new} newly tagged from the calendar, {len(left)} still untagged")
    for s in left:
        print("UNTAGGED", day_of(s), s["strain"], f'{s.get("duration")}m', s["id"])
    if a.rows:
        rows.sort(key=lambda r: r["date"])
        Path(a.rows).write_text(json.dumps({"rows": rows}, separators=(",", ":")))


if __name__ == "__main__":
    main()
