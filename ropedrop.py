"""Alert when something at Alta flips from closed to open. Standard library only."""
import base64, json, os, sys, time, urllib.parse, urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

URL = "https://www.alta.com/lift-terrain-status"
TZ = ZoneInfo("America/Denver")
POLL = 120                      # seconds between checks
MAX_RUN = 5.5 * 3600            # stay under GitHub's 6 hour job limit
# Optional comma-separated filter, e.g. "baldy,ballroom,supreme"
WATCH = [w.strip().lower() for w in os.getenv("WATCH", "").split(",") if w.strip()]

def fetch():
    req = urllib.request.Request(URL, headers={"User-Agent": "personal-ropedrop-alert"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")

def embedded_json(html):
    dec, i = json.JSONDecoder(), 0
    while i < len(html):
        if html[i] in "{[":
            try:
                obj, end = dec.raw_decode(html, i)
                yield obj
                i = end
                continue
            except (ValueError, RecursionError):
                pass
        i += 1

def walk(node, parent, out):
    """Collect every object that has a name and a true/false 'open' field."""
    print(node)
    if isinstance(node, dict):
        name = node.get("name")
        if isinstance(name, str):
            if isinstance(node.get("open"), bool):
                out[f"{parent} / {name}" if parent else name] = node["open"]
            parent = name
        for v in node.values():
            walk(v, parent, out)
    elif isinstance(node, list):
        for v in node:
            walk(v, parent, out)

def parse(html):
    out = {}
    for obj in embedded_json(html):
        walk(obj, "", out)
    return out

def newly_open(old, new):
    return [k for k, is_open in new.items()
            if is_open and old.get(k) is False
            and (not WATCH or any(w in k.lower() for w in WATCH))]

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
    elif os.getenv("NTFY_TOPIC"):   # free push notification
        post(f"https://ntfy.sh/{os.environ['NTFY_TOPIC']}", msg.encode())

def main():
    if "--list" in sys.argv:
        for k, v in parse(fetch()).items():
            print("OPEN  " if v else "closed", k)
        return
    if "--test" in sys.argv:
        return notify("Test: Alta rope drop alerts are working")
    start, state, failures = time.time(), {}, 0
    while time.time() - start < MAX_RUN:
        now = datetime.now(TZ)
        if (now.hour, now.minute) >= (16, 30):
            break
        try:
            new = parse(fetch())
            if not new:
                raise ValueError("no status data found; page format may differ")
            opened = newly_open(state, new)
            if opened:
                notify("Alta just opened: " + ", ".join(opened))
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
        time.sleep(POLL)

if __name__ == "__main__":
    main()
