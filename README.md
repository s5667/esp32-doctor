# esp32-doctor

Two walls account for most lost evenings with an ESP32:

1. **the board will not upload** - esptool cannot get into the ROM bootloader;
2. **the board runs, but ROS 2 sees no topic** - the micro-ROS side is wrong.

Both look like board faults and are almost always host-side: a port that is not there, a port another process holds, a toolchain version that does not match, an agent that is not running, or a Wi-Fi band the ESP32 radio cannot use.

The error index goes past those two walls, because the same evenings are also lost to a Wi-Fi handshake that never finishes, a Bluetooth stack that stops answering, an OTA update that refuses the file, a boot loop after a flash, an I2C bus that times out, an SD card that will not mount, and arduino-cli on Ubuntu. Those are in the index too.

This repository is two things built around that:

- **`doctor.py`** - one file, Python 3 standard library only, nothing to install. It checks the host-side causes in the order that finds the real one fastest and prints the exact command that fixes a failure.
- **`entries/entries.json`** + **`index.html`** - 54 troubleshooting entries with the error text as it appears, what it means, the fixes in order of likelihood, the source, and an Arabic explanation. The page searches them: paste the error line, get the entry.

**Search page: https://s5667.github.io/esp32-doctor/**

## doctor.py

```bash
python3 doctor.py                 # readable report
python3 doctor.py --json          # same report as JSON
python3 doctor.py --list-checks   # check names
python3 doctor.py --only wifi     # run only matching checks
python3 doctor.py --port /dev/ttyACM0 --board-ip 192.168.1.42
```

Exit status is `1` when any check fails, `0` otherwise, so it can gate a script. It only reads state: it changes nothing, needs no board, and makes no network requests.

### What it checks, and why in this order

| # | Check | A failure means |
|---|-------|-----------------|
| 1 | `serial-device` | No serial device exists at all. Cable, power or USB-serial driver, not code. |
| 2 | `port-permissions` | The user is not in `dialout` (`uucp` on Arch), or the device node is not writable. |
| 3 | `brltty` | The braille daemon's udev rule claims CH340/CP210x adapters: the port appears and vanishes. |
| 4 | `modemmanager` | ModemManager is probing the `ttyACM` device; wait, or stop it while uploading. |
| 5 | `usb-serial-driver` | A port exists but no usb-serial driver is bound to it (`ch341-uart`, `cp210x`, `ftdi_sio`). |
| 6 | `port-in-use` | Another process holds the port, named by pid. |
| 7 | `arduino-esp32-core` | No arduino-esp32 core installed, or only 3.x when micro-ROS needs 2.0.x. |
| 8 | `ros2` | ROS 2 installed but not sourced in this shell. |
| 9 | `micro_ros_arduino` | Library missing, or built for a different distro than the one installed. |
| 10 | `micro-ros-agent` | No agent running (container or process). There is no apt package for it, so this is common. |
| 11 | `wifi-band` | The host is on 5 GHz; the ESP32 radio is 2.4 GHz only. |
| 12 | `udp-8888` | Nothing is listening on the agent's UDP port. |
| 13 | `board-reachable` | Only with `--board-ip`: the board does not answer ping. |

Checks are ordered by how often they turn out to be the real cause, so the first `FAIL` is the one to work on. Checks that do not apply are reported as `SKIP`, never as a pass.

Every read goes through one `Host` object, which is why the logic can be tested with faked command output and no hardware (see below).

## The index

`entries/entries.json` holds 54 entries: 18 upload/serial and OTA, 10 build, 8 ROS 2 / micro-ROS, 18 runtime (Wi-Fi and Bluetooth, boot loops and crashes, I2C, SPI, SPIFFS and SD cards).

Each entry has:

- `error` - the text as it appears, copied from the source listed on the entry;
- `variants` - other spellings of the same failure (board names, ports, alternate wording);
- `means` - what actually happened, in one paragraph;
- `fixes` - the fixes, most likely first, each one an action;
- `sources` - where the wording and the fixes come from;
- `arabic` - the same explanation in Arabic.

Where a line is a status code or a return value rather than a printed string (`WiFi.status() == 1`, `rmw_uros_ping_agent() returned RMW_RET_TIMEOUT`), the entry says so in `error_note` instead of pretending it is a log line.

One JSON file rather than one file per entry: the page fetches it in a single request and there is no build step. Adding an entry means appending an object and running the validator.

### The search page

`index.html` at the repository root, `assets/search.js`, `assets/style.css`. No framework, no build, no server: it fetches `entries/entries.json` and filters in the browser. GitHub Pages serves the repository root, so the page and the data sit where they are.

The matcher (in `assets/search.js`, tested separately):

- an exact or contained match on an error text or variant wins, and the entry that owns the error text beats an entry that only lists it as a variant, so two entries cannot tie on the same pasted line;
- otherwise it compares words, weighting rare words above common ones, so a pasted log line still lands somewhere useful;
- a whole pasted log is scored line by line, so one unrelated line cannot hide the error;
- one distinctive word is enough to surface an entry inside a longer sentence, which is how a question usually arrives;
- Arabic queries match the Arabic explanation, with a light fold for hamza forms, ta marbuta and the definite article.

The Arabic explanation on each result is rendered right to left (`dir="rtl" lang="ar"`).

## Tests

```bash
python3 -m unittest discover -s tests -v   # 26 tests: the check logic, against faked command output
python3 tests/check_entries.py             # entries.json shape, unique ids, Arabic present, sources are URLs
node --test tests/search.test.mjs          # 26 tests: the matcher, including every entry's own error text
```

`.github/workflows/ci.yml` runs all three on every push, plus `python3 doctor.py --json` on the CI machine and a check that its report parses.

## What is verified, and what is not

Verified:

- `doctor.py` runs on Ubuntu 22.04 with Python 3.10 and no board attached, with no arduino-cli, no ROS 2 and no docker installed: it reports what is missing, does not crash, and prints valid JSON with exit status 1.
- The logic of every check is tested against faked command output in `tests/test_doctor.py`, including a machine with no tools at all and command output that is not valid UTF-8.
- The matcher is tested with exact errors, partial phrases, variant wording, a full pasted log, Arabic queries, and nonsense that must return nothing.
- The page loads with no build step, and the Arabic block renders right to left.

Not verified:

- **It has not been run against real hardware.** No ESP32 was attached while this was written, and no ROS 2 machine with the agent actually running. The check logic is tested; the field experience behind the ordering comes from the sources listed on each entry and from setting up an ESP32 on ROS 2 Jazzy, not from a hardware test suite.
- **Windows coverage is partial.** COM ports are read through PowerShell; the process, group and `/sys` checks are Linux-only and report `SKIP` elsewhere.
- **The index is not exhaustive.** 54 entries cover what shows up most in the linked threads. If your error is not in there, the answer is usually in the source list of the nearest entry.

## Adding an entry

1. Append an object to `entries/entries.json` with the fields above, and bump `count`.
2. Quote the error text exactly, and link the page or thread you took it from.
3. Write the Arabic explanation as an explanation, not a translation of the English.
4. Run `python3 tests/check_entries.py` and `node --test tests/search.test.mjs`.

## License

MIT. See [LICENSE](LICENSE).
