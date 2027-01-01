#!/usr/bin/env python3
"""esp32-doctor - host-side checks for the two walls every ESP32 user hits.

Wall 1: "my board will not upload."      esptool cannot talk to the ROM bootloader.
Wall 2: "the board runs, but ROS 2 sees no topic."   the micro-ROS side is wrong.

Almost every case of either is a host-side problem: a port that is not there, a
port that another process holds, a toolchain version that does not match, an
agent that is not running, or a network band the ESP32 radio cannot use. This
script checks those in the order that finds the real cause fastest.

It only reads state. It does not change anything on your machine, does not need
a board to be connected, and does not use the network.

Python 3.8+, standard library only.

    python3 doctor.py            # human-readable report
    python3 doctor.py --json     # machine-readable report
    python3 doctor.py --port /dev/ttyACM0 --board-ip 192.168.1.42

Exit status: 0 nothing failed, 1 at least one check failed, 2 bad usage.
"""

from __future__ import annotations

import argparse
import glob as globmod
import json
import os
import platform as platformmod
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field

VERSION = "0.1.0"

PASS = "PASS"
FAIL = "FAIL"
WARN = "WARN"
SKIP = "SKIP"

SERIAL_GLOBS = (
    "/dev/ttyUSB*",
    "/dev/ttyACM*",
    "/dev/cu.usbserial*",
    "/dev/cu.wchusbserial*",
    "/dev/cu.SLAB*",
    "/dev/cu.usbmodem*",
)

BRTTY_RULES = (
    "/usr/lib/udev/rules.d/85-brltty.rules",
    "/lib/udev/rules.d/85-brltty.rules",
    "/usr/lib/udev/rules.d/90-brltty-device.rules",
)

ARDUINO15_CORES = "~/.arduino15/packages/esp32/hardware/esp32/*"
ARDUINO_LIB = "~/Arduino/libraries/micro_ros_arduino/library.properties"

AGENT_DOCKER_RUN = (
    "docker run -it --rm -v /dev:/dev -v /dev/shm:/dev/shm --privileged "
    "--net=host microros/micro-ros-agent:$ROS_DISTRO udp4 --port 8888 -v6"
)


# --------------------------------------------------------------------------- #
# Result
# --------------------------------------------------------------------------- #


@dataclass
class Result:
    """One line of the report."""

    check: str
    status: str
    detail: str
    fix: str = ""
    evidence: str = ""

    def as_dict(self):
        out = {"check": self.check, "status": self.status, "detail": self.detail}
        if self.fix:
            out["fix"] = self.fix
        if self.evidence:
            out["evidence"] = self.evidence
        return out


def ok(check, detail, evidence=""):
    return Result(check, PASS, detail, "", evidence)


def bad(check, detail, fix, evidence=""):
    return Result(check, FAIL, detail, fix, evidence)


def warn(check, detail, fix="", evidence=""):
    return Result(check, WARN, detail, fix, evidence)


def skip(check, detail, evidence=""):
    return Result(check, SKIP, detail, "", evidence)


# --------------------------------------------------------------------------- #
# Host: every read the checks do goes through here, so tests can fake it.
# --------------------------------------------------------------------------- #


class Host:
    """The machine doctor.py inspects.

    Tests subclass this and override run/read/exists/glob/listdir/readlink to
    feed fixed output, which is how the check logic is tested without a board.
    """

    def __init__(self, root="/", platform_name=None):
        self.root = root
        self.platform_name = platform_name or platformmod.system()

    # -- paths ------------------------------------------------------------- #

    def path(self, p):
        p = os.path.expanduser(p)
        if self.root == "/":
            return p
        return os.path.join(self.root, p.lstrip("/"))

    def exists(self, p):
        try:
            return os.path.exists(self.path(p))
        except OSError:
            return False

    def access(self, p, mode):
        try:
            return os.access(self.path(p), mode)
        except OSError:
            return False

    def glob(self, pattern):
        try:
            return sorted(globmod.glob(self.path(pattern)))
        except OSError:
            return []

    def listdir(self, p):
        try:
            return sorted(os.listdir(self.path(p)))
        except OSError:
            return []

    def read(self, p, limit=8000):
        try:
            with open(self.path(p), "r", errors="replace") as fh:
                return fh.read(limit)
        except (OSError, ValueError):
            return ""

    def readlink(self, p):
        try:
            return os.readlink(self.path(p))
        except OSError:
            return ""

    def getenv(self, name, default=""):
        return os.environ.get(name, default)

    # -- commands ---------------------------------------------------------- #

    def which(self, name):
        return shutil.which(name)

    def run(self, args, timeout=8):
        """Run a command. Never raises. Returns (returncode, combined output)."""
        if isinstance(args, str):
            args = shlex.split(args)
        if not args:
            return 127, ""
        if not self.which(args[0]):
            return 127, ""
        try:
            proc = subprocess.run(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout,
            )
        except (OSError, subprocess.SubprocessError, ValueError):
            return 1, ""
        try:
            text = proc.stdout.decode("utf-8", "replace")
        except AttributeError:  # pragma: no cover - stdout was already text
            text = str(proc.stdout or "")
        return proc.returncode, text


