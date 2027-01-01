"""Tests for doctor.py's check logic, using faked command output.

The point of these tests is that the decision each check makes is correct for a
given machine state. No ESP32, no ROS 2 and no root are needed, which is also
why CI can run them.

    python3 -m unittest discover -s tests -v
"""

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import doctor  # noqa: E402


class FakeHost(doctor.Host):
    """A Host whose whole world is a few dictionaries."""

    def __init__(
        self,
        files=None,
        dirs=None,
        links=None,
        commands=None,
        platform_name="Linux",
        groups=("user", "dialout"),
        env=None,
        installed=("id",),
        unwritable=(),
    ):
        super().__init__(platform_name=platform_name)
        self.files = files or {}
        self.dirs = dirs or {}
        self.links = links or {}
        self.commands = commands or {}
        self.groups = list(groups)
        self.env = env or {}
        self.installed = set(installed)
        self.unwritable = set(unwritable)
        self.ran = []

    def path(self, p):
        # Host.path expands ~, so the fake world has to as well.
        return os.path.expanduser(p)

    def exists(self, p):
        p = self.path(p)
        return p in self.files or p in self.dirs

    def read(self, p, limit=8000):
        return self.files.get(self.path(p), "")[:limit]

    def readlink(self, p):
        return self.links.get(self.path(p), "")

    def listdir(self, p):
        return self.dirs.get(self.path(p), [])

    def glob(self, pattern):
        return self.dirs.get(pattern, [])

    def access(self, p, mode):
        return self.path(p) not in self.unwritable

    def which(self, name):
        return name in self.installed

    def getenv(self, name, default=""):
        return self.env.get(name, default)

    def run(self, args, timeout=8):
        if isinstance(args, str):
            args = args.split()
        self.ran.append(" ".join(args))
        joined = " ".join(args)
        if joined in self.commands:
            return self.commands[joined]
        return self.commands.get(args[0], (127, ""))


def ctx_for(host, port="", board_ip=""):
    return doctor.Context(host=host, port=port, board_ip=board_ip)


def statuses(results):
    return {r.check: r.status for r in results}


# --------------------------------------------------------------------------- #
# A machine where everything is right, used as the baseline to break.
# --------------------------------------------------------------------------- #


def good_host(**overrides):
    files = {
        "/proc/1/cmdline": "systemd\x00",
        "/proc/net/udp": "  sl  local_address rem_address st\n   0: 00000000:22B8 00000000:0000 07\n",
        os.path.expanduser(doctor.ARDUINO_LIB): "name=micro_ros_arduino\nversion=2.0.8-jazzy\n",
        "/opt/ros/jazzy/setup.bash": "# ros\n",
    }
    dirs = {
        "/dev/ttyUSB*": ["/dev/ttyUSB0"],
        "/dev/ttyACM*": [],
        "/dev/cu.usbserial*": [],
        "/dev/cu.wchusbserial*": [],
        "/dev/cu.SLAB*": [],
        "/dev/cu.usbmodem*": [],
        "/proc": ["1", "self"],
        "/proc/1/fd": ["0", "1", "2"],
        "/opt/ros/*": ["/opt/ros/jazzy"],
        doctor.ARDUINO15_CORES: [],
    }
    commands = {
        "id -nG": (0, "user dialout\n"),
        "systemctl is-active brltty": (3, "inactive\n"),
        "systemctl is-active ModemManager": (3, "inactive\n"),
        "arduino-cli core list": (0, "esp32:esp32 2.0.17\n"),
        "ros2 --help": (0, "usage: ros2 [-h]\n"),
        "docker ps --format {{.Image}} {{.Names}}": (0, "microros/micro-ros-agent:jazzy micro-ros-agent\n"),
        "iwgetid --freq": (0, "wlan0    2437 MHz\n"),
        "ss -lun": (0, "State  Recv-Q  Send-Q  Local Address:Port\nUNCONN 0 0 0.0.0.0:8888 0.0.0.0:*\n"),
    }
    links = {"/sys/class/tty/ttyUSB0/device/driver": "/sys/bus/usb-serial/drivers/ch341-uart"}
    kwargs = dict(
        files=files,
        dirs=dirs,
        commands=commands,
        links=links,
        env={"ROS_DISTRO": "jazzy", "USER": "user"},
        installed=("id", "arduino-cli", "ros2", "docker", "iwgetid", "ss"),
    )
    kwargs.update(overrides)
    return FakeHost(**kwargs)


