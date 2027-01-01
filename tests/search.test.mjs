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
