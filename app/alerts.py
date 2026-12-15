"""
Alerts: a push (ntfy) or a webhook POST when something on the network needs a
look. Off by default. Checked after every sync:

  new_device       a device the app has never seen comes online
  duplicate_ip     two devices start actively claiming the same IP
  watched_offline  a locked or reserved device has been offline for N minutes
  pool_full        a pool's subnet goes over N% used (needs pool usage on)
  sync_failed      auto-sync can't reach the controller (and when it recovers)
  prowl_unknown    Prowl mode finds an address in use that no known device explains

Each event fires once per change: what was already alerted is kept in the
`alerts_state` setting, so a duplicate or an offline device isn't repeated on
every sync. Turning alerts on records the current state first, so you aren't
flooded with things that were already true.

The URL is the only place anything is sent. The optional token goes in an
Authorization: Bearer header to that URL and is never shown in the UI again.
"""

import json
import threading
from urllib.parse import urlsplit, urlunsplit

import requests

EVENTS = ("new_device", "duplicate_ip", "watched_offline", "pool_full", "sync_failed",
          "prowl_unknown")
DEFAULT = {
    "enabled": False,
    "method": "ntfy",            # ntfy | webhook
    "url": "",
    "events": {"new_device": True, "duplicate_ip": True, "watched_offline": True,
               "pool_full": False, "sync_failed": True, "prowl_unknown": True},
    "offline_minutes": 15,
    "pool_full_pct": 90,
}
MAX_LINES = 10
TIMEOUT = 10


def clean(raw):
    raw = raw if isinstance(raw, dict) else {}
    out = json.loads(json.dumps(DEFAULT))
    out["enabled"] = bool(raw.get("enabled", False))
    if raw.get("method") in ("ntfy", "webhook"):
        out["method"] = raw["method"]
    url = str(raw.get("url") or "").strip()[:500]
    out["url"] = url if url.lower().startswith(("http://", "https://")) else ""
    ev = raw.get("events") if isinstance(raw.get("events"), dict) else {}
    for k in EVENTS:
        if k in ev:
            out["events"][k] = bool(ev[k])
    for key, lo, hi in (("offline_minutes", 0, 10080), ("pool_full_pct", 1, 100)):
        try:
            out[key] = max(lo, min(hi, int(float(raw.get(key, out[key])))))
        except (TypeError, ValueError):
            pass
    return out


def load(text):
    try:
        return clean(json.loads(text or "{}"))
    except ValueError:
        return clean({})


# ----------------------------------------------------------------------------
# sending
# ----------------------------------------------------------------------------

PRIORITY = {"new_device": 3, "duplicate_ip": 4, "watched_offline": 4, "pool_full": 3,
            "sync_failed": 4, "sync_ok": 2, "test": 3, "prowl_unknown": 4}
TAGS = {"new_device": ["new"], "duplicate_ip": ["warning"], "watched_offline": ["red_circle"],
        "pool_full": ["chart_with_upwards_trend"], "sync_failed": ["x"],
        "sync_ok": ["white_check_mark"], "test": ["wave"], "prowl_unknown": ["mag"]}


def send(cfg, token, event, title, lines, app_name):
    """One message. Raises ValueError with a readable reason."""
    try:
        _send(cfg, token, event, title, lines, app_name)
    except requests.Timeout:
        raise ValueError(f"{urlsplit(cfg['url']).netloc} didn't answer within {TIMEOUT}s")
    except requests.ConnectionError:
        raise ValueError(f"Couldn't connect to {urlsplit(cfg['url']).netloc}")
    except requests.RequestException as e:
        raise ValueError(str(e)[:200])