class TestHappyPath(unittest.TestCase):
    def test_nothing_fails_on_a_good_machine(self):
        ctx = ctx_for(good_host())
        results = doctor.run_checks(ctx)
        self.assertEqual([r for r in results if r.status == doctor.FAIL], [])
        self.assertEqual(ctx.port, "/dev/ttyUSB0")

    def test_report_is_json_serialisable_and_counts_add_up(self):
        ctx = ctx_for(good_host())
        results = doctor.run_checks(ctx)
        report = doctor.build_report(ctx, results)
        text = json.dumps(report)
        self.assertIn("esp32-doctor", text)
        self.assertEqual(sum(report["summary"].values()), len(results))
        for item in report["results"]:
            self.assertIn(item["status"], (doctor.PASS, doctor.FAIL, doctor.WARN, doctor.SKIP))


class TestSerialLayer(unittest.TestCase):
    def test_no_serial_device_is_a_failure_with_cable_hint(self):
        dirs = dict(good_host().dirs)
        for pattern in doctor.SERIAL_GLOBS:
            dirs[pattern] = []
        host = good_host(dirs=dirs)
        results = doctor.check_serial_devices(ctx_for(host))
        self.assertEqual(statuses(results)["serial-device"], doctor.FAIL)
        self.assertIn("charge-only", results[0].fix)

    def test_windows_com_ports_come_from_powershell(self):
        host = FakeHost(
            platform_name="Windows",
            commands={"powershell": (0, "COM3\r\nCOM7\r\n")},
            installed=("powershell",),
        )
        results = doctor.check_serial_devices(ctx_for(host))
        self.assertEqual(results[0].status, doctor.PASS)
        self.assertIn("COM3", results[0].detail)

    def test_missing_dialout_group_fails_with_the_usermod_command(self):
        host = good_host(commands=dict(good_host().commands, **{"id -nG": (0, "user sudo\n")}))
        results = doctor.check_port_permissions(ctx_for(host, port="/dev/ttyUSB0"))
        self.assertEqual(results[0].status, doctor.FAIL)
        self.assertIn("usermod -aG dialout", results[0].fix)

    def test_read_only_device_node_fails_even_in_the_group(self):
        host = good_host(unwritable=("/dev/ttyUSB0",))
        results = doctor.check_port_permissions(ctx_for(host, port="/dev/ttyUSB0"))
        self.assertEqual(results[0].status, doctor.FAIL)
        self.assertIn("not writable", results[0].detail)

    def test_brltty_active_with_udev_rule_fails(self):
        files = dict(good_host().files)
        files["/usr/lib/udev/rules.d/85-brltty.rules"] = 'KERNEL=="ttyUSB[0-9]*", ...'
        host = good_host(
            files=files,
            commands=dict(good_host().commands, **{"systemctl is-active brltty": (0, "active\n")}),
        )
        results = doctor.check_brltty(ctx_for(host))
        self.assertEqual(results[0].status, doctor.FAIL)
        self.assertIn("brltty", results[0].fix)

    def test_brltty_rule_without_the_service_is_only_a_warning(self):
        files = dict(good_host().files)
        files["/usr/lib/udev/rules.d/85-brltty.rules"] = "rule"
        results = doctor.check_brltty(ctx_for(good_host(files=files)))
        self.assertEqual(results[0].status, doctor.WARN)

    def test_port_held_by_another_process_names_the_pid(self):
        dirs = dict(good_host().dirs)
        dirs["/proc"] = ["1", "4242"]
        dirs["/proc/4242/fd"] = ["0", "3"]
        links = dict(good_host().links)
        links["/proc/4242/fd/3"] = "/dev/ttyUSB0"
        files = dict(good_host().files)
        files["/proc/4242/cmdline"] = "screen\x00/dev/ttyUSB0\x00"
        host = good_host(dirs=dirs, links=links, files=files)
        results = doctor.check_port_in_use(ctx_for(host, port="/dev/ttyUSB0"))
        self.assertEqual(results[0].status, doctor.FAIL)
        self.assertIn("4242", results[0].detail)
        self.assertIn("kill 4242", results[0].fix)

    def test_unbound_driver_is_a_failure(self):
        host = good_host(links={})
        results = doctor.check_usb_serial_driver(ctx_for(host, port="/dev/ttyUSB0"))
        self.assertEqual(results[0].status, doctor.FAIL)
        self.assertIn("modprobe", results[0].fix)