@dataclass
class Context:
    """State shared between checks."""

    host: Host
    port: str = ""
    board_ip: str = ""
    ports: list = field(default_factory=list)
    ros_distro: str = ""
    data: dict = field(default_factory=dict)

    def known_ports(self):
        """Ports found by enumeration, or the one the user named with --port."""
        if self.ports:
            return self.ports
        return [self.port] if self.port else []

    def distro(self):
        """The ROS 2 distro, resolved once and remembered."""
        if not self.ros_distro:
            self.ros_distro = resolve_ros_distro(self.host)
        return self.ros_distro


# --------------------------------------------------------------------------- #
# Checks
# --------------------------------------------------------------------------- #


def check_host_info(ctx):
    h = ctx.host
    detail = "%s %s, Python %s" % (
        h.platform_name,
        platformmod.release(),
        platformmod.python_version(),
    )
    return [ok("host", detail)]


def _serial_ports(ctx):
    h = ctx.host
    ports = []
    if h.platform_name == "Windows":
        _, out = h.run(["powershell", "-NoProfile", "-Command",
                        "[System.IO.Ports.SerialPort]::GetPortNames()"], timeout=20)
        for line in out.splitlines():
            line = line.strip()
            if line.upper().startswith("COM"):
                ports.append(line)
    else:
        for pattern in SERIAL_GLOBS:
            for p in h.glob(pattern):
                ports.append(p)
    return ports


def check_serial_devices(ctx):
    ports = _serial_ports(ctx)
    ctx.ports = ports
    if not ports:
        return [bad(
            "serial-device",
            "no serial device found at all",
            "Plug the board in and list the ports again (ls /dev/ttyUSB* /dev/ttyACM*).\n"
            "If nothing appears, it is the cable or the USB-serial driver, not the code:\n"
            "  - many USB cables are charge-only; try a cable you have used for data\n"
            "  - Windows: check Device Manager for an unknown device (CH340 / CP210x driver)\n"
            "  - Linux: dmesg | tail -20 after plugging in, look for ch341 or cp210x",
        )]
    ctx.port = ctx.port or ports[0]
    detail = "%d port(s): %s" % (len(ports), ", ".join(ports))
    if ctx.port not in ports:
        return [warn("serial-device", detail,
                     "the port you asked for (%s) is not in the list" % ctx.port)]
    return [ok("serial-device", detail)]


def check_port_permissions(ctx):
    h = ctx.host
    if h.platform_name != "Linux":
        return [skip("port-permissions", "not a Linux host, group check does not apply")]
    if not ctx.known_ports():
        return [skip("port-permissions", "no serial device to check")]
    port = ctx.port or ctx.known_ports()[0]

    _, groups = h.run(["id", "-nG"])
    groups = groups.split()
    wanted = "uucp" if "uucp" in groups and "dialout" not in groups else "dialout"
    writable = h.access(port, os.R_OK | os.W_OK)

    if wanted in groups and writable:
        return [ok("port-permissions", "user is in %s, %s is writable" % (wanted, port))]
    if wanted not in groups:
        return [bad(
            "port-permissions",
            "user %s is not in the %s group" % (h.getenv("USER", "?"), wanted),
            "sudo usermod -aG %s $USER   # then log out and back in (a new shell is not enough)"
            % wanted,
            evidence="groups: " + " ".join(groups),
        )]
    return [bad(
        "port-permissions",
        "%s is not writable even though the user is in %s" % (port, wanted),
        "ls -l %s   # check the device node's owner and mode; a udev rule may be overriding it"
        % port,
    )]


