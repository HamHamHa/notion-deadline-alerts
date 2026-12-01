#!/usr/bin/env python3
"""
Notion deadline alerts.

Reads the "Weekly To-Do" Notion database (one page per day: Monday ... Friday,
and "Weekends" with "Saturday" / "Sunday" sections). Any UNCHECKED to-do whose
text contains a time like "[9:00 PM]" triggers
push notifications at each alert point (default 2 h and 1 h before),
plus a daily summary at 6 PM. Each alert is sent only once per item.

Environment variables (set as GitHub Actions secrets):
  NOTION_TOKEN        Notion connection API token
  NOTION_DATABASE_ID  ID of the "Weekly To-Do" database
Notifications go to every service whose secrets are set (set at least one):
  BARK_KEY                              Bark app key(s), comma-separated (iPhone, Mac)
  PUSHOVER_USER + PUSHOVER_TOKEN        Pushover app
  TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID Telegram bot
  DISCORD_WEBHOOK_URL                   Discord channel webhook
  NTFY_TOPIC                            ntfy topic
Optional:
  ALERT_MINUTES       alert points before a deadline, in minutes (default "120,60")
  DAILY_TIME          daily summary of today's unchecked deadlines (default "18:00")
  QUIET_HOURS         no notifications in this window (default "00:00-06:00");
                      set to "" to turn off. Alerts that fall inside it are skipped;
                      the next run after it ends sends the most urgent one instead.
  TIMEZONE            default America/Chicago
  TEST_MODE           "true" -> always send a test notification
"""

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

NOTION_VERSION = "2022-06-28"
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")
TIME_RE = re.compile(r"\[\s*(\d{1,2}):(\d{2})\s*([AaPp][Mm])\s*\]")
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


# ---------------------------------------------------------------- Notion API
def notion(method, path, body=None):
    token = os.environ["NOTION_TOKEN"]
    req = urllib.request.Request(
        "https://api.notion.com/v1" + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {token}",
            "Notion-Version": NOTION_VERSION,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        sys.exit(f"Notion API error {e.code} on {path}: {e.read().decode()[:300]}")


def day_pages(database_id):
    """Return {"Monday": page_id, ..., "Weekends": page_id}."""
    pages, cursor = {}, None
    while True:
        body = {"page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        res = notion("POST", f"/databases/{database_id}/query", body)
        for p in res["results"]:
            for prop in p["properties"].values():
                if prop["type"] == "title":
                    name = "".join(t["plain_text"] for t in prop["title"]).strip()
                    pages[name] = p["id"]
        if not res.get("has_more"):
            return pages
        cursor = res["next_cursor"]


def children(block_id):
    out, cursor = [], None
    while True:
        q = f"?page_size=100" + (f"&start_cursor={cursor}" if cursor else "")
        res = notion("GET", f"/blocks/{block_id}/children{q}")
        out += res["results"]
        if not res.get("has_more"):
            return out
        cursor = res["next_cursor"]


def plain(block):
    data = block.get(block["type"], {})
    return "".join(t.get("plain_text", "") for t in data.get("rich_text", [])).strip()


# ------------------------------------------------------------ to-do parsing
def collect_todos(blocks, get_children, section=None, parent=None, parent_checked=False):
    """Yield (section, display_name, time_tuple_or_None, checked) for every to-do.

    `section` tracks "Saturday"/"Sunday" headers on the Weekends page.
    Sub-items are named "<parent>: <item>" and count as checked if the parent is.
    """
    out = []
    for b in blocks:
        text = plain(b)
        if b["type"] != "to_do":
            # A plain line that is just "Saturday"/"Sunday" starts a section.
            if text in ("Saturday", "Sunday"):
                section = text
            continue
        checked = b["to_do"].get("checked", False) or parent_checked
        m = TIME_RE.search(text)
        t = None
        if m:
            h, mi, ap = int(m.group(1)), int(m.group(2)), m.group(3).upper()
            h = h % 12 + (12 if ap == "PM" else 0)
            t = (h, mi)
        name = TIME_RE.sub("", text).strip(" -—:")
        if parent:
            name = f"{parent}: {name}"
        out.append((section, name, t, checked))
        if b.get("has_children"):
            out += collect_todos(get_children(b["id"]), get_children, section,
                                 parent=TIME_RE.sub("", text).strip(" -—:") if not parent else parent,
                                 parent_checked=checked)
    return out


def due_items(pages, now, lead, get_children):
    """Unchecked timed items due in (now, now+lead]."""
    found = []
    # Today, plus tomorrow for items just after midnight.
    for offset in (0, 1):
        day = (now + timedelta(days=offset)).date()
        wd = WEEKDAYS[day.weekday()]
        page_name, section = (wd, None) if wd not in ("Saturday", "Sunday") else ("Weekends", wd)
        page_id = pages.get(page_name)
        if not page_id:
            continue
        for sec, name, t, checked in collect_todos(get_children(page_id), get_children):
            if checked or t is None:
                continue
            if section and sec != section:
                continue
            due = datetime(day.year, day.month, day.day, t[0], t[1], tzinfo=now.tzinfo)
            if now < due <= now + lead:
                found.append((due, name, page_name))
    return sorted(found)


# --------------------------------------------------------------- state/ntfy
def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"sent": {}}


def save_state(state, now):
    cutoff = (now - timedelta(days=3)).isoformat()
    state["sent"] = {k: v for k, v in state["sent"].items() if v >= cutoff}
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=1, sort_keys=True)