class TestToolchain(unittest.TestCase):
    def test_only_core_3x_is_a_warning_about_micro_ros(self):
        host = good_host(commands=dict(good_host().commands, **{"arduino-cli core list": (0, "esp32:esp32 3.0.7\n")}))
        results = doctor.check_arduino_core(ctx_for(host))
        self.assertEqual(results[0].status, doctor.WARN)
        self.assertIn("2.0.17", results[0].fix)

    def test_no_core_at_all_is_a_failure(self):
        host = good_host(commands=dict(good_host().commands, **{"arduino-cli core list": (0, "")}))
        results = doctor.check_arduino_core(ctx_for(host))
        self.assertEqual(results[0].status, doctor.FAIL)

    def test_core_found_in_arduino15_when_arduino_cli_is_absent(self):
        dirs = dict(good_host().dirs)
        dirs[doctor.ARDUINO15_CORES] = [os.path.expanduser("~/.arduino15/packages/esp32/hardware/esp32/2.0.17")]
        host = good_host(dirs=dirs, installed=("id", "ros2", "docker", "iwgetid", "ss"))
        results = doctor.check_arduino_core(ctx_for(host))
        self.assertEqual(results[0].status, doctor.PASS)
        self.assertIn("2.0.17", results[0].detail)

    def test_library_built_for_another_distro_fails(self):
        files = dict(good_host().files)
        files[os.path.expanduser(doctor.ARDUINO_LIB)] = "name=micro_ros_arduino\nversion=2.0.8-humble\n"
        host = good_host(files=files, env={"ROS_DISTRO": "jazzy"})
        results = doctor.check_micro_ros_library(ctx_for(host))
        self.assertEqual(results[0].status, doctor.FAIL)
        self.assertIn("jazzy", results[0].detail)

    def test_missing_library_points_at_the_releases_page(self):
        files = dict(good_host().files)
        files.pop(os.path.expanduser(doctor.ARDUINO_LIB))
        results = doctor.check_micro_ros_library(ctx_for(good_host(files=files)))
        self.assertEqual(results[0].status, doctor.FAIL)
        self.assertIn("releases", results[0].fix)

    def test_ros2_installed_but_not_sourced_is_a_warning(self):
        host = good_host(installed=("id", "arduino-cli", "docker", "iwgetid", "ss"), env={"ROS_DISTRO": "jazzy"})
        results = doctor.check_ros2(ctx_for(host))
        self.assertEqual(results[0].status, doctor.WARN)
        self.assertIn("source /opt/ros/jazzy/setup.bash", results[0].fix)