def _send(cfg, token, event, title, lines, app_name):
    if not cfg["url"]:
        raise ValueError("No alert URL set")
    shown = lines[:MAX_LINES]
    if len(lines) > MAX_LINES:
        shown.append(f"…and {len(lines) - MAX_LINES} more")
    message = "\n".join(shown) or title
    headers = {"User-Agent": "skulk-ipam"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if cfg["method"] == "ntfy":
        # JSON publishing: POST to the server root with the topic in the body,
        # so titles and names can hold any characters
        parts = urlsplit(cfg["url"])
        base_path, _, topic = parts.path.rstrip("/").rpartition("/")
        if not topic:
            raise ValueError("The ntfy URL needs a topic, e.g. https://ntfy.sh/my-network")
        root = urlunsplit((parts.scheme, parts.netloc, base_path + "/", "", ""))
        body = {"topic": topic, "title": f"{app_name}: {title}", "message": message,
                "priority": PRIORITY.get(event, 3), "tags": TAGS.get(event, [])}
        r = requests.post(root, json=body, headers=headers, timeout=TIMEOUT)
    else:
        text = f"{app_name}: {title}\n{message}"
        body = {"app": app_name, "event": event, "title": title, "message": message,
                "items": lines,
                # lets Slack ("text") and Discord ("content") webhooks show it as is
                "text": text[:3000], "content": text[:1900]}
        r = requests.post(cfg["url"], json=body, headers=headers, timeout=TIMEOUT)
    if r.status_code >= 400:
        raise ValueError(f"{r.status_code} from {urlsplit(cfg['url']).netloc}: {r.text[:200]}")


def send_background(cfg, token, messages, app_name):
    """Send without holding up the sync; failures go to the log."""
    def run():
        for event, title, lines in messages:
            try:
                send(cfg, token, event, title, lines, app_name)
            except Exception as e:
                print(f"[alerts] {event} not sent: {e}", flush=True)
    if messages:
        threading.Thread(target=run, daemon=True).start()


# ----------------------------------------------------------------------------
# deciding what to send
# ----------------------------------------------------------------------------

def _plural(n, one, many=None):
    return one if n == 1 else (many or one + "s")


def evaluate(state, cfg, snap, now):
    """Compare a snapshot with what was already alerted.
    snap = {"new": [line], "dups": {ip: line}, "watched": {mac: (line, last_seen, online)},
            "pools": {pid: (line, pct)}}
    Returns (messages, new_state). With no saved state it only records one."""
    ev = cfg["events"]
    state = state or {}
    first = not state.get("base")     # nothing recorded yet: just take a baseline
    msgs = []

    if ev["new_device"] and snap["new"] and not first:
        n = len(snap["new"])
        msgs.append(("new_device", f"{n} new {_plural(n, 'device')} online", snap["new"]))

    old_dups = set(state.get("dups", []))
    fresh = [ip for ip in snap["dups"] if ip not in old_dups]
    if ev["duplicate_ip"] and fresh and not first:
        title = f"Duplicate IP {fresh[0]}" if len(fresh) == 1 else f"{len(fresh)} duplicate IPs"
        msgs.append(("duplicate_ip", title, [snap["dups"][ip] for ip in fresh]))

    # offline long enough -> alert once; back online -> eligible again
    gone = set(state.get("offline", []))
    cutoff = now - cfg["offline_minutes"] * 60
    late = {mac for mac, (_, last, online) in snap["watched"].items()
            if not online and (last or 0) <= cutoff}
    fresh_off = [mac for mac in late if mac not in gone]
    if ev["watched_offline"] and fresh_off and not first:
        n = len(fresh_off)
        msgs.append(("watched_offline", f"{n} locked/reserved {_plural(n, 'device')} offline",
                     [snap["watched"][m][0] for m in sorted(fresh_off)]))
    still = {mac for mac in gone if mac in snap["watched"] and not snap["watched"][mac][2]}

    full = {str(pid) for pid, (_, pct) in snap["pools"].items() if pct >= cfg["pool_full_pct"]}
    fresh_full = [pid for pid in full if pid not in set(state.get("full", []))]
    if ev["pool_full"] and fresh_full and not first:
        n = len(fresh_full)
        msgs.append(("pool_full", f"{n} {_plural(n, 'pool')} over {cfg['pool_full_pct']}% full",
                     [snap["pools"][int(p)][0] for p in fresh_full]))

    found = snap.get("prowl", {})
    fresh_prowl = [ip for ip in found if ip not in set(state.get("prowl", []))]
    if ev.get("prowl_unknown") and fresh_prowl and not first:
        n = len(fresh_prowl)
        msgs.append(("prowl_unknown", f"{n} unknown {_plural(n, 'device')} found by Prowl",
                     [found[ip] for ip in fresh_prowl]))

    new_state = dict(state, base=True, dups=sorted(snap["dups"]), offline=sorted(late | still),
                     full=sorted(full), prowl=sorted(found))
    return msgs, new_state


def sync_result(state, cfg, ok, error=""):
    """Sync failed (once per outage) / working again."""
    state = state or {}
    failing = bool(state.get("sync_failed"))
    msgs = []
    if cfg["events"]["sync_failed"]:
        if not ok and not failing:
            msgs.append(("sync_failed", "Sync is failing", [str(error)[:300]]))
        elif ok and failing:
            msgs.append(("sync_ok", "Sync is working again", []))
    return msgs, dict(state, sync_failed=not ok)