def key(due, name, page, tag=""):
    # Hashed so the (public) repo never contains assignment names.
    return hashlib.sha256(f"{tag}|{due.isoformat()}|{page}|{name}".encode()).hexdigest()[:16]


def _post(url, data, headers=None):
    req = urllib.request.Request(url, method="POST", data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=30) as r:
        r.read()


def push(title, message, tags="alarm_clock", priority="high"):
    """Send to every notification service that has its secrets set."""
    emoji = {"alarm_clock": "⏰", "clipboard": "📋", "white_check_mark": "✅"}.get(tags, "")
    full_title = f"{emoji} {title}".strip()
    sent_any, errors = False, []
    env = os.environ.get

    def attempt(name, fn):
        nonlocal sent_any
        try:
            fn()
            sent_any = True
        except Exception as e:  # keep going so one broken service doesn't block others
            errors.append(f"{name}: {e}")

    if env("BARK_KEY"):
        # Bark: free, direct Apple push. BARK_KEY = one or more device keys (or full
        # https://api.day.app/<key> URLs), separated by commas, e.g. "iPhoneKey,MacKey".
        for i, k in enumerate(x.strip().rstrip("/") for x in env("BARK_KEY").split(",") if x.strip()):
            url = k if k.startswith("http") else f"https://api.day.app/{k}"
            attempt(f"Bark #{i + 1}", lambda url=url: _post(url, urllib.parse.urlencode({
                "title": full_title,
                "body": message,
                "group": "Deadlines",
                # time-sensitive alerts break through Focus; the daily summary stays normal
                "level": "timeSensitive" if priority == "high" else "active",
                "url": env("TAP_URL", "https://www.notion.so/7bf663714dd4832d9b1c019a6d1f0a93"),
            }).encode(), {"Content-Type": "application/x-www-form-urlencoded"}))

    if env("PUSHOVER_USER") and env("PUSHOVER_TOKEN"):
        attempt("Pushover", lambda: _post(
            "https://api.pushover.net/1/messages.json",
            urllib.parse.urlencode({
                "token": env("PUSHOVER_TOKEN"), "user": env("PUSHOVER_USER"),
                "title": full_title, "message": message,
                "priority": "1" if priority == "high" else "0",
            }).encode()))

    if env("TELEGRAM_BOT_TOKEN") and env("TELEGRAM_CHAT_ID"):
        esc = lambda t: t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        attempt("Telegram", lambda: _post(
            f"https://api.telegram.org/bot{env('TELEGRAM_BOT_TOKEN')}/sendMessage",
            json.dumps({"chat_id": env("TELEGRAM_CHAT_ID"), "parse_mode": "HTML",
                        "text": f"<b>{esc(full_title)}</b>\n{esc(message)}"}).encode(),
            {"Content-Type": "application/json"}))

    if env("DISCORD_WEBHOOK_URL"):
        attempt("Discord", lambda: _post(
            env("DISCORD_WEBHOOK_URL"),
            json.dumps({"content": f"**{full_title}**\n{message}"}).encode(),
            {"Content-Type": "application/json", "User-Agent": "notion-deadline-alerts"}))

    if env("NTFY_TOPIC"):
        attempt("ntfy", lambda: _post(
            f"https://ntfy.sh/{env('NTFY_TOPIC')}", message.encode("utf-8"),
            {"Title": title, "Tags": tags, "Priority": priority}))

    for e in errors:
        print("Notification error ->", e)
    if not sent_any:
        sys.exit("No notification was delivered (check your notification secrets).")