class TestAgentAndNetwork(unittest.TestCase):
    def test_agent_not_running_gives_the_docker_command(self):
        host = good_host(
            commands=dict(good_host().commands, **{"docker ps --format {{.Image}} {{.Names}}": (0, "")}),
            env={"ROS_DISTRO": "jazzy"},
        )
        results = doctor.check_micro_ros_agent(ctx_for(host))
        self.assertEqual(results[0].status, doctor.FAIL)
        self.assertIn("microros/micro-ros-agent", results[0].fix)

    def test_agent_detected_from_the_process_table(self):
        dirs = dict(good_host().dirs)
        dirs["/proc"] = ["1", "900"]
        files = dict(good_host().files)
        files["/proc/900/cmdline"] = "python3\x00/opt/ros/jazzy/lib/micro_ros_agent/micro_ros_agent\x00udp4\x00"
        host = good_host(
            dirs=dirs,
            files=files,
            commands=dict(good_host().commands, **{"docker ps --format {{.Image}} {{.Names}}": (0, "")}),
            env={"ROS_DISTRO": "jazzy"},
        )
        results = doctor.check_micro_ros_agent(ctx_for(host))
        self.assertEqual(results[0].status, doctor.PASS)

    def test_five_ghz_host_fails_the_band_check(self):
        host = good_host(commands=dict(good_host().commands, **{"iwgetid --freq": (0, "wlan0    5180 MHz\n")}))
        results = doctor.check_wifi_band(ctx_for(host))
        self.assertEqual(results[0].status, doctor.FAIL)
        self.assertIn("2.4 GHz", results[0].fix)

    def test_nothing_listening_on_8888_fails(self):
        host = good_host(
            commands=dict(good_host().commands, **{"ss -lun": (0, "State Recv-Q Send-Q\n")}),
            files={"proc_net_udp": ""},
            env={"ROS_DISTRO": "jazzy"},
        )
        host.files = {"/proc/net/udp": ""}
        results = doctor.check_agent_udp_port(ctx_for(host))
        self.assertEqual(results[0].status, doctor.FAIL)
        self.assertIn("udp4 --port 8888", results[0].fix)

    def test_board_ip_ping_pass_and_fail(self):
        host = good_host(commands=dict(good_host().commands, **{
            "ping -c 1 -W 1 192.168.1.42": (0, "1 packets transmitted, 1 received, 0% packet loss\n"),
        }), installed=("ping",))
        self.assertEqual(doctor.check_board_reachable(ctx_for(host, board_ip="192.168.1.42"))[0].status, doctor.PASS)

        host2 = good_host(commands=dict(good_host().commands, **{
            "ping -c 1 -W 1 192.168.1.99": (1, "1 packets transmitted, 0 received, 100% packet loss\n"),
        }), installed=("ping",))
        self.assertEqual(doctor.check_board_reachable(ctx_for(host2, board_ip="192.168.1.99"))[0].status, doctor.WARN)


class TestRobustness(unittest.TestCase):
    def test_a_machine_with_no_tools_at_all_does_not_crash(self):
        host = FakeHost(installed=(), env={}, platform_name="Linux")
        results = doctor.run_checks(ctx_for(host))
        self.assertTrue(results)
        for r in results:
            self.assertIn(r.status, (doctor.PASS, doctor.FAIL, doctor.WARN, doctor.SKIP))
        # nothing it could not check may be reported as a pass
        self.assertGreaterEqual(sum(1 for r in results if r.status == doctor.SKIP), 4)

    def test_garbage_command_output_is_tolerated(self):
        garbage = "\x00\xff not utf-8 at all \n@@@ ::: \n"
        host = good_host(commands={key: (0, garbage) for key in good_host().commands})
        results = doctor.run_checks(ctx_for(host))
        self.assertTrue(results)

    def test_a_check_that_raises_is_reported_not_swallowed(self):
        def explode(ctx):
            raise RuntimeError("boom")

        original = doctor.CHECKS
        try:
            doctor.CHECKS = (("exploding", explode),)
            results = doctor.run_checks(ctx_for(good_host()))
        finally:
            doctor.CHECKS = original
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].status, doctor.FAIL)
        self.assertIn("boom", results[0].detail)

    def test_only_filter_selects_by_name(self):
        ctx = ctx_for(good_host())
        results = doctor.run_checks(ctx, only=["wifi"])
        self.assertEqual([r.check for r in results], ["wifi-band"])

    def test_main_exit_code_is_one_when_a_check_fails(self):
        original = doctor.Host
        try:
            doctor.Host = lambda *a, **k: FakeHost(installed=(), env={})
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = doctor.main(["--json", "--no-color"])
        finally:
            doctor.Host = original
        self.assertEqual(code, 1)
        payload = json.loads(buffer.getvalue())
        self.assertIn("summary", payload)
        self.assertGreater(payload["summary"]["FAIL"], 0)


if __name__ == "__main__":
    unittest.main()
