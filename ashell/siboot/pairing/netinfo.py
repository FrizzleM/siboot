"""What this device's network looks like from inside a-Shell: its interfaces
and addresses (from `ifconfig`, which a-Shell has, or sockets), the Wi-Fi
address the pairing's announcement names, the loopback's tunnel (WireGuard
or LocalDevVPN), the addresses this iPhone reaches itself at with no VPN
(`direct_addresses`), and whether Wi-Fi or mobile data is on (`links`)."""

import ipaddress
import re
import socket
import subprocess

from .. import state

VPN_PEER = "10.7.0.1"
# Which app the tunnel is, by the address it gives this device:
# SideStore.conf (siboot's Loopback.conf is the same) and LocalDevVPN's
# default.
VPN_KINDS = {"10.7.0.10": "WireGuard", "10.7.0.0": "LocalDevVPN"}


def _hwassist_split(text):
    """Some ifconfig builds leave out the line break after `hwassist=…<…>`
    (rootshell's does): split such lines again."""
    lines = []
    for line in text.splitlines():
        while True:
            at = line.find("hwassist=")
            end = line.find(">", at) + 1 if at >= 0 else 0
            if at < 0 or end == 0 or end >= len(line):
                break
            lines.append(line[:end])
            line = line[end:]
        lines.append(line)
    return lines


def parse_ifconfig(text):
    """[{name, flags, inet: [{addr, peer, mask, broadcast}], inet6: [addr]}]"""
    ifaces = []
    cur = None
    for line in _hwassist_split(text):
        if line and not line[0].isspace():
            m = re.match(r"([\w.\-]+):\s*flags=\w+<([^>]*)>", line)
            if m:
                cur = {"name": m.group(1), "flags": m.group(2).split(","), "inet": [], "inet6": []}
                ifaces.append(cur)
            continue
        if cur is None:
            continue
        words = line.split()
        if not words:
            continue
        if words[0] == "inet" and len(words) > 1:
            entry = {"addr": words[1], "peer": None, "mask": None, "broadcast": None}
            if "-->" in words:
                entry["peer"] = words[words.index("-->") + 1]
            if "netmask" in words:
                mask = words[words.index("netmask") + 1]
                try:
                    entry["mask"] = socket.inet_ntoa(int(mask, 16).to_bytes(4, "big")) if mask.startswith("0x") else mask
                except (ValueError, OSError):
                    pass
            if "broadcast" in words:
                entry["broadcast"] = words[words.index("broadcast") + 1]
            cur["inet"].append(entry)
        elif words[0] == "inet6" and len(words) > 1:
            cur["inet6"].append(words[1])
    return ifaces


def run_ifconfig():
    """ifconfig's output (a-Shell runs its command for subprocess; proven on
    the device) and how it was got."""
    try:
        out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=10).stdout
        return out, "subprocess" if out.strip() else "no output"
    except Exception as e:
        return "", "subprocess: %s" % e


def _link_local(addr):
    return addr.startswith("169.254.") or addr.startswith("127.")


def routable6(addr):
    """Whether `addr` is an IPv6 address a network hands out: global unicast
    (2000::/3) or unique local (fc00::/7). Not a link-local one, which needs
    no network."""
    try:
        first = socket.inet_pton(socket.AF_INET6, addr.split("%")[0])[0]
    except (OSError, ValueError):
        return False
    return first & 0xE0 == 0x20 or first & 0xFE == 0xFC


def _broadcast(addr, mask):
    try:
        a = int.from_bytes(socket.inet_aton(addr), "big")
        m = int.from_bytes(socket.inet_aton(mask), "big")
        return socket.inet_ntoa((a | (~m & 0xFFFFFFFF)).to_bytes(4, "big"))
    except OSError:
        return None


