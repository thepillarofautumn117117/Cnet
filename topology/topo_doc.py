"""Topology documents: the JSON format the web builder edits and the lab deploys.

    {"name": "Campus",
     "nodes": [{"id": "c1", "type": "router", "role": "core", "label": "Core 1",
                "dpid": 1, "x": 330, "y": 170},
               {"id": "h1", "type": "pc", "ip": "10.0.0.1", "x": 147, "y": 525}, ...],
     "links": [{"a": "c1", "b": "c2", "bw": 100, "delay": "1ms"}, ...]}

Node types: ``router`` and ``switch`` are both OpenFlow switches (Open vSwitch);
they only differ in symbol and role, because in SDN every forwarding device
just forwards - the controller does the routing. ``pc`` and ``server`` are hosts.

normalise() validates a document coming from the browser and fills defaults;
everything the root-level lab agent executes is derived from a normalised
document only, so names, addresses and numbers are always checked first.
"""
import copy
import ipaddress
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATES = os.path.join(HERE, "topologies")
CAMPUS_FILE = os.path.join(TEMPLATES, "campus.json")
ACTIVE_FILE = os.environ.get("CAMPUS_ACTIVE_TOPOLOGY", os.path.join(HERE, "active.json"))

FORWARDING = ("router", "switch")
ENDPOINTS = ("pc", "server")
TYPES = FORWARDING + ENDPOINTS
ROLES = ("core", "distribution", "access", "datacenter", "edge")
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,7}$")   # Mininet interface names <= 15 chars
DELAY_RE = re.compile(r"^(\d{1,3})ms$")
SUBNET = ipaddress.ip_network("10.0.0.0/24")
MAX_FORWARDING, MAX_HOSTS, MAX_LINKS = 40, 100, 200
CANVAS_W, CANVAS_H = 1000, 600


class TopologyError(ValueError):
    def __init__(self, problems):
        self.problems = problems if isinstance(problems, list) else [problems]
        super().__init__("; ".join(self.problems))


def load(path):
    with open(path) as fh:
        return normalise(json.load(fh))


def load_active():
    """The deployed topology, falling back to the campus template."""
    try:
        return load(ACTIVE_FILE)
    except (OSError, ValueError):
        return load(CAMPUS_FILE)


def save_active(doc):
    tmp = ACTIVE_FILE + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(doc, fh, indent=1)
    os.replace(tmp, ACTIVE_FILE)
    uid, gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    if uid and os.geteuid() == 0:       # keep the file editable by the user
        os.chown(ACTIVE_FILE, int(uid), int(gid))


def templates():
    out = {}
    for fn in sorted(os.listdir(TEMPLATES)):
        if fn.endswith(".json"):
            try:
                out[fn[:-5]] = load(os.path.join(TEMPLATES, fn))
            except (OSError, ValueError):
                pass
    return out


def is_host(node):
    return node["type"] in ENDPOINTS


def _num(v, lo, hi, default):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return min(max(v, lo), hi)


