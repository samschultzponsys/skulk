"""
Pool usage, the subnet map and the free-IP finder.

Only IPv4 subnets of a /16 or smaller count (bigger ones have too many
addresses to list). An address is:
  used    - actively claimed: online, reserved, locked or added by hand
  recent  - an offline device had it within the grace period (it may come back)
  old     - last used longer ago than that; counts as free
  prowl   - nobody the controller knows has it, but Prowl mode found something
            answering there within the grace period; counts as in use
  skip    - in the pool's "keep free" list (gateway, DHCP range, ...). With no
            list, the first usable address of each subnet is assumed to be the
            gateway.
  free    - anything else
"""

import ipaddress

MIN_PREFIX = 16      # /16 and smaller get usage numbers and a map
BLOCK = 24           # the map shows one /24 (or a smaller subnet) at a time


def pool_nets(subnets):
    nets = []
    for tok in (subnets or "").replace(",", " ").split():
        try:
            net = ipaddress.ip_network(tok, strict=False)
        except ValueError:
            continue
        if net.version == 4 and net.prefixlen >= MIN_PREFIX:
            nets.append(net)
    return nets


def hosts(net):
    """(first, last) usable address as ints."""
    lo, hi = int(net.network_address), int(net.broadcast_address)
    return (lo, hi) if net.prefixlen >= 31 else (lo + 1, hi - 1)


def parse_skip(raw):
    """"10.0.20.1, 10.0.20.100-10.0.20.199" (or "10.0.20.100-199") ->
    (normalized text, [(start, end)], error or None)."""
    out, ranges = [], []
    for tok in (raw or "").replace(",", " ").split():
        a, _, b = tok.partition("-")
        try:
            start = ipaddress.IPv4Address(a)
            if not b:
                end = start
            elif "." in b:
                end = ipaddress.IPv4Address(b)
            else:   # last-octet shorthand: 10.0.20.100-199
                end = ipaddress.IPv4Address(a.rsplit(".", 1)[0] + "." + b)
        except ValueError:
            return None, [], f"'{tok}' is not an IPv4 address or range"
        if int(end) < int(start):
            return None, [], f"'{tok}': the range ends before it starts"
        if int(end) - int(start) > 65535:
            return None, [], f"'{tok}' is too large a range"
        ranges.append((int(start), int(end)))
        out.append(str(start) if start == end else f"{start}-{end}")
    return ", ".join(out), ranges, None


def skip_ranges(nets, skip_text):
    _, ranges, err = parse_skip(skip_text)
    if err or not (skip_text or "").strip():
        # nothing listed: assume the first usable address is the gateway
        return [(hosts(n)[0], hosts(n)[0]) for n in nets if n.prefixlen < 31]
    return ranges


def _skipped(ip, ranges):
    return any(a <= ip <= b for a, b in ranges)


def address_states(devices, active_claim, grace_cutoff, prowl_hosts=()):
    """{ip_int: {"state", "dev", "reserved", "count"}} over every device row
    (plus Prowl finds). The strongest state wins (used > prowl > recent > old)."""
    rank = {"used": 3, "recent": 2, "old": 1}
    out = {}
    for d in devices:
        try:
            ip = int(ipaddress.IPv4Address((d["ip"] or "").strip()))
        except ValueError:
            continue
        if active_claim(d):
            st = "used"
        elif (d["last_seen"] or 0) >= grace_cutoff:
            st = "recent"
        else:
            st = "old"
        cur = out.get(ip)
        if cur is None:
            out[ip] = {"state": st, "dev": d, "reserved": bool(d["is_reserved"]),
                       "count": 1 if st == "used" else 0}
            continue
        cur["count"] += 1 if st == "used" else 0
        cur["reserved"] = cur["reserved"] or bool(d["is_reserved"])
        if rank[st] > rank[cur["state"]] or (
                st == cur["state"] and (d["last_seen"] or 0) > (cur["dev"]["last_seen"] or 0)):
            cur["state"], cur["dev"] = st, d
    for h in prowl_hosts:
        if (h["last_seen"] or 0) < grace_cutoff:
            continue
        try:
            ip = int(ipaddress.IPv4Address(h["ip"]))
        except ValueError:
            continue
        cur = out.get(ip)
        if cur is None:
            out[ip] = {"state": "prowl", "dev": None, "reserved": False, "count": 0,
                       "prowl": h}
        elif cur["state"] != "used":
            cur["state"], cur["prowl"] = "prowl", h
    return out


def _merge(ranges):
    out = []
    for a, b in sorted(ranges):
        if out and a <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def usage(nets, states, skips):
    """Counts over the pool's usable addresses (overlapping subnets once).
    Works on ranges, so a /16 costs no more than a /24."""
    spans = _merge(hosts(n) for n in nets)
    size = sum(b - a + 1 for a, b in spans)
    inside = lambda ip: any(a <= ip <= b for a, b in spans)
    used = recent = prowled = 0
    held = set()
    for ip, info in states.items():
        if info["state"] in ("used", "prowl", "recent") and inside(ip):
            held.add(ip)
            if info["state"] == "recent":
                recent += 1
            else:
                used += 1
                prowled += info["state"] == "prowl"
    skipped = 0
    for a, b in _merge(skips):
        for sa, sb in spans:
            lo, hi = max(a, sa), min(b, sb)
            if lo <= hi:
                skipped += hi - lo + 1 - sum(1 for ip in held if lo <= ip <= hi)
    if not size:
        return None
    return {"size": size, "used": used, "recent": recent, "skipped": skipped, "prowl": prowled,
            "free": size - used - recent - skipped,
            "pct": round(100 * used / size)}


def free_ips(nets, states, skips, limit=5):
    out = []
    for net in nets:
        lo, hi = hosts(net)
        for ip in range(lo, hi + 1):
            if states.get(ip, {}).get("state") in ("used", "prowl", "recent") or _skipped(ip, skips):
                continue
            s = str(ipaddress.IPv4Address(ip))
            if s not in out:
                out.append(s)
                if len(out) >= limit:
                    return out
    return out


def blocks(nets):
    """The /24 (or smaller) blocks the map can show, in order."""
    out = []
    for net in nets:
        subs = [net] if net.prefixlen >= BLOCK else list(net.subnets(new_prefix=BLOCK))
        for s in subs:
            if str(s) not in out:
                out.append(str(s))
    return out


def block_map(block, nets, states, skips, name_of):
    """One cell per address in the block."""
    cells = []
    edges = set()
    for net in nets:
        if net.prefixlen < 31:
            edges.add(int(net.network_address))
            edges.add(int(net.broadcast_address))
    for addr in block:
        ip = int(addr)
        cell = {"ip": str(addr), "state": "free"}
        info = states.get(ip)
        if ip in edges:
            cell["state"] = "edge"
        elif info and info["state"] in ("used", "prowl", "recent"):
            cell["state"] = info["state"]
        elif _skipped(ip, skips):
            cell["state"] = "skip"
        if info and info.get("prowl") and info["state"] == "prowl":
            cell["prowl_mac"] = info["prowl"]["mac"] or ""
        if info and info["dev"] is not None:
            cell["name"] = name_of(info["dev"])
            cell["device_id"] = info["dev"]["id"]
            cell["reserved"] = info["reserved"]
            cell["dup"] = info["count"] > 1
            if info["state"] == "old":
                cell["old"] = True
        cells.append(cell)
    return cells
