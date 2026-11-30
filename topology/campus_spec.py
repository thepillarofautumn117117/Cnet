"""The deployed topology as simple lookup tables.

Built from the active topology document (topology/active.json, written by the
lab on every deploy; topology/topologies/campus.json until then) - see
topo_doc.py for the format. Used by:

  * topology/campus_topo.py  -> builds the Mininet network
  * controller/              -> names, device types and link capacities of the
                               discovered switches (the graph itself is still
                               discovered live via LLDP; this only adds metadata)
  * experiments/             -> host names and addresses

The controller calls maybe_reload() every second, so a deploy from the web
builder is picked up without a restart.
"""
import os

import topo_doc

QUEUE_SIZE = 200        # packets per shaped interface (~120 ms at 20 Mbps)
DEFAULT_CAPACITY = 20.0
HOST_LINK_BW = 100

DOC = None
SWITCHES = {}           # name -> (dpid, role, label, x, y, type)
SWITCH_LINKS = []       # (a, b, bw_mbps, delay)
HOSTS = {}              # name -> (ip, mac, switch, type)
HOST_LINKS = {}         # name -> (bw_mbps, delay)
DPID_TO_NAME = {}
IP_TO_HOST = {}
_loaded_from = (None, None)


def load(doc):
    """Make ``doc`` (a normalised topology document) the current spec."""
    global DOC, SWITCHES, SWITCH_LINKS, HOSTS, HOST_LINKS, DPID_TO_NAME, IP_TO_HOST
    by_id = {n["id"]: n for n in doc["nodes"]}
    switches, links, hosts, host_links = {}, [], {}, {}
    for n in doc["nodes"]:
        if n["type"] in topo_doc.FORWARDING:
            switches[n["id"]] = (n["dpid"], n["role"], n["label"], n["x"], n["y"], n["type"])
    for l in doc["links"]:
        if topo_doc.is_host(by_id[l["a"]]):
            h = by_id[l["a"]]
            hosts[h["id"]] = (h["ip"], h["mac"], l["b"], h["type"])
            host_links[h["id"]] = (l["bw"], l["delay"])
        else:
            links.append((l["a"], l["b"], l["bw"], l["delay"]))
    DOC, SWITCHES, SWITCH_LINKS, HOSTS, HOST_LINKS = doc, switches, links, hosts, host_links
    DPID_TO_NAME = {v[0]: k for k, v in switches.items()}
    IP_TO_HOST = {v[0]: k for k, v in hosts.items()}


def _mtime(path):
    try:
        return os.stat(path).st_mtime
    except OSError:
        return None


def maybe_reload():
    """Reload if the active topology file changed. Returns True when it did."""
    global _loaded_from
    stamp = (topo_doc.ACTIVE_FILE, _mtime(topo_doc.ACTIVE_FILE))
    if stamp == _loaded_from:
        return False
    _loaded_from = stamp
    load(topo_doc.load_active())
    return True


def use_campus():
    """Experiments always run on the campus template."""
    doc = topo_doc.load(topo_doc.CAMPUS_FILE)
    load(doc)
    return doc


def dpid_str(dpid):
    return "%016x" % dpid


def _link(dpid_a, dpid_b):
    a, b = DPID_TO_NAME.get(dpid_a), DPID_TO_NAME.get(dpid_b)
    for x, y, bw, delay in SWITCH_LINKS:
        if {x, y} == {a, b}:
            return bw, delay
    return None


def link_capacity(dpid_a, dpid_b):
    """Configured capacity (Mbps) of the link between two switch DPIDs."""
    l = _link(dpid_a, dpid_b)
    return float(l[0]) if l else DEFAULT_CAPACITY


def link_delay_ms(dpid_a, dpid_b):
    l = _link(dpid_a, dpid_b)
    return float(l[1].rstrip("ms")) if l else 1.0


maybe_reload()