def check_brltty(ctx):
    h = ctx.host
    if h.platform_name != "Linux":
        return [skip("brltty", "Linux only")]
    rules = [p for p in BRTTY_RULES if h.exists(p)]
    if not rules:
        return [ok("brltty", "no brltty udev rule installed")]
    _, state = h.run(["systemctl", "is-active", "brltty"])
    state = state.strip()
    if state == "active":
        return [bad(
            "brltty",
            "brltty is running and its udev rule claims CH340/CP210x adapters",
            "sudo systemctl stop brltty && sudo systemctl disable brltty\n"
            "or, if you do not use a braille display, sudo apt remove brltty\n"
            "The symptom is a port that appears for a second and then disappears.",
            evidence=rules[0],
        )]
    return [warn(
        "brltty",
        "brltty udev rule is installed (service %s); it can claim the adapter" % (state or "unknown"),
        "If the port disappears right after plugging in: sudo systemctl disable brltty",
        evidence=rules[0],
    )]


def check_modemmanager(ctx):
    h = ctx.host
    if h.platform_name != "Linux":
        return [skip("modemmanager", "Linux only")]
    if not h.which("systemctl"):
        return [skip("modemmanager", "systemctl not available")]
    _, state = h.run(["systemctl", "is-active", "ModemManager"])
    state = state.strip()
    acm = [p for p in ctx.known_ports() if "ttyACM" in p]
    if state == "active" and acm:
        return [warn(
            "modemmanager",
            "ModemManager is active and %s is a ttyACM device it may probe" % acm[0],
            "Wait 2-3 seconds after plugging in and upload again, or\n"
            "sudo systemctl stop ModemManager   # temporary, comes back on reboot",
        )]
    if state == "active":
        return [ok("modemmanager", "active, but no ttyACM device for it to probe")]
    return [ok("modemmanager", "not active")]


def _driver_for(ctx, port):
    """Return the kernel driver name bound to a tty device, or ''."""
    h = ctx.host
    link = h.readlink("/sys/class/tty/%s/device/driver" % os.path.basename(port))
    return os.path.basename(link) if link else ""


def check_usb_serial_driver(ctx):
    h = ctx.host
    if not ctx.known_ports():
        return [skip("usb-serial-driver", "no serial device to inspect")]
    if h.platform_name == "Windows":
        return [skip("usb-serial-driver",
                     "Windows: the driver shows up in Device Manager, not here")]
    if h.platform_name == "Darwin":
        return [skip("usb-serial-driver", "macOS: no /sys, check the device name instead")]

    drivers = {p: _driver_for(ctx, p) for p in ctx.known_ports()}
    known = {"ch341-uart", "cp210x", "ftdi_sio", "ch343", "cp2105", "cp2108"}
    bound = [d for d in drivers.values() if d]
    if not bound:
        return [bad(
            "usb-serial-driver",
            "a port exists but no usb-serial driver is bound to it",
            "sudo modprobe ch341    # CH340 boards\n"
            "sudo modprobe cp210x   # CP2102 boards\n"
            "dmesg | tail -20       # shows which chip the kernel saw",
        )]
    unknown = [p for p, d in drivers.items() if d and d not in known]
    detail = ", ".join("%s->%s" % (os.path.basename(p), d) for p, d in drivers.items() if d)
    if unknown:
        return [warn("usb-serial-driver", detail,
                     "unrecognised driver for %s; check the board's USB chip" % unknown[0])]
    return [ok("usb-serial-driver", detail)]


def _processes_holding(ctx, port):
    """(pid, cmdline) for every process that has `port` open. Linux only."""
    h = ctx.host
    hits = []
    target = port
    for pid in h.listdir("/proc"):
        if not pid.isdigit():
            continue
        fd_dir = "/proc/%s/fd" % pid
        for fd in h.listdir(fd_dir):
            if h.readlink("%s/%s" % (fd_dir, fd)) != target:
                continue
            cmd = h.read("/proc/%s/cmdline" % pid, 300).replace("\x00", " ").strip()
            hits.append((pid, cmd or "?"))
            break
    return hits


def check_port_in_use(ctx):
    h = ctx.host
    if not ctx.known_ports():
        return [skip("port-in-use", "no serial device to check")]
    if h.platform_name != "Linux":
        return [skip("port-in-use", "process scan is Linux only")]
    port = ctx.port or ctx.known_ports()[0]

    holders = _processes_holding(ctx, port)
    if holders:
        pid, cmd = holders[0]
        return [bad(
            "port-in-use",
            "%s is held by pid %s (%s)" % (port, pid, cmd[:90]),
            "Close that program (a serial monitor, a second IDE window, screen/minicom, "
            "or a browser tab using Web Serial).\n"
            "If you cannot find it: kill %s" % pid,
        )]
    return [ok("port-in-use", "nothing else has %s open" % port)]