def fmt(due):
    return due.strftime("%I:%M %p").lstrip("0")


# --------------------------------------------------------------------- main
def in_quiet_hours(now):
    spec = os.environ.get("QUIET_HOURS", "00:00-06:00").strip()
    if not spec:
        return False
    start, end = ((int(h), int(m)) for h, m in (x.split(":") for x in spec.split("-")))
    t = (now.hour, now.minute)
    return start <= t < end if start <= end else (t >= start or t < end)


def left_label(mins):
    if mins % 60 == 0:
        h = mins // 60
        return f"{h} hour{'s' if h != 1 else ''}"
    return f"{mins} min"


def lines(items):
    return "\n".join(f"• {fmt(d)} — {n}" for d, n, _ in items)


def main():
    tz = ZoneInfo(os.environ.get("TIMEZONE", "America/Chicago"))
    now = datetime.now(tz)
    # Alert points before each deadline, largest first (minutes).
    alerts = sorted({int(x) for x in os.environ.get("ALERT_MINUTES", "120,60").split(",")}, reverse=True)
    daily_h, daily_m = (int(x) for x in os.environ.get("DAILY_TIME", "18:00").split(":"))
    test = os.environ.get("TEST_MODE", "").lower() == "true"

    pages = day_pages(os.environ["NOTION_DATABASE_ID"])

    if test:
        upcoming = due_items(pages, now, timedelta(hours=24), children)
        body = lines(upcoming[:8]) or "(none in the next 24h)"
        push("Test: Notion deadline alerts work",
             f"Found {len(pages)} day pages. Unchecked deadlines in the next 24h:\n" + body,
             tags="white_check_mark", priority="default")
        print(f"Test notification sent ({len(upcoming)} upcoming items).")
        return

    if in_quiet_hours(now):
        print(f"{now:%Y-%m-%d %H:%M} quiet hours; nothing sent.")
        return

    state = load_state()
    items = due_items(pages, now, timedelta(minutes=alerts[0]), children)

    # 1) Before-deadline alerts (e.g. 2 hours and 1 hour). Each fires once per item.
    #    If an item is already inside a smaller window, only the smallest one is sent.
    groups = {}
    for d, n, p in items:
        mins_left = (d - now).total_seconds() / 60
        due_points = [a for a in alerts if mins_left <= a]          # windows we're inside
        pending = [a for a in due_points if key(d, n, p, f"a{a}") not in state["sent"]]
        if not pending:
            continue
        smallest = min(due_points)
        if smallest in pending:
            groups.setdefault(smallest, []).append((d, n, p))
        for a in due_points:                                         # don't send larger ones late
            state["sent"][key(d, n, p, f"a{a}")] = now.isoformat()
    for a in sorted(groups, reverse=True):
        g = groups[a]
        push(f"{left_label(a)} left: {len(g)} unchecked", lines(g))

    # 2) Daily summary at DAILY_TIME: today's remaining unchecked deadlines.
    daily_at = now.replace(hour=daily_h, minute=daily_m, second=0, microsecond=0)
    daily_key = f"daily-{now.date().isoformat()}"
    daily_sent = 0
    if daily_at <= now < daily_at + timedelta(hours=3) and daily_key not in state["sent"]:
        midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        today = due_items(pages, now, midnight - now, children)
        if today:
            push(f"Today's unchecked deadlines ({len(today)})", lines(today),
                 tags="clipboard", priority="default")
            daily_sent = len(today)
        state["sent"][daily_key] = now.isoformat()

    save_state(state, now)
    print(f"{now:%Y-%m-%d %H:%M} checked; {sum(len(g) for g in groups.values())} alerted, "
          f"daily summary items: {daily_sent}.")


if __name__ == "__main__":
    main()
