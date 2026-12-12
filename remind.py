"""Discord reminder: tags everyone the tracker shows as "Didn't post" today.

Uses the same rules as the "Posted today?" table on index.html:
  - people + handles come from the SMP Google Sheet
  - posting days come from data.js (updated hourly)
  - a person "didn't post" if no platform shows a post today and at least one
    platform could be checked

Discord user IDs come from a DISCORD column in the SMP sheet.
Env vars:
  DISCORD_WEBHOOK  webhook URL (GitHub secret)
  DRY_RUN=1        print the message instead of sending it
  SHEET_FILE       read the sheet from a local CSV instead (for testing)
"""
import csv, io, json, os, re, sys, urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

SHEET_CSV = ("https://docs.google.com/spreadsheets/d/"
             "1ZbFSFi7BgEX57UyRQGs683OmTdAyy8zFkplp_2gntoA/gviz/tq?tqx=out:csv&gid=0")
PLATS = ["tiktok", "instagram", "youtube"]
BOARD_URL = "https://dainiellewoops.github.io/tracker/#leaderboard"
HERE = os.path.dirname(os.path.abspath(__file__))


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "tracker-reminder"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8")


def load_data():
    s = open(os.path.join(HERE, "data.js"), encoding="utf-8").read()
    return json.loads(s[s.index("{"): s.rindex("}") + 1])


def manila_day():
    # Runs up to 3 AM still count as the previous day (GitHub schedules can run late).
    now = datetime.now(timezone.utc) + timedelta(hours=8) - timedelta(hours=3)
    return now.strftime("%Y-%m-%d")


def to_handle(v, plat):
    v = str(v or "").strip()
    if not v:
        return None
    if re.match(r"^https?://", v, re.I):
        p = [x for x in urlparse(v).path.split("/") if x]
        if not p:
            return None
        if plat == "youtube" and p[0] in ("channel", "c", "user") and len(p) > 1:
            return {"handle": p[1]}
        return {"handle": re.sub(r"^@", "", p[0])}
    v = re.sub(r"^@", "", v)
    if re.search(r"\s", v):
        return {"note": v}
    return {"handle": v}


def col(hdr, names):
    for i, h in enumerate(hdr):
        if h in names:
            return i
    return -1


def discord_mention(v):
    v = str(v or "").strip()
    m = re.search(r"\d{15,21}", v)          # accepts 123..., <@123...>, or a profile link
    return f"<@{m.group(0)}>" if m else None


def status_for(row, cols, data, day):
    accounts, links = data.get("accounts", {}), data.get("sheetLinks", {})
    cells = []
    for plat in PLATS:
        ci = cols[plat]
        raw = row[ci] if 0 <= ci < len(row) else ""
        h = to_handle(links.get(f"{plat}:{str(raw).strip().lower()}") or raw, plat)
        if not h or "note" in h:
            cells.append("none"); continue
        a = accounts.get(f"{plat}:{h['handle'].lower()}")
        if not a:
            cells.append("unk"); continue
        if a.get("status") == "notfound":
            cells.append("broken"); continue
        days = a.get("days")
        if not isinstance(days, dict):
            cells.append("unk"); continue
        if plat == "youtube" and a.get("daysFrom") and day < a["daysFrom"]:
            cells.append("unk"); continue
        b = days.get(day)
        cells.append("yes" if b and b[1] > 0 else "no")
    if "yes" in cells:
        return "yes"
    return "no" if "no" in cells else "unk"


def build_message(rows, data, day):
    hdr = [h.strip().lower() for h in rows[0]]
    c_name = col(hdr, ["cc", "name", "creator", "person"])
    c_name = 0 if c_name < 0 else c_name
    c_disc = col(hdr, ["discord", "discord id", "discord user id"])
    cols = {"tiktok": col(hdr, ["tiktok", "tik tok", "tt"]),
            "instagram": col(hdr, ["instagram", "ig", "insta"]),
            "youtube": col(hdr, ["youtube", "yt"])}
    total, missing = 0, []
    for r in rows[1:]:
        name = (r[c_name] if c_name < len(r) else "").strip()
        if not name:
            continue
        total += 1
        if status_for(r, cols, data, day) == "no":
            tag = discord_mention(r[c_disc]) if 0 <= c_disc < len(r) else None
            missing.append((name, tag))
    missing.sort(key=lambda x: x[0].lower())
    if not missing:
        return [f"✅ Everyone on the tracker posted today ({day}). Nice work!\n🏆 Leaderboard: <{BOARD_URL}>"]
    tags = [t if t else f"**{n}**" for n, t in missing]
    head = (f"⏰ **Last call!** {len(missing)} of {total} haven't posted today ({day}, Manila time).\n"
            f"Post on TikTok, Instagram or YouTube before midnight:\n")
    # Split into messages under Discord's 2000-character limit.
    msgs, cur = [], head
    for t in tags:
        if len(cur) + len(t) + 1 > 1900:
            msgs.append(cur.rstrip()); cur = ""
        cur += t + " "
    msgs.append(cur.rstrip())
    no_id = [n for n, t in missing if not t]
    if no_id:
        msgs[-1] += f"\n-# No Discord ID in the sheet yet for: {', '.join(no_id)}"
    msgs[-1] += f"\n🏆 Check your streak: <{BOARD_URL}>"
    return msgs


def send(webhook, text):
    body = json.dumps({"content": text, "username": "GainzAlgo Update",
                       "allowed_mentions": {"parse": ["users"]}}).encode()
    req = urllib.request.Request(webhook, data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": "tracker-reminder"})
    urllib.request.urlopen(req, timeout=30).read()


def main():
    day = manila_day()
    sheet = (open(os.environ["SHEET_FILE"], encoding="utf-8").read()
             if os.environ.get("SHEET_FILE") else fetch(SHEET_CSV + "&t=1"))
    rows = [r for r in csv.reader(io.StringIO(sheet)) if any(c.strip() for c in r)]
    if len(rows) < 2:
        sys.exit("The SMP sheet came back empty.")
    msgs = build_message(rows, load_data(), day)
    dry = os.environ.get("DRY_RUN") == "1"
    webhook = os.environ.get("DISCORD_WEBHOOK", "").strip()
    if not dry and not webhook:
        sys.exit("DISCORD_WEBHOOK secret is not set.")
    for m in msgs:
        print(m, "\n---")
        if not dry:
            send(webhook, m)


if __name__ == "__main__":
    main()
