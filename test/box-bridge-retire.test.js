// A bridged server whose command changes. The key that names a listener is made
// of the caller's identity, not of the command, so the old listener keeps the
// key and stays up. The caller must still be given the command it asked for —
// and nothing may be stopped to make that true: a connector built by
// `broker box connect` comes through the same function, and a live container
// was talking to it.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { spawn } = require("node:child_process");
const { root, temp, engine } = require("./helpers");

const wrappers = () => path.join(root, "lib", "wrappers");

function clean(dir) {
  const env = { ...process.env, HOME: dir, PYTHONDONTWRITEBYTECODE: "1" };
  // No Herdr variables: the listener is then keyed by nothing and lands on the
  // plain name, which keeps the state path predictable here.
  for (const name of Object.keys(env)) if (name.startsWith("HERDR_")) delete env[name];
  return env;
}

async function waitForState(statePath, until = () => true) {
  for (let i = 0; i < 100; i++) {
    try {
      const state = JSON.parse(await fs.readFile(statePath, "utf8"));
      if (until(state)) return state;
    } catch (_e) { /* not written yet */ }
    await new Promise((r) => setTimeout(r, 50));
  }
  return null;
}

test("a caller gets the command it asked for, and the old listener is left alone", async (t) => {
  const dir = await temp(t);
  const env = clean(dir);
  const statePath = path.join(dir, ".config", "broker", "box", "mcp", "probe.json");

  // The OLD command, under the key this caller will also land on.
  const old = spawn("python3", ["-m", "broker.mcpbridge", "serve", "probe", "--", "cat"],
    { cwd: wrappers(), env, stdio: "ignore" });
  t.after(() => { try { old.kill("SIGKILL"); } catch (_e) {} });
  const before = await waitForState(statePath);
  assert.ok(before, "the first listener publishes its port");
  assert.deepEqual(before.command, ["cat"], "the record names the old command");

  // The same server, a new command. _start_bridge must not hand back the
  // listener it set out to replace.
  const out = engine(`
from broker.box.mcp import _start_bridge
server = {"command": ["cat", "-u"], "env": {}, "inherit": []}
live = _start_bridge("probe", server, {}, [])
print("command:", live and live["command"])
print("pid:", live and live["pid"])
`, { HOME: dir });

  assert.match(out, /command: \['cat', '-u'\]/, "the listener returned runs the new command");
  const pid = Number(/pid: (\d+)/.exec(out)[1]);
  assert.notEqual(pid, before.pid, "it is not the listener that was already there");

  // Nothing was stopped. This is the part that broke crew: the signal reached
  // a listener a live container was talking to, and its stream died
  // mid-answer.
  assert.equal(old.exitCode, null, "the old listener is still running");
  assert.equal(old.signalCode, null, "and it was sent no signal");
});

test("a listener with the same command is reused, and no second one is started", async (t) => {
  const dir = await temp(t);
  const env = clean(dir);
  const statePath = path.join(dir, ".config", "broker", "box", "mcp", "probe.json");

  const live = spawn("python3", ["-m", "broker.mcpbridge", "serve", "probe", "--", "cat"],
    { cwd: wrappers(), env, stdio: "ignore" });
  t.after(() => { try { live.kill("SIGKILL"); } catch (_e) {} });
  const state = await waitForState(statePath);
  assert.ok(state, "the listener publishes its port");

  const out = engine(`
from broker.box.mcp import _start_bridge
server = {"command": ["cat"], "env": {}, "inherit": []}
print("pid:", _start_bridge("probe", server, {}, [])["pid"])
`, { HOME: dir });
  assert.match(out, new RegExp(`pid: ${state.pid}\\b`), "the live listener is reused as it is");
  assert.equal(live.exitCode, null, "and it is still up");
});

test("a listener that dies does not remove the record of the one that replaced it", async (t) => {
  const dir = await temp(t);
  const env = clean(dir);
  const where = { cwd: wrappers(), env, stdio: "ignore" };
  const statePath = path.join(dir, ".config", "broker", "box", "mcp", "probe.json");

  // Two listeners hold one key for as long as the idle one takes to go. The
  // second wrote the record, so the first must leave it alone on the way out.
  const first = spawn("python3", ["-m", "broker.mcpbridge", "serve", "probe", "--", "cat"], where);
  t.after(() => { try { first.kill("SIGKILL"); } catch (_e) {} });
  const one = await waitForState(statePath);
  assert.ok(one, "the first listener publishes its port");

  const second = spawn("python3", ["-m", "broker.mcpbridge", "serve", "probe", "--", "cat"], where);
  t.after(() => { try { second.kill("SIGKILL"); } catch (_e) {} });
  const two = await waitForState(statePath, (s) => s.pid !== one.pid);
  assert.ok(two, "the second listener takes the record over");

  first.kill("SIGTERM");
  await new Promise((resolve) => { first.once("exit", resolve); setTimeout(resolve, 5000); });
  await new Promise((r) => setTimeout(r, 500));

  const after = JSON.parse(await fs.readFile(statePath, "utf8"));
  assert.equal(after.pid, two.pid, "the record of the live listener survives the dead one");
});

test("a stale record is not handed out, even when its pid is alive again", async (t) => {
  const dir = await temp(t);
  const env = clean(dir);
  const statePath = path.join(dir, ".config", "broker", "box", "mcp", "probe.json");
  await fs.mkdir(path.dirname(statePath), { recursive: true });

  // A record left by a listener that was killed outright, whose pid has since
  // been handed to something else. `sleep` stands in for that something: alive,
  // listening to nothing, and not ours.
  const stranger = spawn("sleep", ["30"], { stdio: "ignore" });
  t.after(() => { try { stranger.kill("SIGKILL"); } catch (_e) {} });
  await fs.writeFile(statePath, JSON.stringify({
    host: "127.0.0.1", port: 9, token: "stale", command: ["cat"],
    pid: stranger.pid, identity: "",
  }));

  const out = engine(`
from broker.box.mcp import _start_bridge
server = {"command": ["cat"], "env": {}, "inherit": []}
live = _start_bridge("probe", server, {}, [])
print("pid:", live and live["pid"])
print("port:", live and live["port"])
print("token is stale:", bool(live) and live["token"] == "stale")
`, { HOME: dir });

  assert.doesNotMatch(out, new RegExp(`pid: ${stranger.pid}\\b`), "the stranger's pid is not returned");
  assert.doesNotMatch(out, /port: 9\b/, "nor its port");
  assert.match(out, /token is stale: False/, "nor its secret");
  assert.equal(stranger.exitCode, null, "and the stranger is left alone");
});
