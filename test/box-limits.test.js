// On 15 December finik died of ENFILE: the system file table filled, page-ins
// began to fail, and the third process to take SIGBUS on its own memory was
// launchd, so the kernel panicked. Fourteen box containers were running, every
// one with no cpu limit, no memory limit and no pid limit, holding 600
// processes between them. The broker set no limit anywhere. These tests hold
// the ceiling in place.
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { temp, engine } = require("./helpers");

// The command line for a box whose profile is `profile`, with HOME set to `dir`.
function command(dir, profile) {
  const out = engine(`
import json
from broker import box
from broker.box import boxes, mcp, run, sync
from broker.providers import claude
from broker import config
config.CONFIG_DIR = ${JSON.stringify(path.join(dir, "cfg"))}
print(json.dumps(box.command(claude, "demo", json.loads(${JSON.stringify(JSON.stringify(profile))}),
                             ["-p", "hi"], {"CLAUDE_CODE_OAUTH_TOKEN": "t"})))
`, { HOME: dir, BROKER_REAL_HOME: dir });
  return JSON.parse(out);
}

// The value docker is given for `flag`, or undefined when it is not given one.
function flag(cmd, name) {
  const at = cmd.indexOf(name);
  return at === -1 ? undefined : cmd[at + 1];
}

test("every box gets a pid ceiling, because a fork storm took the whole machine", async (t) => {
  const dir = await temp(t);
  const cmd = command(dir, {});
  assert.equal(flag(cmd, "--pids-limit"), "512",
               "the default ceiling is five times the busiest box measured");
  assert.equal(flag(cmd, "--cpus"), undefined, "cpu stays uncapped unless asked");
  assert.equal(flag(cmd, "--memory"), undefined, "memory stays uncapped unless asked");
});

test("a profile sets its own ceilings, and they reach docker", async (t) => {
  const dir = await temp(t);
  const cmd = command(dir, { limits: { pids: 64, cpus: "2.5", memory: "4g" } });
  assert.equal(flag(cmd, "--pids-limit"), "64");
  assert.equal(flag(cmd, "--cpus"), "2.5");
  assert.equal(flag(cmd, "--memory"), "4g");
});

test("false turns a ceiling off, so a box the owner wants uncapped can say so", async (t) => {
  const dir = await temp(t);
  const cmd = command(dir, { limits: { pids: false } });
  assert.equal(flag(cmd, "--pids-limit"), undefined,
               "false is not 'false': the flag is left out entirely");
});

test("a limits value that is not a table sets none, and says so", async (t) => {
  const dir = await temp(t);
  const cmd = command(dir, { limits: "lots" });
  assert.equal(flag(cmd, "--pids-limit"), undefined,
               "a broken profile does not silently get the default either");
});

test("the ceiling lands before the image, where docker reads its own flags", async (t) => {
  const dir = await temp(t);
  const cmd = command(dir, {});
  const limit = cmd.indexOf("--pids-limit");
  const image = cmd.indexOf("broker-box");
  assert.ok(limit > 0 && image > 0, "both are on the line");
  assert.ok(limit < image, "a flag after the image would be an argument to the box");
});
