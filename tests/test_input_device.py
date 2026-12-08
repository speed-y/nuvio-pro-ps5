"""The web hint set follows the last real button and ignores a quick opposite press."""
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class InputDeviceTests(unittest.TestCase):
    def test_switch_and_debounce(self):
        script = r'''
import { createInputDevice, noteInputDevice, remoteGlyphFor, remoteGlyphSvg } from "../scripts/input-device.js";
const state = createInputDevice(0);
if (state.device !== "controller") throw new Error("default");
noteInputDevice(state, "remote", 1000);
if (state.device !== "remote") throw new Error("switch");
noteInputDevice(state, "controller", 1100);
if (state.device !== "remote") throw new Error("debounce");
noteInputDevice(state, "controller", 1200);
if (state.device !== "controller") throw new Error("later");
if (remoteGlyphFor("Cross", false) !== "ok" || remoteGlyphFor("Circle", false) !== "back") throw new Error("map");
if (remoteGlyphFor("Options", false) !== "hold-ok" || remoteGlyphFor("TouchPad", false) !== "hold-ok") throw new Error("hold");
if (remoteGlyphFor("Options", true) !== "menu") throw new Error("menu");
if (remoteGlyphFor("Triangle", false) !== "yellow" || remoteGlyphFor("R2", false) !== "red") throw new Error("colour");
if (remoteGlyphFor("L1/R1", false) !== "ch-pair" || remoteGlyphFor("L2/R2", false) !== "green-red") throw new Error("pair");
const chPair = remoteGlyphSvg("ch-pair");
if (!chPair.includes(">CH-<") || !chPair.includes(">CH+<")) throw new Error("ch-pair");
const grPair = remoteGlyphSvg("green-red");
if (!grPair.includes("#2f9e4f") || !grPair.includes("#d64545")) throw new Error("green-red");
const svg = remoteGlyphSvg("red");
if (!svg.includes("#d64545") || !svg.includes("<svg")) throw new Error("svg");
if (!remoteGlyphSvg("play").includes("<polygon")) throw new Error("play");
if ((remoteGlyphSvg("pause").match(/<rect/g) || []).length < 3) throw new Error("pause");
if (!remoteGlyphSvg("info").includes("<circle")) throw new Error("info");
if (!remoteGlyphSvg("arrows").includes("<rect")) throw new Error("arrows");
const hold = remoteGlyphSvg("hold-ok");
if (!hold.includes(">OK<") || !hold.includes("stroke")) throw new Error("hold-ok");
console.log("ok");
'''
        path = ROOT / 'tests' / '_input_device_check.mjs'
        path.write_text(script)
        try:
            result = subprocess.run(['node', str(path)], cwd=ROOT, capture_output=True, text=True, timeout=20)
        finally:
            path.unlink(missing_ok=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('ok', result.stdout)

    def test_dualsense_shared_keys_never_switch_web_hints_to_remote(self):
        script = r'''
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { createInputDevice, noteInputDevice } from "../scripts/input-device.js";

const listeners = [];
let now = 1000;
const state = createInputDevice(0);
const win = {
  addEventListener(type, fn) { if (type === "keydown") listeners.push(fn); },
  __nuvioNoteInput(source, ts) { noteInputDevice(state, source, ts); }
};
const ctx = vm.createContext({
  window: win,
  document: { addEventListener() {} },
  navigator: {},
  performance: { now: () => now }
});
vm.runInContext(fs.readFileSync("scripts/ps5-input.js", "utf8"), ctx);
const send = (ev) => listeners.forEach((fn) => fn(ev));
// DualSense D-pad, X (synthetic Enter), Circle and F1-F8 must stay on controller hints.
for (const key of ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Enter", "Escape", "Backspace"]) {
  send({ isTrusted: true, repeat: false, key, keyCode: 0 });
  assert.equal(state.device, "controller", key + " switched to remote");
}
send({ isTrusted: false, repeat: false, key: "MediaPlayPause", keyCode: 0 });
assert.equal(state.device, "controller", "synthetic media key switched to remote");
// Trusted remote-only keys switch to remote; DualSense F2 switches back after debounce.
send({ isTrusted: true, repeat: false, key: "MediaPlayPause", keyCode: 0 });
assert.equal(state.device, "remote");
now = 1300;
send({ isTrusted: true, repeat: false, key: "F2", keyCode: 113 });
assert.equal(state.device, "controller");
console.log("ok");
'''
        path = ROOT / 'tests' / '_input_device_web_check.mjs'
        path.write_text(script)
        try:
            result = subprocess.run(['node', str(path)], cwd=ROOT, capture_output=True, text=True, timeout=20)
        finally:
            path.unlink(missing_ok=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('ok', result.stdout)