def normalise(doc):
    """Validate and complete a topology document. Raises TopologyError."""
    if not isinstance(doc, dict):
        raise TopologyError("topology must be a JSON object")
    problems = []
    raw_nodes = doc.get("nodes") or []
    raw_links = doc.get("links") or []
    if not isinstance(raw_nodes, list) or not isinstance(raw_links, list):
        raise TopologyError("nodes and links must be lists")

    nodes, ids = [], set()
    for n in raw_nodes:
        if not isinstance(n, dict):
            problems.append("invalid node entry")
            continue
        nid, ntype = str(n.get("id", "")), n.get("type")
        if not NAME_RE.match(nid):
            problems.append("name '%s': 1-8 letters/digits/_ starting with a letter" % nid[:20])
            continue
        if nid in ids:
            problems.append("duplicate name '%s'" % nid)
            continue
        if ntype not in TYPES:
            problems.append("%s: unknown device type" % nid)
            continue
        ids.add(nid)
        node = {"id": nid, "type": ntype,
                "label": str(n.get("label") or nid)[:24],
                "x": round(_num(n.get("x"), 0, CANVAS_W, CANVAS_W / 2)),
                "y": round(_num(n.get("y"), 0, CANVAS_H, CANVAS_H / 2))}
        if ntype in FORWARDING:
            role = n.get("role")
            node["role"] = role if role in ROLES else ("core" if ntype == "router" else "access")
            dpid = n.get("dpid")
            node["dpid"] = int(dpid) if isinstance(dpid, (int, float)) and 0 < dpid < 2 ** 48 else None
        else:
            node["ip"] = n.get("ip")
            node["mac"] = n.get("mac")
        nodes.append(node)

    fwd = [n for n in nodes if n["type"] in FORWARDING]
    hosts = [n for n in nodes if is_host(n)]
    if not fwd:
        problems.append("add at least one router or switch")
    if len(fwd) > MAX_FORWARDING or len(hosts) > MAX_HOSTS:
        problems.append("too many devices (max %d routers/switches, %d PCs/servers)"
                        % (MAX_FORWARDING, MAX_HOSTS))

    # DPIDs: keep valid unique ones, number the rest
    used = set()
    for n in fwd:
        if n["dpid"] in used:
            n["dpid"] = None
        if n["dpid"]:
            used.add(n["dpid"])
    nxt = 1
    for n in fwd:
        if not n["dpid"]:
            while nxt in used:
                nxt += 1
            n["dpid"] = nxt
            used.add(nxt)

    # host addresses
    taken_ip, taken_mac = set(), set()
    for h in hosts:
        try:
            ip = ipaddress.ip_address(str(h["ip"]))
            if ip not in SUBNET or ip in (SUBNET.network_address, SUBNET.broadcast_address):
                raise ValueError
            if str(ip) in taken_ip:
                problems.append("%s: address %s is already used" % (h["id"], ip))
                h["ip"] = None
            else:
                h["ip"] = str(ip)
                taken_ip.add(h["ip"])
        except ValueError:
            if h["ip"]:
                problems.append("%s: IP must be inside %s" % (h["id"], SUBNET))
            h["ip"] = None
    free = (str(a) for a in SUBNET.hosts() if str(a) not in taken_ip)
    for h in hosts:
        if not h["ip"]:
            h["ip"] = next(free)
            taken_ip.add(h["ip"])
    for h in hosts:
        mac = str(h.get("mac") or "").lower()
        if not re.match(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$", mac) or mac in taken_mac:
            last = int(h["ip"].rsplit(".", 1)[1])
            mac = "00:00:0a:00:00:%02x" % last
        h["mac"] = mac
        taken_mac.add(mac)

    # links
    by_id = {n["id"]: n for n in nodes}
    links, pairs, host_links = [], set(), {h["id"]: 0 for h in hosts}
    for l in raw_links:
        if not isinstance(l, dict):
            problems.append("invalid link entry")
            continue
        a, b = str(l.get("a", "")), str(l.get("b", ""))
        if a not in by_id or b not in by_id:
            continue                     # link to a deleted device: drop silently
        if a == b:
            continue
        pair = frozenset((a, b))
        if pair in pairs:
            problems.append("%s and %s are linked twice" % (a, b))
            continue
        if is_host(by_id[a]) and is_host(by_id[b]):
            problems.append("%s - %s: PCs/servers must connect to a router or switch" % (a, b))
            continue
        pairs.add(pair)
        touches_host = is_host(by_id[a]) or is_host(by_id[b])
        if is_host(by_id[b]):            # store host links as host -> switch
            a, b = b, a
        m = DELAY_RE.match(str(l.get("delay", "")))
        delay = "%dms" % min(int(m.group(1)), 500) if m else ("0ms" if touches_host else "2ms")
        links.append({"a": a, "b": b,
                      "bw": _num(l.get("bw"), 1, 1000, 100 if touches_host else 20),
                      "delay": delay})
        if touches_host:
            host_links[a] += 1
    if len(links) > MAX_LINKS:
        problems.append("too many links (max %d)" % MAX_LINKS)
    for h, count in host_links.items():
        if count == 0:
            problems.append("%s is not connected to anything" % h)
        elif count > 1:
            problems.append("%s must connect to exactly one router or switch" % h)

    if problems:
        raise TopologyError(problems)
    return {"name": str(doc.get("name") or "Custom")[:40], "nodes": nodes, "links": links}


def _net_view(doc):
    """The parts of a document that matter to the emulated network."""
    by_id = {n["id"]: n for n in doc["nodes"]}
    fwd = {n["id"]: n["dpid"] for n in doc["nodes"] if n["type"] in FORWARDING}
    core_links, host_links = set(), {}
    for l in doc["links"]:
        if is_host(by_id[l["a"]]):
            h = by_id[l["a"]]
            host_links[h["id"]] = (h["ip"], h["mac"], l["b"], l["bw"], l["delay"])
        else:
            core_links.add((frozenset((l["a"], l["b"])), l["bw"], l["delay"]))
    return fwd, core_links, host_links


def diff(old, new):
    """What deploying ``new`` over ``old`` takes.

    Returns {"rebuild": bool, "add": [host ids], "remove": [host ids], "summary": str}.
    Router/switch or router/switch-link changes need a rebuild; PC/server changes
    are applied live so the controller can be watched discovering them.
    """
    of, oc, oh = _net_view(old)
    nf, nc, nh = _net_view(new)
    if of != nf or oc != nc:
        d_dev = len(set(nf) ^ set(of))
        d_lnk = len(oc ^ nc)
        return {"rebuild": True, "add": [], "remove": [], "summary": "rebuild network",
                "detail": "%d device and %d link changes" % (d_dev, d_lnk)}
    remove = sorted(h for h in oh if h not in nh or nh[h] != oh[h])
    add = sorted(h for h in nh if h not in oh or nh[h] != oh[h])
    parts = []
    if add:
        parts.append("+%d PC/server" % len(add))
    if remove:
        parts.append("-%d PC/server" % len(remove))
    return {"rebuild": False, "add": add, "remove": remove,
            "summary": ", ".join(parts) or "layout only"}


def copy_doc(doc):
    return copy.deepcopy(doc)