def check_arduino_core(ctx):
    h = ctx.host
    versions = []

    if h.which("arduino-cli"):
        _, out = h.run(["arduino-cli", "core", "list"])
        for line in out.splitlines():
            if line.startswith("esp32:esp32"):
                parts = line.split()
                if len(parts) >= 2:
                    versions.append(parts[1])

    for d in h.glob(ARDUINO15_CORES):
        name = os.path.basename(d.rstrip("/"))
        if name and name not in versions:
            versions.append(name)

    if not versions:
        return [bad(
            "arduino-esp32-core",
            "no arduino-esp32 core found (neither arduino-cli nor ~/.arduino15)",
            "Arduino IDE: Boards Manager -> search esp32 -> install 'esp32 by Espressif Systems'\n"
            "arduino-cli:  arduino-cli core install esp32:esp32@2.0.17\n"
            "Use 2.0.x if you build micro-ROS: the 3.x core breaks the micro_ros_arduino library.",
        )]

    ctx.data["core_versions"] = versions
    three = [v for v in versions if v.startswith("3.")]
    two = [v for v in versions if v.startswith("2.")]
    if two:
        return [ok("arduino-esp32-core", "installed: " + ", ".join(versions))]
    return [warn(
        "arduino-esp32-core",
        "only core %s is installed (no 2.0.x)" % ", ".join(three),
        "Micro-ROS does not build against the 3.x core. Install 2.0.17 alongside it:\n"
        "  arduino-cli core install esp32:esp32@2.0.17\n"
        "  (IDE: Boards Manager -> esp32 -> select version 2.0.17)",
        evidence="https://github.com/espressif/arduino-esp32/issues/9802",
    )]


def resolve_ros_distro(host):
    """ROS_DISTRO from the environment, else the first install under /opt/ros."""
    distro = host.getenv("ROS_DISTRO").strip()
    if distro:
        return distro
    installs = [os.path.basename(d.rstrip("/")) for d in host.glob("/opt/ros/*")]
    return installs[0] if installs else ""


def check_ros2(ctx):
    h = ctx.host
    distro = h.getenv("ROS_DISTRO")
    installs = [os.path.basename(d.rstrip("/")) for d in h.glob("/opt/ros/*")]
    if distro:
        ctx.ros_distro = distro
        if distro not in installs:
            installs.append(distro)
    elif installs:
        ctx.ros_distro = installs[0]

    if not installs:
        return [skip("ros2", "no ROS 2 installation found (skip if you only upload sketches)")]

    detail = "distro %s" % (ctx.ros_distro or "unknown")
    if not h.which("ros2"):
        return [warn(
            "ros2",
            detail + ", but the ros2 command is not on PATH in this shell",
            "source /opt/ros/%s/setup.bash" % (ctx.ros_distro or "<distro>"),
            evidence="installs: " + ", ".join(installs),
        )]
    _, out = h.run(["ros2", "--help"])
    if "ros2" not in out.lower() and "usage" not in out.lower():
        return [warn("ros2", detail + ", ros2 command exists but did not answer",
                     "source /opt/ros/%s/setup.bash" % (ctx.ros_distro or "<distro>"))]
    return [ok("ros2", detail + ", ros2 command available")]


def check_micro_ros_library(ctx):
    h = ctx.host
    distro = ctx.distro()
    props = h.read(ARDUINO_LIB, 4000)
    if not props:
        if not distro:
            return [skip("micro_ros_arduino", "library not installed and no ROS 2 distro to match")]
        return [bad(
            "micro_ros_arduino",
            "library not installed (~/Arduino/libraries/micro_ros_arduino)",
            "Download the release ZIP that matches ROS 2 %s from\n"
            "  https://github.com/micro-ROS/micro_ros_arduino/releases\n"
            "then Sketch -> Include Library -> Add .ZIP Library in the Arduino IDE." % distro,
        )]

    version = ""
    for line in props.splitlines():
        if line.strip().startswith("version="):
            version = line.split("=", 1)[1].strip()
            break

    ctx.data["micro_ros_version"] = version
    if not version:
        return [warn("micro_ros_arduino", "library installed but its version is unreadable",
                     "Reinstall the library from the releases page for your distro.")]

    suffix = ""
    if "-" in version:
        suffix = version.rsplit("-", 1)[1]
    if not distro:
        return [ok("micro_ros_arduino", "installed version %s" % version)]
    if suffix and suffix.lower() != distro.lower():
        return [bad(
            "micro_ros_arduino",
            "library %s was built for '%s', this machine runs '%s'"
            % (version, suffix, distro),
            "Install the release whose suffix is -%s; a mismatched pair compiles and then "
            "never connects." % distro,
            evidence="https://github.com/micro-ROS/micro_ros_arduino/releases",
        )]
    return [ok("micro_ros_arduino", "%s matches %s" % (version, distro))]


