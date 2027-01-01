// Tests for the page's matcher: a pasted error line must find the right entry.
//
//     node --test tests/

import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

import { search, scoreEntry, tokens } from "../assets/search.js";

const here = dirname(fileURLToPath(import.meta.url));
const data = JSON.parse(readFileSync(join(here, "..", "entries", "entries.json"), "utf8"));
const entries = data.entries;

function top(text) {
  const hits = search(text, entries, { limit: 3 });
  return hits.length ? hits[0].entry.id : null;
}

test("the index loads and has the expected shape", () => {
  assert.ok(entries.length >= 25, `only ${entries.length} entries`);
  for (const e of entries) {
    assert.ok(e.id && e.error && e.arabic, `entry ${e.id} is missing a field`);
  }
});

test("pasting the exact esptool line finds that entry", () => {
  assert.equal(
    top("A fatal error occurred: Failed to connect to ESP32: Timed out waiting for packet header"),
    "upload-timeout-packet-header"
  );
});

test("a partial phrase still finds it", () => {
  assert.equal(top("Timed out waiting for packet header"), "upload-timeout-packet-header");
});

test("case and punctuation do not matter", () => {
  assert.equal(
    top("failed to connect to esp32: no serial data received."),
    "upload-no-serial-data"
  );
});

test("a variant spelling finds the entry", () => {
  assert.equal(
    top("Wrong boot mode detected (0x0)! The chip needs to be in download mode."),
    "upload-wrong-boot-mode"
  );
});

test("a whole pasted log finds the line that matters", () => {
  const log = [
    "Sketch uses 948217 bytes (72%) of program storage space.",
    "esptool.py v4.7.0",
    "Serial port /dev/ttyUSB0",
    "Connecting........_____....._____",
    "A fatal error occurred: Failed to connect to ESP32: Timed out waiting for packet header",
    "Failed uploading: uploading error: exit status 1",
  ].join("\n");
  assert.equal(top(log), "upload-timeout-packet-header");
});

test("a permission error finds the dialout entry, not the busy one", () => {
  const hits = search("could not open port /dev/ttyUSB0: [Errno 13] Permission denied", entries, { limit: 3 });
  assert.equal(hits[0].entry.id, "upload-permission-denied");
});

test("an Errno 16 error finds the busy entry", () => {
  const hits = search("[Errno 16] Device or resource busy: '/dev/ttyUSB0'", entries, { limit: 3 });
  assert.equal(hits[0].entry.id, "upload-device-busy");
});

test("a ROS 2 package error finds the agent install entry", () => {
  const hits = search("Package 'micro_ros_agent' not found", entries, { limit: 3 });
  assert.equal(hits[0].entry.id, "ros2-package-not-found");
});

test("a status code search finds the WiFi band entry", () => {
  const hits = search("WiFi.status() == 4 (WL_CONNECT_FAILED)", entries, { limit: 3 });
  assert.equal(hits[0].entry.id, "wifi-wrong-band-status");
});

test("an Arabic query reaches the Arabic explanation", () => {
  const hits = search("البورت مش موجود", entries, { limit: 5 });
  assert.ok(hits.length > 0, "no hits for an Arabic query");
  assert.ok(
    hits.some((h) => h.entry.id === "upload-port-does-not-exist"),
    "the port entry was not in the top 5: " + hits.map((h) => h.entry.id).join(", ")
  );
});

test("nonsense returns nothing instead of a guess", () => {
  assert.deepEqual(search("zzqq xxyyvv qwrtplk", entries), []);
  assert.deepEqual(search("", entries), []);
  assert.deepEqual(search("   \n  ", entries), []);
});

test("an entry with no matching tokens scores zero", () => {
  const entry = entries.find((e) => e.id === "runtime-brownout");
  assert.equal(scoreEntry("zzqq xxyyvv", entry), 0);
  assert.ok(scoreEntry("brownout detector", entry) > 30);
});

test("tokens drop stop words and keep identifiers", () => {
  assert.deepEqual(tokens("The error was in the WiFi.status() call"), ["wifi", "status", "call"]);
});

test("the entry that owns an error line beats one that lists it as a variant", () => {
  const hits = search("A fatal error occurred: Could not open /dev/ttyUSB0, the port doesn't exist", entries, { limit: 3 });
  assert.equal(hits[0].entry.id, "upload-port-does-not-exist");
});

test("every entry finds itself when its own error text is pasted", () => {
  const misses = [];
  for (const e of entries) {
    const hit = top(e.error);
    if (hit !== e.id) misses.push(`${e.id} -> ${hit}`);
  }
  assert.deepEqual(misses, [], "entries that did not win on their own error text");
});

test("a Wi-Fi handshake failure finds the reason 15 entry", () => {
  assert.equal(top("[W][WiFiGeneric.cpp:955] _eventCallback(): Reason: 15 - 4WAY_HANDSHAKE_TIMEOUT"), "wifi-4way-handshake-timeout");
});

test("a Bluetooth HCI timeout finds that entry", () => {
  assert.equal(
    top("E (234605) BT_HCI: command_timed_out hci layer timeout waiting for response to a command. opcode: 0x406"),
    "bt-hci-command-timed-out"
  );
});

test("an OTA magic header error finds the OTA entry, not a boot entry", () => {
  assert.equal(top("Magic header does not start with 0xE9"), "ota-magic-header-not-e9");
});

test("an invalid header boot loop finds its own entry", () => {
  assert.equal(top("invalid header: 0xffffffff"), "boot-invalid-header-ffffffff");
});

test("an I2C scanner with no devices finds that entry", () => {
  assert.equal(top("No I2C devices found"), "i2c-no-devices-found");
});

test("a failed SD mount finds the SD entry", () => {
  assert.equal(top("Card Mount Failed"), "sd-card-mount-failed");
});

test("an arduino-cli upload with no port finds that entry", () => {
  assert.equal(top("Failed uploading: no upload port provided"), "cli-no-upload-port");
});

test("a core 3.x ledc build error finds the migration entry", () => {
  assert.equal(top("error: 'ledcSetup' was not declared in this scope"), "build-ledc-api-removed-core3");
});

test("an Arabic query reaches a new entry", () => {
  const hits = search("البلوتوث وقف ومش راضي يشتغل", entries, { limit: 5 });
  assert.ok(hits.length > 0, "no hits for an Arabic query");
  assert.ok(
    hits.some((h) => h.entry.stage === "runtime" && /bluetooth|ble/i.test(h.entry.tags.join(" "))),
    "no Bluetooth entry in the top 5: " + hits.map((h) => h.entry.id).join(", ")
  );
});

test("a truncated port error still prefers the entry that owns the line", () => {
  assert.equal(top("A fatal error occurred: Could not open /dev/t"), "upload-port-does-not-exist");
});
