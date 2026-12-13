// A bridged server whose command changes. The key that names a listener is made
// of the caller's identity, not of the command, so the old listener keeps the
// key and stays up. It must be taken down, not left beside its replacement.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { spawn } = require("node:child_process");
const { root, temp, engine } = require("./helpers");

async function waitForState(statePath) {
  for (let i = 0; i < 100; i++) {
    try { return JSON.parse(await fs.readFile(statePath, "utf8")); }
    catch (_e) { await new Promise((r) => setTimeout(r, 50)); }
  }
  return null;
}

test("a listener whose command changed is taken down and its record removed", async (t) => {
  const dir = await temp(t);
  const env = { ...process.env, HOME: dir, PYTHONDONTWRITEBYTECODE: "1" };
  for (const name of Object.keys(env)) if (name.startsWith("HERDR_")) delete env[name];

  // `cat` stands in for the OLD command of a bridged server.
  const old = spawn("python3", ["-m", "broker.mcpbridge", "serve", "probe", "--", "cat"],
    { cwd: path.join(root, "lib", "wrappers"), env, stdio: "ignore" });
  t.after(() => { try { old.kill("SIGKILL"); } catch (_e) {} });

  const statePath = path.join(dir, ".config", "broker", "box", "mcp", "probe.json");
  const state = await waitForState(statePath);
  assert.ok(state, "the listener should publish its port");
  assert.equal(state.command[0], "cat", "the record names the old command");

  const out = engine(`
from broker.box import mcp
from broker import mcpbridge
import json
state = json.load(open(${JSON.stringify(statePath)}))
mcp._retire("probe", "", state)
print("state file gone:", not __import__("os").path.exists(${JSON.stringify(statePath)}))
print("running says:", mcpbridge.running("probe", ""))
`, { HOME: dir });

  // Nothing may stay behind that the poll for the replacement could return.
  assert.match(out, /state file gone: True/, "the record of the retired listener is removed");
  assert.match(out, /running says: None/, "running() no longer offers the retired listener");

  // And the process itself is finished. A zombie counts: it has exited, and
  // only its parent's reap is missing.
  const gone = await new Promise((resolve) => {
    if (old.exitCode !== null || old.signalCode !== null) return resolve(true);
    old.once("exit", () => resolve(true));
    setTimeout(() => resolve(old.exitCode !== null || old.signalCode !== null), 8000);
  });
  assert.ok(gone, "the retired listener exits, so its port stops answering");
});

test("a listener with the same command is kept, not retired", async (t) => {
  const dir = await temp(t);
  const env = { ...process.env, HOME: dir, PYTHONDONTWRITEBYTECODE: "1" };
  for (const name of Object.keys(env)) if (name.startsWith("HERDR_")) delete env[name];

  const live = spawn("python3", ["-m", "broker.mcpbridge", "serve", "probe", "--", "cat"],
    { cwd: path.join(root, "lib", "wrappers"), env, stdio: "ignore" });
  t.after(() => { try { live.kill("SIGKILL"); } catch (_e) {} });

  const statePath = path.join(dir, ".config", "broker", "box", "mcp", "probe.json");
  const state = await waitForState(statePath);
  assert.ok(state, "the listener should publish its port");

  // The decision _start_bridge makes before it starts anything: same command,
  // reuse. Reading it here keeps the two halves of that branch honest.
  const out = engine(`
from broker import mcpbridge
import json
state = json.load(open(${JSON.stringify(statePath)}))
print("reuse:", mcpbridge.running("probe", "")["command"] == state["command"])
`, { HOME: dir });
  assert.match(out, /reuse: True/, "a matching command is reused");
  assert.equal(live.exitCode, null, "and the listener is still up");
});

test("a listener that dies does not remove the record of the one that replaced it", async (t) => {
  const dir = await temp(t);
  const env = { ...process.env, HOME: dir, PYTHONDONTWRITEBYTECODE: "1" };
  for (const name of Object.keys(env)) if (name.startsWith("HERDR_")) delete env[name];
  const where = { cwd: path.join(root, "lib", "wrappers"), env, stdio: "ignore" };
  const statePath = path.join(dir, ".config", "broker", "box", "mcp", "probe.json");

  // Two listeners share one key for as long as it takes to retire the first.
  // The second one wrote the record, so the first one must leave it alone.
  const first = spawn("python3", ["-m", "broker.mcpbridge", "serve", "probe", "--", "cat"], where);
  t.after(() => { try { first.kill("SIGKILL"); } catch (_e) {} });
  const one = await waitForState(statePath);
  assert.ok(one, "the first listener publishes its port");

  const second = spawn("python3", ["-m", "broker.mcpbridge", "serve", "probe", "--", "cat"], where);
  t.after(() => { try { second.kill("SIGKILL"); } catch (_e) {} });
  let two = null;
  for (let i = 0; i < 100 && (!two || two.pid === one.pid); i++) {
    two = await waitForState(statePath);
    if (!two || two.pid === one.pid) await new Promise((r) => setTimeout(r, 50));
  }
  assert.notEqual(two.pid, one.pid, "the second listener takes the record over");

  first.kill("SIGTERM");
  await new Promise((resolve) => { first.once("exit", resolve); setTimeout(resolve, 5000); });
  await new Promise((r) => setTimeout(r, 500));

  const after = JSON.parse(await fs.readFile(statePath, "utf8"));
  assert.equal(after.pid, two.pid, "the record of the live listener survives the dead one");
});
