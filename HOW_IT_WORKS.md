# How this project works, in plain words

This file explains the project without assuming you know networking. Technical words are explained the
first time they appear, and there is a [glossary](#glossary) at the end. To run the project, see
[Quick start in the README](README.md#quick-start).

## The one-minute version

We built a small **university campus network** inside one computer: a library, a computer science
building, an admin block, a hostel and a data centre with two servers. In a normal network, every box
(router or switch) decides on its own where to send each packet. In our network the boxes decide
nothing. One program, the **controller**, makes every decision for the whole network and tells each box
what to do. This idea is called **SDN (Software-Defined Networking)**.

We wrote that controller ourselves. It:

1. **draws the map**: finds out which boxes exist and how they are cabled together;
2. **picks a path** for every conversation between two computers;
3. **writes forwarding rules** into each box along that path;
4. **fixes things when a cable breaks**: it moves traffic to another path in about 20–30 milliseconds;
5. **treats traffic differently**: quick, small traffic (web pages, ping) gets fast routes; big file
   transfers get wide routes, so they don't slow everyone else down.

A web **dashboard** lets you watch all of this live, in the style of Cisco Packet Tracer: you can see the
controller sending instructions to the boxes as little envelopes.

## 1. What a network is made of

| Thing | What it is | In our campus |
|---|---|---|
| **Host** (PC or server) | a computer that sends and receives data | PCs `h1`–`h8`, servers `srv_web` and `srv_bulk` |
| **Switch / router** | a box with several ports that passes data on towards its destination | `a1`–`a4` (one per building), `d1`–`d4`, `c1`, `c2`, `dc` |
| **Link** | a cable between two ports | 29 cables, each with a speed limit such as 20 Mbps |
| **Packet** | a small piece of data (up to about 1500 bytes) with a "from" and "to" address on it | everything: a web page is many packets |

Every host has an **IP address** (like a postal address, e.g. `10.0.0.1`) and a **MAC address** (the
network card's own serial number). Every port on a box has a name such as `eth2`.

## 2. Normal networks vs SDN

Think of a city's roads.

* **Normal network:** every junction has its own traffic officer. Each officer talks to the neighbouring
  officers, builds their own idea of the city, and decides where to wave each car. If a road is blocked,
  the news spreads slowly from officer to officer.
* **SDN:** the junctions only have traffic lights that follow written instructions. One **control room**
  sees the whole city at once, decides the routes, and sends the instructions to every junction. If a
  road is blocked, the control room knows straight away and re-plans.

In SDN terms:

* the boxes that move packets are the **data plane** (the roads and traffic lights);
* the controller that makes decisions is the **control plane** (the control room);
* they talk using a standard language called **OpenFlow**.

That is why the dashboard draws the controller in its own band at the top ("CONTROL PLANE"), above
the network ("DATA PLANE"), with dotted lines to every box: those dotted lines are the OpenFlow
connections.

## 3. The pieces of this project

| Piece | What it is | Analogy |
|---|---|---|
| **Mininet** | creates a pretend network inside one Linux computer: virtual PCs, boxes and cables that behave like real ones | a model railway |
| **Open vSwitch (OVS)** | the software boxes Mininet uses. Each has a **flow table**: a list of rules like "packets for 10.0.0.101 → send out of port 3" | traffic lights that follow written instructions |
| **OpenFlow 1.3** | the language between the controller and the boxes (over TCP port 6653) | the radio between the control room and the junctions |
| **os-ken** | a Python toolkit for writing OpenFlow controllers (the maintained version of the well-known *Ryu*) | the control room's desk and telephone |
| **Our controller app** (`controller/`) | the brain: map, paths, rules, failure handling. **This is the part we wrote and the core of the assignment** | the people in the control room |
| **The dashboard** (`dashboard/`) | a web page that shows what the controller knows and does | the big screen on the control room wall |
| **The lab** (`topology/lab.py`) | a small helper that runs Mininet (it needs admin rights) and carries out what you click: build the network, break a cable, start a ping | the person who walks out and actually cuts the road |

**There are no "real" routers here.** Every box is an Open vSwitch box with no routing brain of its own.
The router symbol on the dashboard just marks the core and distribution boxes. This is normal in SDN:
the controller does the routing for all of them.

## 4. The campus we built

```
                 srv_web ── dc ── srv_bulk          data centre (the two servers)
                          /    \
                        c1 ──── c2                  core            (100 Mbps between them)
                     /  |  \  /  |  \
                   d1   d2   d3   d4                distribution    (50 Mbps up to the core)
                   | \  / \  / \  / |
                   a1   a2   a3   a4                access          (20 Mbps up to distribution)
                  h1 h2 h3 h4 h5 h6 h7 h8           PCs: Library, CS Dept, Admin, Hostel
```

* This three-layer shape (access → distribution → core) is how real campuses are usually wired.
* **Every box has two cables going up** (e.g. `a1` connects to both `d1` and `d2`). So between any PC and
  the data centre there are **several possible paths**. That gives the controller real choices to make,
  and a way around any single broken cable.
* The cables have speed limits on purpose: the access uplinks are the slowest (20 Mbps). That way, big
  transfers really do fill them up, and the difference between a good and a bad routing choice becomes
  visible.
* All computers are in one address range, `10.0.0.x`.

## 5. How the controller learns the map

1. **Boxes say hello.** When Mininet starts, every box connects to the controller and introduces itself
   with its ID number, the **DPID** (e.g. `c1` is DPID 1, `a1` is DPID 21). The controller then writes one
   starting rule into each box: *"if no other rule matches a packet, send it to me and ask."* This is the
   **table-miss** rule.
2. **Postcards between boxes (LLDP).** The controller asks each box to send a small "postcard" out of
   every port saying *"I am c1, port 3"*. When `d1` receives it, `d1` passes it up to the controller,
   which now knows that *c1 port 3 is cabled to d1 port 1*. After a few seconds it knows every cable. On
   the dashboard, a link's lights turn **green** once it has been discovered this way.
3. **Computers are spotted when they speak.** A PC is unknown until it sends its first packet. The box it
   is plugged into doesn't know what to do with that packet, so it forwards it to the controller. The
   controller notes *"10.0.0.1 is on a1, port 3"*. On the dashboard, faded PCs become solid at this moment.

## 6. What happens when H1 pings the web server

A **ping** sends a tiny "are you there?" packet and waits for the reply. This is the clearest way to see
the controller at work: in the dashboard, switch to **Simulation**, start a ping, and step through it.

**Step 0: "Who is 10.0.0.101?" (ARP).** Before sending anything, H1 needs the server's MAC address, so it
shouts a question to everyone: *"who has 10.0.0.101?"* Shouting on a network with loops (and ours has
many) is dangerous: the question can circle forever and flood everything (a **broadcast storm**). So the
controller catches the question and **answers it itself** from what it has learned. This is called
**proxy ARP**. You see one amber envelope go up and one teal envelope come back. If the controller hasn't
met the server yet, it passes the question only to the ports where PCs and servers are plugged in, never
between boxes, so it can't loop.

Then the ping itself:

| # | Message (envelope colour) | What happens |
|---|---|---|
| 1 | **Packet-In** (amber), `a1` → controller | `a1` gets the ping from H1, finds no rule for it, and asks the controller: *"what do I do with this?"* |
| 2 | **Path decision** (purple glow on the map) | The controller works out the route using the current policy (section 7), e.g. `a1 → d2 → c2 → dc` |
| 3 | **Flow-Mod** (purple), controller → `dc`, `c2`, `d2`, `a1` | It writes one rule into each box on the path: *"pings from 10.0.0.1 to 10.0.0.101 → send out of port N"*. **It starts at the far end (`dc`) and works back to `a1`**, so the packet can never reach a box that doesn't have its rule yet |
| 4 | **Packet-Out** (teal), controller → `a1` | It hands the original ping back to `a1` and says *"now send it on"* |
| 5 | (blue envelopes on the links: quick traffic; orange: big transfers) | Every following ping packet goes straight through the boxes using the rules. **The controller is no longer involved**, which is why the network stays fast |

The server's reply is a separate conversation (server → H1), so it goes through the same steps
starting at `dc`.

Rules clean themselves up: a rule nobody has used for **10 seconds** is deleted by the box. The box then
tells the controller with a **Flow-Removed** message, and the controller forgets that conversation.

## 7. Choosing a path: the two policies

The header of the dashboard has a switch between two **policies** (ways of choosing paths).

### Shortest (the baseline)

Take the path with the **fewest boxes**. If several are equally short, always take the same one. This is
how a simple, old-fashioned network behaves. It is like a map app that ignores traffic: **everybody is
sent down the same road**, even while the parallel road is empty. In our campus, all Library traffic
ends up on the same cable, which fills up, and every ping gets slow.

### Load-aware (our improvement)

Like a map app with **live traffic**. First, the controller sorts each conversation into one of two
**traffic classes**:

* **Interactive**: small and impatient, e.g. ping, web pages, SSH, DNS (in fact anything that isn't
  bulk). It needs to be **quick**, not big.
  It gets the path with the **least delay and congestion**, and it is steered **away from cables that are
  carrying big transfers**, because those cables have long queues. Think: an ambulance taking the quiet
  back road.
* **Bulk**: big and patient, e.g. large file transfers (iperf3 on ports 5201–5299, FTP, rsync). It
  needs **volume**, not speed of reply. It gets the **widest** path: the one where it can expect the most
  free bandwidth. Think: lorries sent onto the empty motorway instead of all queuing on one.

Two extras keep things good over time:

* **Rebalancing:** every 5 seconds, if a big transfer could get a clearly wider path (at least 30%
  more), it is moved there. Only one is moved at a time, and a moved transfer isn't moved back and forth.
* **Protection:** if a big transfer arrives on a cable that a quick conversation is using, the quick
  conversation is moved somewhere calmer.

**How does it know how busy each cable is?** Every second the controller asks every box *"how many bytes
have gone through each of your ports?"* (Port-Stats) and *"how many bytes has each rule matched?"*
(Flow-Stats). The difference since the last answer gives the speed in Mbps. On the dashboard, cable
colour shows this load: green under 50%, amber 50–80%, red above 80%.

## 8. When a cable breaks

1. The boxes at both ends notice immediately and tell the controller with a **Port-Status** message
   (red envelope): *"my port 2 just went down."*
2. The controller marks the cable as broken and lists every conversation whose path used it.
3. For each one it picks a new path with the current policy and writes the new rules, again starting from
   the far end.
4. Only **2 seconds later** does it delete the old rules on the dead path. This is **make-before-break**:
   build the detour first, then close the road, so packets already on their way still arrive.

In our measurements on real Mininet, step 1 to step 3 took **about 20–30 milliseconds**. The controller
doesn't wait for the slow "postcard" check (LLDP) to notice the cable is gone; that only serves as a
backup. On the dashboard, the cable turns red and dashed with a ✕, and the **Events** card shows
something like *"a1-d1 down · 2 rerouted · 5.3 ms"*. When the cable is fixed, the controller sees it come back and
can use it again.

## 9. A short tour of the dashboard

* **Monitor** shows the live network. Purple **controller** at the top; dotted lines to every box; lights
  at the ends of every cable (green up, amber up but nothing found behind it yet, red down); port names
  like `eth2`; flowing envelopes for traffic.
* **Realtime**: messages are animated as they happen. The *Controller ⇄ devices* card lists the latest.
* **Simulation**: like Packet Tracer's simulation mode. Messages are collected in an **event list**. You
  step through them one by one; for each, the panel explains in plain words what it is, what is inside,
  and which message caused it.
* **Click any device** for its window: a switch's ports, its flow table (every rule the controller
  wrote), the messages it exchanged with the controller, and a small command line. A PC has a **Command
  Prompt** where `ping srv_web` and `iperf srv_bulk 10` run real tests.
* **Toolbar:** cut a cable, start a ping, start a big transfer.
* **Build** mode: draw your own network (boxes, PCs, cables, speeds) and deploy it. The controller
  discovers it from scratch, just as it did the campus.

Envelope colours: **amber** Packet-In (box asks), **purple** Flow-Mod (controller writes a rule), **teal**
Packet-Out (controller sends a packet), **red** Port-Status (a port changed), **green** LLDP (map
postcards), **grey** statistics. The **Key** button (bottom left) shows them all.

## 10. What the experiments showed

The assignment asked us to compare the two policies and measure recovery from a broken cable. These
numbers come from real Mininet runs (Nov 2026, 3 repeats each; details in `results/summary.md`):

| What we measured | Shortest | Load-aware | In plain words |
|---|---|---|---|
| Total speed of 3 big transfers at once | 40.2 Mbps | **57.0 Mbps** | spreading them out gave about 40% more |
| Ping time while big transfers run (average) | 132 ms | **21 ms** | quick traffic stays quick |
| Ping time from the **same building** as a big transfer | 164 ms | **10.4 ms** | as fast as an idle network (10.8 ms) |
| Broken cable: noticed → new rules installed | 22–30 ms | 20–21 ms | both fast, since detection is the same |
| Broken cable: data lost (UDP stream) | 56 ms gap, 0.28% | 36 ms gap, 0.18% | a blink, then traffic flows again |

## Glossary

| Word | Meaning |
|---|---|
| **ARP** | "Who has IP address X?" question that finds a computer's MAC address |
| **Bandwidth / Mbps** | how much data a cable can carry per second (megabits per second) |
| **Bulk traffic** | large transfers where volume matters more than reply speed |
| **Control plane / data plane** | the decision-maker (controller) / the packet movers (switches) |
| **Controller** | the program that decides for the whole network; ours is `controller/campus_router.py` |
| **Cookie** | a number stamped on each rule so the controller can find and delete it later (we use the flow's number) |
| **DPID** | datapath ID: a switch's ID number in OpenFlow |
| **Flow** | one conversation, e.g. "TCP from h1 port 40001 to srv_bulk port 5201" |
| **Flow rule / flow table** | a rule "packets matching X → do Y" / the list of rules inside a switch |
| **Flow-Mod** | controller → switch: add or delete a rule |
| **Host** | a PC or server |
| **ICMP / ping** | the "are you there?" message and the tool that sends it |
| **Idle timeout** | a rule deletes itself after this many seconds without traffic (10 s here) |
| **Interactive traffic** | small, time-sensitive traffic: ping, web, SSH, DNS |
| **iperf3** | a tool that sends as much data as possible to measure speed |
| **Latency / RTT** | delay; round-trip time is the time for a ping to go there and back |
| **LLDP** | small "I am box X, port Y" messages used to discover cables |
| **Load-aware** | our policy that looks at live traffic when choosing paths |
| **Make-before-break** | install the new path before removing the old one |
| **Mininet** | software that builds a virtual network inside one computer |
| **OpenFlow** | the standard language between an SDN controller and switches |
| **Open vSwitch (OVS)** | the software switch used by Mininet |
| **os-ken / Ryu** | the Python toolkit our controller is built on |
| **Packet** | a small piece of data with source and destination addresses |
| **Packet-In / Packet-Out** | switch → controller "what do I do with this?" / controller → switch "send this out" |
| **Packet loss** | packets that never arrive |
| **Policy** | the rule for choosing paths: Shortest or Load-aware |
| **Port / eth** | a socket on a box where a cable plugs in; `eth2` is port 2 |
| **Port-Status** | switch → controller "a port went up or down" |
| **Proxy ARP** | the controller answers ARP questions itself, so they never flood the network |
| **SDN** | software-defined networking: one central program controls all switches |
| **TCP / UDP** | the two common ways to send data: TCP checks that everything arrived; UDP just sends |
| **Throughput** | how much data actually gets through per second |
| **Topology** | the map: which boxes exist and how they are cabled |

## Where things are in the code

| If you want to see… | Look in |
|---|---|
| how the controller reacts to messages (Packet-In, Port-Status, new switches) | `controller/campus_router.py` |
| how paths are chosen (Shortest, Load-aware, interactive vs bulk) | `controller/policies.py` |
| the controller's map of boxes and cables | `controller/topo_graph.py` |
| how load is measured | `controller/monitor.py` |
| the record of every OpenFlow message (for the envelopes) | `controller/oflog.py` |
| the dashboard's web addresses (`/api/...`) | `controller/rest_api.py` |
| the dashboard itself | `dashboard/` |
| the campus layout | `topology/topologies/campus.json` |
| the helper that runs Mininet | `topology/lab.py` |
| the experiments and the charts | `experiments/`, results in `results/` |
| tests that run the controller against a simulated network (no Mininet needed) | `tests/sim_campus.py` |

More technical detail is in [README.md](README.md). The full project history and status are in
[docs/HANDOFF.md](docs/HANDOFF.md).
