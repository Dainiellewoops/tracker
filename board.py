"""Live Discord leaderboard: one webhook message that is edited after every tracker update.

Same rules as the website: a day counts if the person posted on TikTok, Instagram or
YouTube (Manila time). Ranked by current streak, then days posted this month.

Env vars:
  DISCORD_BOARD_WEBHOOK  webhook for the leaderboard channel (falls back to DISCORD_WEBHOOK)
  DRY_RUN=1              print instead of sending
  SHEET_FILE             local CSV instead of the Google Sheet (testing)
Each run deletes the previous leaderboard (id in .board_message_id) and posts a new one with @everyone.
"""
import csv, io, json, os, re, sys, urllib.error, urllib.request
from datetime import datetime, timedelta, timezone
import remind

HERE = os.path.dirname(os.path.abspath(__file__))
ID_FILE = os.path.join(HERE, ".board_message_id")
PROFILE_ID_FILE = os.path.join(HERE, ".profile_message_id")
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


CORRECT_LINK = "gainzalgo.com/gainzalgo-v2"


def norm_link(u):
    u = str(u or "").lower()
    u = re.sub(r"^https?://", "", u)
    u = re.sub(r"^www\.", "", u)
    return re.split(r"[?#]", u)[0].rstrip("/")


def profile_status(row, cols, data):
    """Bio link + pinned status per platform.
    bio: ok correct link · txt link only written in bio text · wrong other link · no no link
         - no account · ! account not found · ? not checked yet
    pin: y has pinned video · n none · - no account / not applicable · ? not checked"""
    accs, links = data.get("accounts", {}), data.get("sheetLinks", {})
    bio, pin = {}, {}
    for plat in remind.PLATS:
        ci = cols[plat]
        raw = row[ci] if 0 <= ci < len(row) else ""
        h = remind.to_handle(links.get(f"{plat}:{str(raw).strip().lower()}") or raw, plat)
        if not h or "note" in h:
            bio[plat] = pin[plat] = "-"; continue
        a = accs.get(f"{plat}:{h['handle'].lower()}")
        if not a:
            bio[plat] = pin[plat] = "?"; continue
        if a.get("status") == "notfound":
            bio[plat] = pin[plat] = "!"; continue
        if "bioLink" not in a:
            bio[plat] = "?"
        else:
            ls = a.get("bioLinks") or ([a["bioLink"]] if a.get("bioLink") else [])
            words = [w.rstrip(".,!)") for w in re.sub(r"https?://(www\.)?", "", str(a.get("bio") or "").lower()).split()]
            if any(norm_link(x) == CORRECT_LINK for x in ls):
                bio[plat] = "ok"
            elif any(norm_link(w) == CORRECT_LINK for w in words):
                bio[plat] = "txt"
            elif ls:
                bio[plat] = "wrong"
            else:
                bio[plat] = "no"
        if plat == "youtube":
            pin[plat] = "-"
        elif isinstance(a.get("pinned"), list):
            pin[plat] = "y" if a["pinned"] else "n"
        else:
            pin[plat] = "?"
    return bio, pin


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
        bio, pin = profile_status(r, cols, data)
        tag = remind.discord_mention(r[c_disc]) if 0 <= c_disc < len(r) else None
        people.append({"name": name, "tag": tag, "today": t, "plats": plats, "bio": bio, "pin": pin, "streak": streak,
                       "week": week, "month": month})
    people.sort(key=lambda p: (-p["streak"], -p["month"], p["today"] != "y", p["name"].lower()))

    # Order: most platforms posted today first, then days posted this month.
    people.sort(key=lambda p: (-sum(v == "y" for v in p["plats"].values()), -p["month"], p["name"].lower()))
    mark = {"y": "✅", "n": "❌", "-": "➖", "!": "⚠️", "?": "❔"}
    W = 14
    head = f"{'#':<3} {'NAME':<{W}} TT  IG  YT"
    lines, rank, prev = [head], 0, None
    for i, p in enumerate(people):
        key = (sum(v == "y" for v in p["plats"].values()), p["month"])
        if key != prev:
            rank, prev = i + 1, key
        name = p["name"] if len(p["name"]) <= W else p["name"][:W - 1] + "…"
        pl = [mark[p["plats"][x]] for x in remind.PLATS]
        lines.append(f"{rank:<3} {name:<{W}} {pl[0]}  {pl[1]}  {pl[2]}")

    posted = sum(p["today"] == "y" for p in people)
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
                                + "\n"
                                + c)
        if i == len(chunks) - 1:
            e["description"] += "\n-# ✅ posted today · ❌ not yet · ➖ no account · ⚠️ link not working"
            e["footer"] = {"text": f"Updates every hour · last checked {upd_txt} (Manila)"}
        embeds.append(e)
    # Second embed: bio links + pinned videos.
    bm = {"ok": "✅", "txt": "📝", "wrong": "⚠️", "no": "❌", "-": "➖", "!": "🚫", "?": "❔"}
    pm = {"y": "📌", "n": "❌", "-": "➖", "!": "🚫", "?": "❔"}
    order = sorted(people, key=lambda p: (sum(v == "ok" for v in p["bio"].values()), p["name"].lower()))
    ph = f"{'NAME':<{W}} BIO LINK    PINNED"
    ph2 = f"{'':<{W}} TT  IG  YT  TT  IG"
    pl = [ph, ph2]
    for p in order:
        name = p["name"] if len(p["name"]) <= W else p["name"][:W - 1] + "…"
        b = [bm[p["bio"][x]] for x in remind.PLATS]
        q = [pm[p["pin"][x]] for x in ("tiktok", "instagram")]
        pl.append(f"{name:<{W}} {b[0]}  {b[1]}  {b[2]}  {q[0]}  {q[1]}")
    okc = sum(1 for p in people for v in p["bio"].values() if v == "ok")
    chk = sum(1 for p in people for v in p["bio"].values() if v in ("ok", "txt", "wrong", "no"))
    pinc = sum(1 for p in people for x in ("tiktok", "instagram") if p["pin"][x] == "y")
    pchk = sum(1 for p in people for x in ("tiktok", "instagram") if p["pin"][x] in ("y", "n"))
    body = "\n".join(pl)
    if len(body) > 3700:
        body = body[:3700].rsplit("\n", 1)[0] + "\n…"
    embeds.append({
        "title": "🔗 Bio links & 📌 pinned videos",
        "_profile": True,
        "color": 0x1FE08A,
        "description": (f"**{okc} / {chk}** accounts link to `{CORRECT_LINK}` · **{pinc} / {pchk}** TikTok/IG accounts have a pinned video\n"
                        f"```\n{body}\n```"
                        "\n-# ✅ correct link · 📝 link only in bio text (not clickable) · ⚠️ wrong link · ❌ no link · 📌 has pinned video · ➖ no account · 🚫 link not working · ❔ not checked yet"),
    })
    return {"username": "GainzAlgo Update", "content": "@everyone", "embeds": embeds, "allowed_mentions": {"parse": ["everyone"]}}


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
    hook = (os.environ.get("DISCORD_BOARD_WEBHOOK") or os.environ.get("DISCORD_WEBHOOK") or "").strip().split("?")[0]
    phook = os.environ.get("DISCORD_PROFILE_WEBHOOK", "").strip().split("?")[0]
    if not hook:
        sys.exit("No webhook secret set (DISCORD_BOARD_WEBHOOK or DISCORD_WEBHOOK).")
    prof = [e for e in payload["embeds"] if e.get("_profile")]
    for e in payload["embeds"]:
        e.pop("_profile", None)
    if phook:
        # Bio/pinned table goes to #profile-updates as its own message, edited quietly each hour.
        payload["embeds"] = [e for e in payload["embeds"] if e not in prof]
        ppay = {"username": "GainzAlgo Update", "embeds": prof, "allowed_mentions": {"parse": []}}
        # File holds: message id, then the time of the last @everyone ping (unix seconds).
        saved = open(PROFILE_ID_FILE).read().split() if os.path.exists(PROFILE_ID_FILE) else []
        pmid = saved[0] if saved else ""
        last_ping = float(saved[1]) if len(saved) > 1 else 0.0
        now_ts = datetime.now(timezone.utc).timestamp()
        if now_ts - last_ping >= 5.75 * 3600:
            # Every ~6 hours: post a fresh copy with @everyone (edits never ping).
            if pmid:
                try:
                    call(f"{phook}/messages/{pmid}", "DELETE")
                except urllib.error.HTTPError as e:
                    if e.code != 404:
                        raise
            ppay["content"] = "@everyone"
            ppay["allowed_mentions"] = {"parse": ["everyone"]}
            m = call(phook + "?wait=true", "POST", ppay)
            open(PROFILE_ID_FILE, "w").write(f"{m['id']}\n{int(now_ts)}\n")
            print("Posted profile message with @everyone", m["id"])
        else:
            done = False
            if pmid:
                try:
                    call(f"{phook}/messages/{pmid}", "PATCH", ppay); done = True
                    print("Edited profile message", pmid)
                except urllib.error.HTTPError as e:
                    if e.code != 404:
                        raise
            if not done:
                m = call(phook + "?wait=true", "POST", ppay)
                open(PROFILE_ID_FILE, "w").write(f"{m['id']}\n{int(last_ping)}\n")
                print("Posted new profile message", m["id"])

    if os.environ.get("PROFILE_ONLY") == "1":
        return
    # Editing never pings, so each update deletes the old leaderboard and posts a new one with @everyone.
    mid = open(ID_FILE).read().strip() if os.path.exists(ID_FILE) else ""
    if mid:
        try:
            call(f"{hook}/messages/{mid}", "DELETE")
            print("Deleted old leaderboard message", mid)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
    msg = call(hook + "?wait=true", "POST", payload)
    open(ID_FILE, "w").write(msg["id"] + "\n")
    print("Posted new leaderboard message", msg["id"])


if __name__ == "__main__":
    main()