def route_address():
    """The address the system would send from towards the local network: a UDP
    connect sends nothing."""
    for target in ("192.168.1.1", "10.255.255.255", "172.16.0.1"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect((target, 9))
            addr = s.getsockname()[0]
            s.close()
            if addr != "0.0.0.0" and not _link_local(addr):
                return addr
        except OSError:
            pass
    return None


def _is_vpn(iface, entry):
    """The loopback's tunnel: a utun with an 10.7.x.x address (its own, or
    its peer's: LocalDevVPN's peer is 10.7.0.1), or one next to Settings'
    Device IP."""
    if not iface.startswith(("utun", "ipsec")):
        return False
    near = {"10.7.", ".".join((state.settings()["device_ip"] or VPN_PEER).split(".")[:2]) + "."}
    return any((a or "").startswith(tuple(near)) for a in (entry["addr"], entry["peer"]))


def _lan(ifaces, route=None):
    """(interface, inet entry) of this device's Wi-Fi, or None. Wi-Fi is
    usually en0, but not always: interface names are not API, and a user's
    iPhone14,5 had its Wi-Fi address on en2 and none on en0 (BariStore 1.3.3
    looked at en0 only and said "Not on Wi-Fi", as siboot's `links` did).
    So any `en` interface (Wi-Fi, or Ethernet through an adapter) with an
    IPv4 address that is not link-local: the one the system routes the local
    network through first, then en0, then the first. From BariStore 1.3.4, by
    way of siboot X (iamgasgass/sibootX)."""
    found = [(i, e) for i in ifaces if re.fullmatch(r"en\d+", i["name"])
             for e in i["inet"] if not _link_local(e["addr"])]
    return next((f for f in found if f[1]["addr"] == route), None) or \
        next((f for f in found if f[0]["name"] == "en0"), None) or (found[0] if found else None)


def _lan6(ifaces):
    """en0's IPv6 addresses the network handed out (`routable6`), for a Wi-Fi
    that gives no IPv4 one: some carriers' home internet and some offices run
    IPv6 alone (NAT64). Only en0's: iOS puts IPv6 addresses of its own on
    other `en` interfaces (SideInstaller's NetworkStatus.wifiIsJoined)."""
    return [a.split("%")[0] for i in ifaces if i["name"] == "en0" for a in i["inet6"] if routable6(a)]


def discover():
    """A dict: interfaces, inets [(iface, addr)] and inet6s [(iface, addr)] of
    every address this device has, wifi {iface, addr, mask, broadcast,
    ifindex} (`_lan`), wifi6 {iface, addrs, ifindex} when the Wi-Fi gave only
    IPv6 (`_lan6`), vpn {iface, addr, peer} (the loopback), v6 (the Wi-Fi
    interface's link-local address), how it was found."""
    text, how = run_ifconfig()
    ifaces = parse_ifconfig(text) if text else []
    info = {"how": how, "interfaces": ifaces, "wifi": None, "wifi6": None, "vpn": None, "v6": None,
            "route": route_address(), "inets": [], "inet6s": []}
    for i in ifaces:
        for e in i["inet"]:
            if not e["addr"].startswith("127."):
                info["inets"].append((i["name"], e["addr"]))
            if not _link_local(e["addr"]) and _is_vpn(i["name"], e):
                info["vpn"] = {"iface": i["name"], "addr": e["addr"], "peer": e["peer"] or VPN_PEER}
        for a in i["inet6"]:
            if a != "::1":
                info["inet6s"].append((i["name"], a))
    lan = _lan(ifaces, info["route"])
    if lan:
        i, e = lan
        mask = e["mask"] or "255.255.255.0"
        info["wifi"] = {"iface": i["name"], "addr": e["addr"], "mask": mask,
                        "broadcast": e["broadcast"] or _broadcast(e["addr"], mask)}
        info["v6"] = next((a.split("%")[0] for a in i["inet6"] if a.lower().startswith("fe80")), None)
    if not ifaces and info["route"] and not info["route"].startswith("10.7."):
        info["wifi"] = {"iface": "?", "addr": info["route"], "mask": "255.255.255.0",
                        "broadcast": _broadcast(info["route"], "255.255.255.0")}
        info["how"] += " + route"
    if not lan and _lan6(ifaces):
        info["wifi6"] = {"iface": "en0", "addrs": _lan6(ifaces)}
        info["v6"] = next((a.split("%")[0] for i in ifaces if i["name"] == "en0" for a in i["inet6"]
                           if a.lower().startswith("fe80")), None)
    for wifi in (info["wifi"], info["wifi6"]):
        if wifi:
            try:
                wifi["ifindex"] = socket.if_nametoindex(wifi["iface"])
            except (OSError, ValueError, AttributeError):
                wifi["ifindex"] = 0
    return info


def networks():
    """The networks another device can be on together with this iPhone, its
    Wi-Fi's and its Personal Hotspot's: [{addr, mask, broadcast}]."""
    info = discover()
    found = [{"addr": e["addr"], "mask": e["mask"] or "255.255.255.0",
              "broadcast": e["broadcast"] or _broadcast(e["addr"], e["mask"] or "255.255.255.0")}
             for i in info["interfaces"] if re.fullmatch(r"(en|bridge)\d+", i["name"])
             for e in i["inet"] if not _link_local(e["addr"])]
    return found or ([info["wifi"]] if info["wifi"] else [])


def beside(wifi, addr):
    """Whether `addr` is another device's on the network `wifi` (`networks`,
    discover's)."""
    try:
        net = ipaddress.ip_network("%s/%s" % (wifi["addr"], wifi["mask"]), strict=False)
        a = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return a in net and addr != wifi["addr"] and a not in (net.network_address, net.broadcast_address)


def neighbours(wifi):
    """Every other address on the network `wifi`, to ask who is there: on a
    big one, those that share this iPhone's first three numbers."""
    net = ipaddress.ip_network("%s/%s" % (wifi["addr"], wifi["mask"]), strict=False)
    if net.num_addresses > 1024:
        net = ipaddress.ip_network(wifi["addr"] + "/24", strict=False)
    return [str(a) for a in net.hosts() if str(a) != wifi["addr"]]


def direct_of(text):
    """The addresses this iPhone reaches its own lockdownd at with no VPN
    (device/lockdown.py), from `ifconfig`'s output: [(interface, address)],
    Wi-Fi's first (en0, then any other `en`), then Personal Hotspot's
    (`bridge100`, 172.20.10.1: there as soon as it's on, with nobody joined).
    No others: lockdownd turns down a source that isn't on a network of this
    iPhone's own, as mobile data (`pdp_ip`), a VPN (`utun`) and link-local
    addresses aren't (SideInstaller's DirectLockdownTransport.candidates)."""
    found = [(i["name"], e["addr"]) for i in parse_ifconfig(text) if re.fullmatch(r"(en|bridge)\d+", i["name"])
             for e in i["inet"] if not _link_local(e["addr"])]
    return sorted(found, key=lambda f: 0 if f[0] == "en0" else 1 if f[0].startswith("en") else 2)


def direct_addresses():
    """`direct_of` now; the address the system sends from when `ifconfig`
    gives nothing."""
    text = run_ifconfig()[0]
    if text.strip():
        return direct_of(text)
    route = route_address()
    return [("?", route)] if route and not route.startswith("10.7.") else []


def ask_local_network():
    """One mDNS question to this iPhone's own address on Wi-Fi or Personal
    Hotspot. iOS lets a-Shell use the local network, itself included, only
    once the user allowed it, and asks that at the first try, while a-Shell
    is in front. Whether it was let out; None with no network to ask on."""
    from ..log import line as log
    from . import mdns
    ways = direct_addresses()
    if ways:
        family, to = socket.AF_INET, (ways[0][1], mdns.PORT)
    else:
        # A Wi-Fi that runs IPv6 alone: this iPhone's link-local address on it.
        info = discover()
        if not info["wifi6"] or not info["v6"] or not info["wifi6"]["ifindex"]:
            return None
        family, to = socket.AF_INET6, (info["v6"], mdns.PORT, 0, info["wifi6"]["ifindex"])
    question = mdns.header(0, flags=0, questions=1) + mdns.name("_remotepairing._tcp.local") + b"\x00\x0c\x00\x01"
    s = socket.socket(family, socket.SOCK_DGRAM)
    try:
        s.sendto(question, to)
        return True
    except OSError as e:
        log("network: no Local Network access yet (%s)" % e)
        return False
    finally:
        s.close()


def network_name(iface):
    """What the user calls the network on `iface`."""
    return "Personal Hotspot" if iface.startswith("bridge") else "Wi-Fi"


def vpn_of(text):
    """The loopback's tunnel in `ifconfig`'s output: {iface, addr, peer, kind}
    (kind: VPN_KINDS's name, or None), or None."""
    for i in parse_ifconfig(text):
        for e in i["inet"]:
            if not _link_local(e["addr"]) and _is_vpn(i["name"], e):
                return {"iface": i["name"], "addr": e["addr"], "peer": e["peer"] or VPN_PEER,
                        "kind": VPN_KINDS.get(e["addr"])}
    return None


def is_own(address):
    """Whether `address` is one of this iPhone's own."""
    return any(e["addr"] == address for i in parse_ifconfig(run_ifconfig()[0]) for e in i["inet"])


def discover_vpn():
    return vpn_of(run_ifconfig()[0])


class Links:
    """Wi-Fi, mobile data and Personal Hotspot now, the first two as
    SideInstaller's `NetworkStatus.Links` reads them. `known` is False when
    `ifconfig` gave nothing to read."""

    def __init__(self, wifi, mobile, known=True, hotspot=False):
        self.wifi, self.mobile, self.known, self.hotspot = wifi, mobile, known, hotspot

    @property
    def mobile_only(self):
        """On mobile data and not on Wi-Fi. iOS keeps this iPhone's remote
        pairing listener closed then, so every new connection the loopback
        carries to it is refused, on every port; a tunnel opened in Airplane
        Mode keeps working once mobile data is back (SideInstaller's notes:
        iPhone 16, iOS 27.2.1, 2026-11-26)."""
        return self.known and self.mobile and not self.wifi

    @property
    def offline(self):
        """Neither Wi-Fi nor mobile data: Airplane Mode, as a rule."""
        return self.known and not self.mobile and not self.wifi

    def summary(self):
        if not self.known:
            return "ifconfig gave nothing"
        return "Wi-Fi %s, mobile data %s%s" % ("on" if self.wifi else "off", "on" if self.mobile else "off",
                                               ", Personal Hotspot on" if self.hotspot else "")


def links_of(text):
    """Links from `ifconfig`'s output. Wi-Fi is what `_lan` finds: an `en`
    interface with an IPv4 address that isn't link-local, en0 or not; or en0
    with only an IPv6 address the network handed out (`_lan6`). Mobile
    data is a pdp_ip interface that is up with an IPv4 address, or an IPv6
    one that isn't link-local (an IPv6-only carrier gives it no IPv4). Up,
    not running too, as SideInstaller asks: iOS's ifconfig commonly shows
    pdp_ip0 as `flags=8011<UP,POINTOPOINT,MULTICAST>`."""
    if not text.strip():
        return Links(False, False, known=False)
    ifaces = parse_ifconfig(text)
    wifi = _lan(ifaces) is not None or bool(_lan6(ifaces))
    hotspot = any(name.startswith("bridge") for name, _ in direct_of(text))
    mobile = False
    for i in ifaces:
        if i["name"].startswith("pdp_ip") and "UP" in i["flags"]:
            if i["inet"] or any(not a.lower().startswith("fe80") for a in i["inet6"]):
                mobile = True
    return Links(wifi, mobile, hotspot=hotspot)


def links():
    return links_of(run_ifconfig()[0])