def check_micro_ros_agent(ctx):
    h = ctx.host
    if not ctx.distro():
        return [skip("micro-ros-agent", "no ROS 2 distro, nothing to bridge")]

    _, docker_ps = h.run(["docker", "ps", "--format", "{{.Image}} {{.Names}}"])
    running = [line for line in docker_ps.splitlines() if "micro-ros-agent" in line or "micro_ros_agent" in line]
    if running:
        return [ok("micro-ros-agent", "container running: " + running[0].strip())]

    for pid in h.listdir("/proc"):
        if not pid.isdigit():
            continue
        cmd = h.read("/proc/%s/cmdline" % pid, 400).replace("\x00", " ")
        if "micro_ros_agent" in cmd or "micro-ros-agent" in cmd:
            return [ok("micro-ros-agent", "process running: " + cmd.strip()[:90])]

    fix = (
        "The agent is not an apt package for Humble/Jazzy. Run it in Docker:\n"
        "  %s\n"
        "or build it with micro_ros_setup and run ros2 run micro_ros_agent micro_ros_agent"
        % AGENT_DOCKER_RUN
    )
    if not h.which("docker"):
        fix = "docker is not installed either. Install docker, then:\n  " + AGENT_DOCKER_RUN
    return [bad("micro-ros-agent", "no micro-ROS agent is running", fix)]


def check_wifi_band(ctx):
    h = ctx.host
    if h.platform_name == "Windows":
        return [skip("wifi-band", "Windows: check the band in Settings -> Network -> Wi-Fi")]
    if not h.which("iwgetid") and not h.which("nmcli"):
        return [skip("wifi-band", "no iwgetid or nmcli to read the Wi-Fi band")]

    freq = 0
    _, out = h.run(["iwgetid", "--freq"])
    for token in out.replace(":", " ").split():
        if token.isdigit():
            freq = int(token)
            break
    if not freq:
        _, out = h.run(["nmcli", "-t", "-f", "ACTIVE,FREQ", "device", "wifi"])
        for line in out.splitlines():
            if line.lower().startswith("yes"):
                for token in line.replace(":", " ").split():
                    if token.isdigit():
                        freq = int(token)
                        break
    if not freq:
        return [skip("wifi-band", "no active Wi-Fi connection found on this host")]

    if 2400 <= freq <= 2500:
        return [ok("wifi-band", "host is on 2.4 GHz (%d MHz), the band the ESP32 can use" % freq)]
    if freq > 2500:
        return [bad(
            "wifi-band",
            "host is on %d MHz (5 GHz); the ESP32 radio is 2.4 GHz only" % freq,
            "Join a 2.4 GHz SSID on the host too, or use a phone hotspot set to 2.4 GHz.\n"
            "With UDP transport the board and the agent must be on the same reachable network.",
        )]
    return [warn("wifi-band", "unusual frequency %d MHz" % freq)]


def check_agent_udp_port(ctx):
    h = ctx.host
    if not ctx.distro():
        return [skip("udp-8888", "no ROS 2 distro, UDP transport not in use")]
    if h.platform_name == "Windows":
        return [skip("udp-8888", "Windows: netstat -an | findstr 8888")]

    listening = False
    if h.which("ss"):
        _, out = h.run(["ss", "-lun"])
        listening = ":8888" in out
    if not listening:
        udp = h.read("/proc/net/udp", 20000)
        listening = ":22B8" in udp.upper()

    if listening:
        return [ok("udp-8888", "something is listening on UDP 8888")]
    return [bad(
        "udp-8888",
        "nothing is listening on UDP 8888",
        "Start the agent with the UDP transport:\n  " + AGENT_DOCKER_RUN + "\n"
        "and make sure the sketch uses the host's LAN IP, not 127.0.0.1.",
    )]


