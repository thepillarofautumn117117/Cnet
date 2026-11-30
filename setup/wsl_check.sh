#!/usr/bin/env bash
# Checks whether this Linux (WSL2 in particular) can run the Mininet lab,
# and says which options to use. Safe to run any time:  bash setup/wsl_check.sh
ok=0; warn=0; bad=0
pass() { echo "  [ok]   $*"; ok=$((ok+1)); }
note() { echo "  [warn] $*"; warn=$((warn+1)); }
fail() { echo "  [fail] $*"; bad=$((bad+1)); }
USERSPACE=""

echo "Kernel: $(uname -r)"
if grep -qi microsoft /proc/version; then
    grep -qi "wsl2\|microsoft-standard" /proc/version && pass "WSL2" ||
        fail "WSL1 detected - Mininet needs WSL2:  wsl --set-version <distro> 2  (in PowerShell)"
fi

py=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' && pass "Python $py" ||
    fail "Python $py is too old (needs 3.10+, i.e. Ubuntu 22.04 or newer)"

[ "$(ps -p 1 -o comm=)" = "systemd" ] && pass "systemd running" ||
    note "no systemd: after every WSL restart run  sudo service openvswitch-switch start"

if sudo ovs-vsctl show >/dev/null 2>&1; then
    pass "Open vSwitch is running"
else
    fail "Open vSwitch is not running:  sudo service openvswitch-switch start"
fi

if sudo modprobe openvswitch 2>/dev/null || grep -q openvswitch /proc/modules 2>/dev/null; then
    pass "openvswitch kernel module"
else
    note "no openvswitch kernel module - use userspace switches (--userspace)"
    USERSPACE=" --userspace"
fi

if sudo ip netns add campus-chk 2>/dev/null; then
    sudo ip netns del campus-chk
    pass "network namespaces"
else
    fail "cannot create network namespaces"
fi

sudo modprobe sch_htb 2>/dev/null; sudo modprobe sch_netem 2>/dev/null
if sudo ip link add campus-t0 type veth peer name campus-t1 2>/dev/null; then
    sudo tc qdisc add dev campus-t0 root handle 5: htb default 1 2>/dev/null &&
        pass "tc htb (bandwidth limits)" ||
        fail "tc htb missing - link bandwidth limits won't work (try: wsl --update)"
    sudo tc qdisc add dev campus-t1 root netem delay 1ms 2>/dev/null &&
        pass "tc netem (link delays)" ||
        fail "tc netem missing - link delays won't work (try: wsl --update)"
    sudo ip link del campus-t0 2>/dev/null
else
    fail "cannot create veth pairs"
fi

command -v iperf3 >/dev/null && pass "iperf3" || fail "iperf3 missing:  sudo apt install iperf3"
python3 -c "import mininet.net" 2>/dev/null && pass "mininet (python3)" ||
    fail "mininet missing:  sudo apt install mininet"

echo
echo "$ok ok, $warn warnings, $bad problems"
if [ "$bad" -eq 0 ]; then
    echo "Run:  ./run_controller.sh     and     sudo python3 topology/lab.py$USERSPACE"
    echo "Then open http://localhost:8080/ in the Windows browser."
    [ -n "$USERSPACE" ] && echo "Experiments:  sudo python3 experiments/run_experiment.py$USERSPACE"
fi
exit "$bad"
