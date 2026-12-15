"""
Prowl mode: an optional sweep of the pools' subnets that finds addresses in use
that the controller doesn't know about (static IPs set on the device, things
behind another router, ...).

How it looks: a TCP connect to a few common ports on every address. Any answer,
even "connection refused", means something is there. No raw sockets, so it
works in a plain container. If the container runs with host networking, the
kernel's ARP table (/proc/net/arp) also gives the MAC of everything that
answered ARP - which catches firewalled devices that ignore every port.

Only pool subnets of a /22 or smaller are scanned, up to MAX_TARGETS addresses
in total. Off by default.

Sanity check: a firewall that "rejects" traffic to another VLAN, or a
transparent proxy, answers for every address, which would make a whole subnet
look taken. When SUSPECT_SHARE or more of a subnet (of at least SUSPECT_MIN
addresses) answers and ARP doesn't confirm it, those answers are dropped and the
subnet is reported as "suspect".
"""

import errno
import ipaddress
import json
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

DEFAULT = {
    "enabled": False,
    "interval_minutes": 60,
    "ports": "80, 443, 22, 53, 445, 8080, 554, 62078",
    "timeout_ms": 600,
}
MIN_PREFIX = 22            # bigger subnets are skipped
MAX_TARGETS = 4096
WORKERS = 64
SUSPECT_SHARE = 0.9
SUSPECT_MIN = 16
ARP_PATH = "/proc/net/arp"

_lock = threading.Lock()   # one sweep at a time


def parse_ports(raw):
    ports = []
    for tok in str(raw or "").replace(",", " ").split():
        try:
            p = int(tok)
        except ValueError:
            continue
        if 1 <= p <= 65535 and p not in ports:
            ports.append(p)
    return ports[:16]


def clean(raw):
    raw = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULT)
    out["enabled"] = bool(raw.get("enabled", False))
    for key, lo, hi in (("interval_minutes", 0, 10080), ("timeout_ms", 100, 5000)):
        try:
            out[key] = max(lo, min(hi, int(float(raw.get(key, out[key])))))
        except (TypeError, ValueError):
            pass
    ports = parse_ports(raw.get("ports", out["ports"]))
    out["ports"] = ", ".join(map(str, ports)) if ports else DEFAULT["ports"]
    return out


def load(text):
    try:
        return clean(json.loads(text or "{}"))
    except ValueError:
        return clean({})


def targets(subnets_list, groups=None):
    """(list of IPv4 host strings, list of skipped subnets) for the pools'
    subnets, deduplicated, capped at MAX_TARGETS. Pass a dict as groups to get
    {subnet: [hosts]} too."""
    out, seen, skipped = [], set(), []
    for subnets in subnets_list:
        for tok in (subnets or "").replace(",", " ").split():
            try:
                net = ipaddress.ip_network(tok, strict=False)
            except ValueError:
                continue
            if net.version != 4:
                continue
            if net.prefixlen < MIN_PREFIX:
                skipped.append(str(net))
                continue
            for h in (net.hosts() if net.prefixlen < 31 else net):
                s = str(h)
                if s not in seen and len(out) < MAX_TARGETS:
                    seen.add(s)
                    out.append(s)
                    if groups is not None:
                        groups.setdefault(str(net), []).append(s)
    return out[:MAX_TARGETS], skipped


def probe(ip, ports, timeout):
    """Port that answered (0 = refused, still alive), or None."""
    for port in ports:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            rc = s.connect_ex((ip, port))
        except OSError:
            rc = errno.EHOSTUNREACH
        finally:
            s.close()
        if rc == 0:
            return port
        if rc == errno.ECONNREFUSED:
            return 0
        if rc in (errno.EHOSTUNREACH, errno.ENETUNREACH):
            return None    # nothing answered ARP: no point trying more ports
    return None


def read_arp(path=None):
    """{ip: mac} of complete ARP entries, or None if the table can't be read."""
    try:
        with open(path or ARP_PATH) as fh:
            lines = fh.read().splitlines()[1:]
    except OSError:
        return None
    out = {}
    for line in lines:
        parts = line.split()
        if len(parts) >= 4 and parts[2] != "0x0" and parts[3] != "00:00:00:00:00:00":
            out[parts[0]] = parts[3].lower()
    return out


def sweep(ips, ports, timeout):
    """{ip: {"port": int or None, "mac": str or ""}} for everything that answered,
    and whether the ARP table showed anything for these addresses."""
    found = {}
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for ip, port in zip(ips, ex.map(lambda i: probe(i, ports, timeout), ips)):
            if port is not None:
                found[ip] = {"port": port or None, "mac": ""}
    arp = read_arp() or {}
    wanted = set(ips)
    arp_hits = {ip: mac for ip, mac in arp.items() if ip in wanted}
    for ip, mac in arp_hits.items():
        found.setdefault(ip, {"port": None, "mac": ""})["mac"] = mac
    return found, bool(arp_hits)


def drop_suspect(found, groups):
    """Remove answers from subnets where (nearly) everything answered without
    ARP backing it up. Returns those subnets."""
    suspect = []
    for net, hosts in groups.items():
        if len(hosts) < SUSPECT_MIN:
            continue
        answered = [ip for ip in hosts if ip in found]
        if len(answered) >= SUSPECT_SHARE * len(hosts):
            unconfirmed = [ip for ip in answered if not found[ip]["mac"]]
            if unconfirmed:
                suspect.append(net)
                for ip in unconfirmed:
                    del found[ip]
    return suspect


def init_db(db):
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS prowl_hosts (
            ip         TEXT PRIMARY KEY,
            mac        TEXT NOT NULL DEFAULT '',
            port       INTEGER,
            first_seen INTEGER NOT NULL,
            last_seen  INTEGER NOT NULL,
            ignored    INTEGER NOT NULL DEFAULT 0
        );
        """
    )


def save(db, found, now=None):
    now = now or int(time.time())
    for ip, info in found.items():
        db.execute(
            "INSERT INTO prowl_hosts (ip, mac, port, first_seen, last_seen) VALUES (?,?,?,?,?) "
            "ON CONFLICT(ip) DO UPDATE SET last_seen=excluded.last_seen, port=excluded.port, "
            "mac=CASE WHEN excluded.mac != '' THEN excluded.mac ELSE prowl_hosts.mac END, "
            # a new MAC on an ignored address is a different device: show it again
            "ignored=CASE WHEN excluded.mac != '' AND prowl_hosts.mac != '' "
            "AND excluded.mac != prowl_hosts.mac THEN 0 ELSE prowl_hosts.ignored END",
            (ip, info["mac"], info["port"], now, now))


def run(db, subnets_list, cfg, status_cb):
    """One sweep (caller holds no lock). status_cb(dict) stores progress.
    Returns the result dict, or None if a sweep is already running."""
    if not _lock.acquire(blocking=False):
        return None
    try:
        start = time.time()
        groups = {}
        ips, skipped = targets(subnets_list, groups)
        status_cb({"running": True, "started": int(start), "targets": len(ips)})
        found, arp = sweep(ips, parse_ports(cfg["ports"]), cfg["timeout_ms"] / 1000)
        suspect = drop_suspect(found, groups)
        save(db, found)
        res = {"running": False, "last_run": int(time.time()), "targets": len(ips),
               "alive": len(found), "seconds": round(time.time() - start, 1),
               "macs": arp, "skipped": skipped,
               "capped": len(ips) >= MAX_TARGETS, "suspect": suspect, "error": ""}
        status_cb(res)
        return res
    finally:
        _lock.release()


def busy():
    return _lock.locked()