def check_board_reachable(ctx):
    h = ctx.host
    if not ctx.board_ip:
        return [skip("board-reachable", "pass --board-ip <address> to check the board over the network")]
    if not h.which("ping"):
        return [skip("board-reachable", "ping is not available")]
    _, out = h.run(["ping", "-c", "1", "-W", "1", ctx.board_ip], timeout=6)
    if " 0% packet loss" in out or " 0.0% packet loss" in out:
        return [ok("board-reachable", "%s answers ping" % ctx.board_ip)]
    return [warn(
        "board-reachable",
        "%s did not answer ping" % ctx.board_ip,
        "The board may still be booting, or the host and the board are on different "
        "subnets (a phone hotspot does this). Check the IP printed on the serial monitor.",
    )]


CHECKS = (
    ("host", check_host_info),
    ("serial-device", check_serial_devices),
    ("port-permissions", check_port_permissions),
    ("brltty", check_brltty),
    ("modemmanager", check_modemmanager),
    ("usb-serial-driver", check_usb_serial_driver),
    ("port-in-use", check_port_in_use),
    ("arduino-esp32-core", check_arduino_core),
    ("ros2", check_ros2),
    ("micro_ros_arduino", check_micro_ros_library),
    ("micro-ros-agent", check_micro_ros_agent),
    ("wifi-band", check_wifi_band),
    ("udp-8888", check_agent_udp_port),
    ("board-reachable", check_board_reachable),
)


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #


def run_checks(ctx, only=None):
    results = []
    for name, fn in CHECKS:
        if only and not any(token in name for token in only):
            continue
        try:
            produced = fn(ctx) or []
        except Exception as exc:  # a broken check must not hide the other checks
            produced = [Result(name, FAIL, "the check itself crashed: %s" % exc,
                               "Please report this with the output of --json.")]
        results.extend(produced)
    return results


def summarise(results):
    summary = {PASS: 0, FAIL: 0, WARN: 0, SKIP: 0}
    for r in results:
        summary[r.status] = summary.get(r.status, 0) + 1
    return summary


def build_report(ctx, results):
    return {
        "tool": "esp32-doctor",
        "version": VERSION,
        "platform": ctx.host.platform_name,
        "port": ctx.port,
        "ros_distro": ctx.ros_distro,
        "summary": summarise(results),
        "results": [r.as_dict() for r in results],
    }


COLORS = {PASS: "\033[32m", FAIL: "\033[31m", WARN: "\033[33m", SKIP: "\033[90m"}
RESET = "\033[0m"


def print_report(report, color=True):
    results = report["results"]
    width = max([len(r["check"]) for r in results] + [5])
    for r in results:
        label = r["status"]
        if color:
            label = "%s%s%s" % (COLORS.get(label, ""), label, RESET)
        print("%s  %-*s  %s" % (label, width, r["check"], r["detail"]))
        if r["status"] in (FAIL, WARN) and r.get("fix"):
            for line in r["fix"].splitlines():
                print("      %s" % line)
    s = report["summary"]
    print("")
    print("%d passed, %d failed, %d warnings, %d skipped"
          % (s[PASS], s[FAIL], s[WARN], s[SKIP]))
    if s[FAIL]:
        print("Start with the first FAIL: the checks are ordered by how often they are the real cause.")


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="doctor.py",
        description="Check the host-side causes of ESP32 upload and micro-ROS connection problems.",
    )
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--port", default="", help="serial port to check, e.g. /dev/ttyUSB0")
    parser.add_argument("--board-ip", default="", help="also check the board answers ping")
    parser.add_argument("--only", action="append", default=[],
                        help="run only checks whose name contains this text (repeatable)")
    parser.add_argument("--list-checks", action="store_true", help="print the check names and exit")
    parser.add_argument("--no-color", action="store_true", help="never use colour")
    parser.add_argument("--version", action="version", version="esp32-doctor " + VERSION)
    args = parser.parse_args(argv)

    if args.list_checks:
        for name, _ in CHECKS:
            print(name)
        return 0

    ctx = Context(host=Host(), port=args.port, board_ip=args.board_ip)
    results = run_checks(ctx, only=args.only)
    report = build_report(ctx, results)

    if args.json:
        json.dump(report, sys.stdout, indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
    else:
        color = not args.no_color and sys.stdout.isatty() and not os.environ.get("NO_COLOR")
        print_report(report, color=color)

    return 1 if report["summary"][FAIL] else 0


if __name__ == "__main__":
    sys.exit(main())
