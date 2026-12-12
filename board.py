"""Live Discord leaderboard: one webhook message that is edited after every tracker update.

Same rules as the website: a day counts if the person posted on TikTok, Instagram or
YouTube (Manila time). Ranked by current streak, then days posted this month.

Env vars:
  DISCORD_BOARD_WEBHOOK  webhook for the leaderboard channel (falls back to DISCORD_WEBHOOK)
  DRY_RUN=1              print instead of sending
  SHEET_FILE             local CSV instead of the Google Sheet (testing)
The message id is kept in .board_message_id so the same message is edited each time.
"""
import csv, io, json, os, sys, urllib.error, urllib.request
from datetime import datetime, timedelta, timezone
import remind

HERE = os.path.dirname(os.path.abspath(__file__))
ID_FILE = os.path.join(HERE, ".board_message_id")
BOARD_URL = remind.BOARD_URL


def manila_today():
    return datetime.now(timezone.utc) + timedelta(hours=8)


def day_key(today, off):
    return (today - timedelta(days=off)).strftime("%Y-%m-%d")


def accounts_for(row, cols, data):
    accs, links = data.get("accounts", {}), data.get("sheetLinks", {})
    out = []
    for plat in remind.PLATS:
        ci = cols[plat]
        raw = row[ci] if 0 <= ci < len(row) else ""
        h = remind.to_handle(links.get(f"{plat}:{str(raw).strip().lower()}") or raw, plat)
        if not h or "note" in h:
            continue
        a = accs.get(f"{plat}:{h['handle'].lower()}")
        if a and a.get("status") != "notfound" and isinstance(a.get("days"), dict):
            out.append((plat, a))
    return out


def platform_today(row, cols, data, day):
    """Per-platform status for today: y posted, n not yet, - no account, ! link broken, ? unknown."""
    accs, links = data.get("accounts", {}), data.get("sheetLinks", {})
    out = {}
    for plat in remind.PLATS:
        ci = cols[plat]
        raw = row[ci] if 0 <= ci < len(row) else ""
        h = remind.to_handle(links.get(f"{plat}:{str(raw).strip().lower()}") or raw, plat)
        if not h or "note" in h:
            out[plat] = "-"; continue
        a = accs.get(f"{plat}:{h['handle'].lower()}")
        if not a or not isinstance(a.get("days"), dict) and a.get("status") != "notfound":
            out[plat] = "?"; continue
        if a.get("status") == "notfound":
            out[plat] = "!"; continue
        if plat == "youtube" and a.get("daysFrom") and day < a["daysFrom"]:
            out[plat] = "?"; continue
        b = a["days"].get(day)
        out[plat] = "y" if b and b[1] > 0 else "n"
    return out


def person_day(accs, day):
    known = False
    for plat, a in accs:
        if plat == "youtube" and a.get("daysFrom") and day < a["daysFrom"]:
            continue
        known = True
        b = a["days"].get(day)
        if b and b[1] > 0:
            return "y"
    return "n" if known else "u"


