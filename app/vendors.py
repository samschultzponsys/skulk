"""
Device makers from MAC addresses.

The first half of a MAC (the OUI) is registered to a manufacturer with the
IEEE. netaddr ships the IEEE list, so lookups are local: nothing is sent
anywhere. Phones and laptops often use a random "private" MAC instead; those
have the locally-administered bit set and are labelled as such.
"""

import functools
import re

try:
    from netaddr import EUI, NotRegisteredError
except ImportError:   # the feature just shows nothing without the package
    EUI = None
    NotRegisteredError = Exception

PRIVATE = "Private MAC"

# trailing company-form noise: "Apple, Inc." -> "Apple"
_SUFFIX = re.compile(
    r"[\s,.]+(inc|incorporated|corp|corporation|co|company|ltd|limited|llc|l\.l\.c|gmbh|"
    r"ag|s\.a|sa|b\.v|bv|oy|ab|pte|pty|plc|srl|s\.r\.l|kg|technologies|technology|tech|"
    r"electronics|international|group|holdings)\.?$", re.I)


def short_name(org):
    name = " ".join((org or "").split())
    while True:
        new = _SUFFIX.sub("", name).strip(" ,.")
        if not new or new == name:
            break
        name = new
    return name[:40]


@functools.lru_cache(maxsize=8192)
def lookup(mac):
    """Maker name for a normalized MAC (aa:bb:cc:dd:ee:ff), PRIVATE for a
    randomized one, or "" when unknown."""
    if not mac or len(mac) < 8:
        return ""
    try:
        first = int(mac[:2], 16)
    except ValueError:
        return ""
    if first & 0x02:          # locally administered = randomized / private
        return PRIVATE
    if EUI is None:
        return ""
    try:
        eui = EUI(mac)
        org = eui.oui.registration().org
        if "registration authority" in org.lower():
            # small MA-M / MA-S / IAB blocks share one OUI; the IAB list is the
            # only finer one netaddr has
            try:
                org = eui.iab.registration().org
            except Exception:
                return ""
    except (NotRegisteredError, Exception):
        return ""
    return short_name(org)
