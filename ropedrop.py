"""Alert on status changes in Alta's terrain areas and Snowbird access gates."""
import base64, html, json, os, re, sys, time, urllib.parse, urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

URL = "https://www.alta.com/lift-terrain-status"
TZ = ZoneInfo("America/Denver")
POLL = 120                      # seconds between checks
OPEN_FROM, OPEN_UNTIL = (7, 0), (16, 30)   # Mountain time watch window
MAX_RUN = 5.5 * 3600            # stay under GitHub's 6 hour job limit
# Optional comma-separated filter, e.g. "baldy,ballroom,supreme"
WATCH = [w.strip().lower() for w in os.getenv("WATCH", "").split(",") if w.strip()]

STATUSES = {"open": "Open", "closed": "Closed",
            "routeinprogress": "Route in Progress",
            "scheduled": "Scheduled for A.M.",
            "scheduledforam": "Scheduled for A.M."}

def fetch():
    req = urllib.request.Request(URL, headers={"User-Agent": "personal-ropedrop-alert"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")

def values_of(text, key):
    """Decode the JSON that follows every occurrence of key (any case, optional s)."""
    pattern = rf"""(?<![A-Za-z]){key}s?["']?\s*[:=]\s*(?=[\[{{])"""
    for m in re.finditer(pattern, text, re.I):
        try:
            yield json.JSONDecoder().raw_decode(text, m.end())[0]
        except ValueError:
            pass

def entries(text, key):
    """Only the array's own entries: nested lifts also have name and open fields."""
    for value in values_of(text, key):
        for d in value if isinstance(value, list) else [value]:
            if isinstance(d, dict) and d.get("name"):
                lifts = ", ".join(l["name"] for l in d.get("lifts") or [])
                yield d, d["name"] + (f" via {lifts}" if lifts else "")

def parse(text):
    areas, gates = {}, {}
    for d, label in entries(text, "terrainarea"):
        if isinstance(d.get("status"), str):
            key = re.sub(r"[^a-z]", "", d["status"].lower())
            areas[f"Terrain: {label}"] = STATUSES.get(key, d["status"])
    for d, label in entries(text, "accessgate"):
        if isinstance(d.get("open"), bool):
            gates[f"Gate: {label}"] = "Open" if d["open"] else "Closed"
    if not areas or not gates:
        raise ValueError(f"found {len(areas)} terrain areas and {len(gates)} gates")
    return {**areas, **gates}

def read_status():
    text = fetch()
    try:
        return parse(text)
    except ValueError:
        return parse(html.unescape(text))   # data may sit in an HTML attribute

def changes(old, new):
    out = []
    for k, v in new.items():
        if k in old and old[k] != v and (not WATCH or any(w in k.lower() for w in WATCH)):
            if k.startswith("Terrain: ") and old[k] == "Scheduled for A.M." and v == "Open":
                out.append(f"\U0001F6A8 ROPE DROP ALERT: {k[len('Terrain: '):]} \U0001F6A8")
            else:
                out.append(f"{k}: {old[k]} -> {v}")
    return out

def post(url, data, headers=None):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    urllib.request.urlopen(req, timeout=30).close()

def notify(msg):
    print(msg, flush=True)
    sid = os.getenv("TWILIO_SID")
    if sid:   # real SMS
        auth = base64.b64encode(f"{sid}:{os.environ['TWILIO_TOKEN']}".encode()).decode()
        body = urllib.parse.urlencode({"To": os.environ["MY_PHONE"],
                "From": os.environ["TWILIO_FROM"], "Body": msg}).encode()
        post(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
             body, {"Authorization": f"Basic {auth}"})
    elif os.getenv("TELEGRAM_TOKEN"):   # free Telegram message
        body = urllib.parse.urlencode(
            {"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": msg}).encode()
        post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}/sendMessage", body)
    else:
        raise RuntimeError("no notification service configured")

def telegram(method, **params):
    url = f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}/{method}"
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(url, data=data, timeout=40) as r:
        return json.load(r)["result"]

def status_report(statuses=None):
    lines = [f"Alta at {datetime.now(TZ):%I:%M %p}"]
    lines += [f"{k}: {v}" for k, v in (statuses or read_status()).items()]
    return "\n".join(lines)

SNOOZE = "snooze.txt"   # the workflow caches this file so a stop lasts all day

offset = 0   # id of the next Telegram message to read

def wait(seconds):
    """Pause between checks, answering "status" messages in the meantime.
    Returns True if you asked it to stop for the day."""
    global offset
    end = time.time() + seconds
    if not os.getenv("TELEGRAM_TOKEN"):
        time.sleep(seconds)
        return False
    while (left := end - time.time()) >= 1:
        try:
            for u in telegram("getUpdates", offset=offset, timeout=int(min(left, 25))):
                offset = u["update_id"] + 1
                m = u.get("message") or {}
                mine = str(m.get("chat", {}).get("id")) == os.environ["TELEGRAM_CHAT_ID"]
                recent = time.time() - m.get("date", 0) < 600
                word = m.get("text", "").strip().lower().lstrip("/")
                if mine and recent and word == "status":
                    try:
                        report = status_report()
                    except Exception as e:
                        report = f"Couldn't read Alta's page: {e}"
                    telegram("sendMessage", chat_id=m["chat"]["id"], text=report)
                elif mine and recent and word == "stop":
                    open(SNOOZE, "w").write(f"{datetime.now(TZ):%Y-%m-%d}")
                    telegram("sendMessage", chat_id=m["chat"]["id"],
                             text="Alerts are off for the rest of today. To turn them "
                                  "back on, run the workflow with --now.")
                    return True
        except Exception as e:
            print("telegram check failed:", e, flush=True)
            time.sleep(min(10, max(0, end - time.time())))
    return False

def main():
    if "--test" in sys.argv:
        return notify("Test: Alta rope drop alerts are working")
    if "--list" in sys.argv:
        for k, v in read_status().items():
            print(f"{v:20} {k}")
        return
    watch()

def watch():
    start, state, failures, first = time.time(), {}, 0, True
    if "--now" in sys.argv and os.path.exists(SNOOZE):
        os.remove(SNOOZE)
    while time.time() - start < MAX_RUN:
        now = datetime.now(TZ)
        if not (OPEN_FROM <= (now.hour, now.minute) < OPEN_UNTIL):
            print(f"{now:%H:%M} is outside the watch window; stopping", flush=True)
            break
        if first:
            first = False
            if os.path.exists(SNOOZE):
                notify("Alerts are snoozed for today. Run the workflow with --now to start anyway.")
                break
        try:
            new = read_status()
            if not state:
                notify("Ropedrop is running \u2705\n" + status_report(new) +
                       "\n\nSend status for the latest, or stop to turn alerts off for today.")
            changed = changes(state, new)
            if changed:
                notify("\n".join(changed))
            state.update(new)
            failures = 0
        except Exception as e:
            failures += 1
            print("check failed:", e, flush=True)
            if failures == 5:
                try:
                    notify("Alta alerts are failing. Check the logs.")
                except Exception as e2:
                    print(e2)
        if wait(POLL):
            break

if __name__ == "__main__":
    main()