def build(rows, data):
    now = manila_today()
    today = day_key(now, 0)
    dom = now.day
    hdr = [h.strip().lower() for h in rows[0]]
    c_name = remind.col(hdr, ["cc", "name", "creator", "person"])
    c_name = 0 if c_name < 0 else c_name
    c_disc = remind.col(hdr, ["discord", "discord id", "discord user id"])
    cols = {"tiktok": remind.col(hdr, ["tiktok", "tik tok", "tt"]),
            "instagram": remind.col(hdr, ["instagram", "ig", "insta"]),
            "youtube": remind.col(hdr, ["youtube", "yt"])}
    people = []
    for r in rows[1:]:
        name = (r[c_name] if c_name < len(r) else "").strip()
        if not name:
            continue
        accs = accounts_for(r, cols, data)
        t = person_day(accs, today)
        streak = 0
        for o in range(0 if t == "y" else 1, 120):
            if person_day(accs, day_key(now, o)) == "y":
                streak += 1
            else:
                break
        week = [person_day(accs, day_key(now, o)) for o in range(6, -1, -1)]
        month = sum(person_day(accs, day_key(now, o)) == "y" for o in range(dom))
        plats = platform_today(r, cols, data, today)
        tag = remind.discord_mention(r[c_disc]) if 0 <= c_disc < len(r) else None
        people.append({"name": name, "tag": tag, "today": t, "plats": plats, "streak": streak,
                       "week": week, "month": month})
    people.sort(key=lambda p: (-p["streak"], -p["month"], p["today"] != "y", p["name"].lower()))

    # Monospace table (code block) so the columns line up in Discord.
    mark = {"y": "✓", "n": "✗", "-": "-", "!": "!", "?": "?"}
    W = 14
    head = f"{'#':<3} {'NAME':<{W}} {'TT':<3} {'IG':<3} {'YT':<3} STREAK"
    lines, rank, prev = [head, "-" * len(head)], 0, None
    for i, p in enumerate(people):
        key = (p["streak"], p["month"])
        if key != prev:
            rank, prev = i + 1, key
        name = p["name"] if len(p["name"]) <= W else p["name"][:W - 1] + "…"
        pl = [mark[p["plats"][x]] for x in remind.PLATS]
        streak = f"{p['streak']}" if p["streak"] else ""
        lines.append(f"{rank:<3} {name:<{W}} {pl[0]:<3} {pl[1]:<3} {pl[2]:<3} {streak}".rstrip())

    posted = sum(p["today"] == "y" for p in people)
    best = people[0] if people and people[0]["streak"] else None
    # Embed description limit is 4096; split into extra embeds if needed.
    chunks, cur = [], ""
    for ln in lines:
        if len(cur) + len(ln) + 1 > 3700:
            chunks.append(cur); cur = ""
        cur += ln + "\n"
    chunks.append(cur)
    chunks = ["```\n" + c + "```" for c in chunks]
    upd = data.get("updatedAt", "")
    try:
        upd_txt = (datetime.fromisoformat(upd.replace("Z", "+00:00")) + timedelta(hours=8)).strftime("%b %d, %I:%M %p").replace(" 0", " ")
    except ValueError:
        upd_txt = "?"
    embeds = []
    for i, c in enumerate(chunks):
        e = {"description": c, "color": 0x1FE08A}
        if i == 0:
            e["title"] = f"🏆 Posting Leaderboard — {now.strftime('%b %d')}"
            e["url"] = BOARD_URL
            e["description"] = (f"**{posted} / {len(people)}** posted today"
                                + (f" · longest streak: **{best['name']}** 🔥 {best['streak']}" if best else "")
                                + "\n"
                                + c)
        if i == len(chunks) - 1:
            e["description"] += "\n-# ✓ posted today · ✗ not yet · - no account · ! link not working · STREAK = days in a row"
            e["footer"] = {"text": f"Updates every hour · last checked {upd_txt} (Manila)"}
        embeds.append(e)
    return {"username": "Posted Today?", "embeds": embeds, "allowed_mentions": {"parse": []}}


def call(url, method, payload=None):
    body = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=body, method=method,
                                 headers={"Content-Type": "application/json", "User-Agent": "tracker-board"})
    with urllib.request.urlopen(req, timeout=30) as r:
        txt = r.read().decode()
        return json.loads(txt) if txt else {}


def main():
    sheet = (open(os.environ["SHEET_FILE"], encoding="utf-8").read()
             if os.environ.get("SHEET_FILE") else remind.fetch(remind.SHEET_CSV + "&t=1"))
    rows = [r for r in csv.reader(io.StringIO(sheet)) if any(c.strip() for c in r)]
    if len(rows) < 2:
        sys.exit("The SMP sheet came back empty.")
    payload = build(rows, remind.load_data())
    if os.environ.get("DRY_RUN") == "1":
        for e in payload["embeds"]:
            print(e.get("title", ""), "\n", e["description"], "\n", e.get("footer", {}).get("text", ""))
        return
    hook = (os.environ.get("DISCORD_BOARD_WEBHOOK") or os.environ.get("DISCORD_WEBHOOK") or "").strip()
    if not hook:
        sys.exit("No webhook secret set (DISCORD_BOARD_WEBHOOK or DISCORD_WEBHOOK).")
    hook = hook.split("?")[0]
    mid = open(ID_FILE).read().strip() if os.path.exists(ID_FILE) else ""
    if mid:
        try:
            call(f"{hook}/messages/{mid}", "PATCH", payload)
            print("Edited leaderboard message", mid)
            return
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            print("Old leaderboard message is gone; posting a new one.")
    msg = call(hook + "?wait=true", "POST", payload)
    open(ID_FILE, "w").write(msg["id"] + "\n")
    print("Posted new leaderboard message", msg["id"])


if __name__ == "__main__":
    main()
