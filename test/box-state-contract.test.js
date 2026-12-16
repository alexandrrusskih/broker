// One contract for every change to box state.
//
// There are exactly four places that write, rename or delete a record: claim,
// set_session, release and the sweep. Each must hold the SAME lock for the
// whole read-check-write, not just for the write.
//
// agntbus/pm reproduced three ways past the first attempt: claim took the lock
// but never looked at whether it got it, and set_session and release never
// took it at all. These tests cover every path, not the helper alone.

const { test } = require("node:test");
const assert = require("node:assert");
const { spawnSync } = require("node:child_process");
const path = require("node:path");

const ROOT = path.join(__dirname, "..", "lib", "wrappers");

function py(code) {
  const head = `import sys; sys.path.insert(0, ${JSON.stringify(ROOT)})\n`;
  const out = spawnSync("python3", ["-I", "-c", head + code], { encoding: "utf8" });
  if (out.status !== 0) throw new Error(out.stderr || "python failed");
  return out.stdout.trim();
}

// A .lock that is a DIRECTORY cannot be opened, which is exactly how the first
// version was defeated: it yielded False and claim carried on regardless.
const SETUP = `
import json, os, tempfile
from broker import config
from broker.box import state, liveness

d = tempfile.mkdtemp()
config.CONFIG_DIR = d
state.window_key = lambda: "pgid-%d" % os.getpid()
folder = os.path.join(d, "box", "state", "demo")
os.makedirs(folder)
os.mkdir(os.path.join(folder, ".lock"))          # unopenable on purpose
json.dump({"pid": 999999, "pid_started": 1}, open(os.path.join(folder, "pgid-2.json"), "w"))

class P:
    NAME = "demo"

def names():
    return sorted(os.listdir(folder))
`;

test("with no lock, claim changes NOTHING at all", () => {
  const got = py(SETUP + `
before = names()
state.claim("demo", P(), "sess-1")
print(before == names(), ",".join(names()))
`);
  const [unchanged, listing] = got.split(" ");
  assert.equal(unchanged, "True");
  // the dead record was NOT swept and no record was written
  assert.match(listing, /pgid-2\.json/);
  assert.ok(!/sess/.test(listing));
});

test("with no lock, set_session changes nothing and still answers a pair", () => {
  const got = py(SETUP + `
json.dump({"pid": os.getpid(), "session": None}, open(state.path("demo"), "w"))
before = open(state.path("demo")).read()
answer = state.set_session("demo", "sess-2")
print(answer[0], before == open(state.path("demo")).read())
`);
  // box/watch.py unpacks this pair; a bare None would raise there
  assert.equal(got, "False True");
});

test("with no lock, release deletes nothing", () => {
  const got = py(SETUP + `
json.dump({"pid": os.getpid()}, open(state.path("demo"), "w"))
state.release("demo")
print(os.path.exists(state.path("demo")))
`);
  assert.equal(got, "True");
});

test("with no lock, sweep refuses instead of renaming", () => {
  const got = py(SETUP + `
from broker.box import state_clean
try:
    state_clean.sweep(state.path("demo"))
    print("RAN")
except state_clean.Unlocked:
    print("REFUSED", ",".join(names()))
`);
  assert.match(got, /^REFUSED/);
  assert.match(got, /pgid-2\.json/);
});

test("a real claim sweeps the dead record and keeps its own", () => {
  // The integration test that went missing in 9a6361f, restored.
  const got = py(SETUP.replace('os.mkdir(os.path.join(folder, ".lock"))', "") + `
state.claim("demo", P(), "sess-3")
mine = json.load(open(state.path("demo")))
aside = [f for f in os.listdir(folder) if ".stale-" in f]
print(mine["session"], mine.get("pid") == os.getpid(), len(aside), aside[0].split(".stale-")[0])
`);
  assert.equal(got, "sess-3 True 1 pgid-2.json");
});
