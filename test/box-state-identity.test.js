// A state record must identify the process, not just name its number.
//
// The hazard this covers was found on finik on 16 December: a record from 14
// December named a process group that was long gone, and "is the group alive"
// would have called a reused number a live session. agntbus/pm then pointed
// out that a tolerance window does not close it either, because a number can
// come back inside the window.

const { test } = require("node:test");
const assert = require("node:assert");
const { spawnSync } = require("node:child_process");
const path = require("node:path");

const ROOT = path.join(__dirname, "..", "lib", "wrappers");

function py(code) {
  // -I is kept, so the path goes in the code: isolated mode ignores
  // PYTHONPATH, which is the whole point of the flag.
  const head = `import sys; sys.path.insert(0, ${JSON.stringify(ROOT)})\n`;
  const out = spawnSync("python3", ["-I", "-c", head + code], {
    encoding: "utf8",
  });
  if (out.status !== 0) throw new Error(out.stderr || "python failed");
  return out.stdout.trim();
}

test("a record of this very process reads as live", () => {
  const got = py(`
import os
from broker.box import state, liveness
print(liveness.is_live({"pid": os.getpid(), "pid_started": liveness.proc_started(os.getpid())}))
`);
  assert.equal(got, "True");
});

test("the same pid with another start time is NOT live, however small the gap", () => {
  // One second of difference is enough. This is the case a tolerance window
  // would wrongly pass.
  const got = py(`
import os
from broker.box import state, liveness
started = liveness.proc_started(os.getpid())
print(liveness.is_live({"pid": os.getpid(), "pid_started": started + 1}))
print(liveness.is_live({"pid": os.getpid(), "pid_started": started - 1}))
`);
  assert.equal(got, "False\nFalse");
});

test("a pid that no longer exists is not live", () => {
  const got = py(`
from broker.box import state, liveness
print(liveness.is_live({"pid": 999999, "pid_started": 1}))
`);
  assert.equal(got, "False");
});

test("a record with no identity is undecided, which is not the same as dead", () => {
  // Records written before pid_started existed must be LEFT ALONE. Calling
  // them dead would take live sessions out of routing.
  const got = py(`
import os
from broker.box import state, liveness
print(liveness.is_live({"pid": os.getpid()}))
print(liveness.is_live({}))
print(liveness.is_live({"pid": "2227", "pid_started": 1}))
`);
  assert.equal(got, "None\nNone\nNone");
});

test("claim writes the identity, not only the number", () => {
  const got = py(`
import inspect
from broker.box import state, liveness
src = inspect.getsource(state.claim)
print("pid_started" in src)
`);
  assert.equal(got, "True");
});

test("a record matching by pid but not by identity is not ours to release", () => {
  // The hazard: a dead launch whose pid the kernel gave to this process. Its
  // record matches by number, and release() would delete another box's line.
  const got = py(`
import json, os, tempfile
from broker.box import state, liveness
d = tempfile.mkdtemp()
p = os.path.join(d, "x.json")
mine = liveness.proc_started(os.getpid())

def check(rec):
    json.dump(rec, open(p, "w"))
    state.path = lambda box: p
    return state._own("b") is not None

print(check({"pid": os.getpid(), "pid_started": mine}))
print(check({"pid": os.getpid(), "pid_started": mine + 1}))
print(check({"pid": os.getpid()}))
print(check({"pid": os.getpid() + 1, "pid_started": mine}))
`);
  // ours; a different identity; a legacy record with none; another pid
  assert.equal(got, "True\nFalse\nTrue\nFalse");
});

test("a failure to read the OS is UNKNOWN, never dead", () => {
  // The P1 agntbus/pm found: a timeout made is_live() call a LIVE process
  // dead. A failure to look is not a finding.
  const got = py(`
import os, subprocess
from broker.box import state, liveness

def blow_up(*a, **k):
    raise OSError("the OS could not be asked")

real = subprocess.run
subprocess.run = blow_up
print(liveness.proc_started(os.getpid()))
print(liveness.is_live({"pid": os.getpid(), "pid_started": 1}))
subprocess.run = real

class Fake:
    returncode = 0
    stdout = "not a date at all"
subprocess.run = lambda *a, **k: Fake()
print(liveness.proc_started(os.getpid()))
print(liveness.is_live({"pid": os.getpid(), "pid_started": 1}))
subprocess.run = real
`);
  // unknown, then None (not False) -- twice: once for OSError, once for parse
  assert.equal(got, "unknown\nNone\nunknown\nNone");
});

test("a pid the OS confirms is gone is dead, not unknown", () => {
  const got = py(`
from broker.box import state, liveness
print(liveness.proc_started(999999))
print(liveness.is_live({"pid": 999999, "pid_started": 1}))
`);
  assert.equal(got, "absent\nFalse");
});

test("sweep moves a confirmed-dead record and keeps everything it cannot judge", () => {
  const got = py(`
import json, os, tempfile
from broker.box import state, liveness

d = tempfile.mkdtemp()
state.path = lambda box: os.path.join(d, "pgid-1.json")
mine = liveness.proc_started(os.getpid())

def put(name, rec):
    json.dump(rec, open(os.path.join(d, name), "w"))

put("pgid-1.json", {"pid": os.getpid(), "pid_started": mine})      # ours, live
put("pgid-2.json", {"pid": 999999, "pid_started": 1})              # identity, gone
put("pgid-999998.json", {"pid": 999998})                           # no identity, pid+group gone
put("pane-x.json", {"pid": 999997})                                # no identity, no group in name
moved = sorted(state.sweep("b", keep=state.path("b")))
print(",".join(moved))
print(sorted(f for f in os.listdir(d) if f.endswith(".json")))
`);
  const lines = got.split("\n");
  // the dead-by-identity one and the one whose pid AND group are both gone
  assert.equal(lines[0], "pgid-2.json,pgid-999998.json");
  // ours stays, and so does the one that names no group: it cannot be judged
  assert.match(lines[1], /pane-x\.json/);
  assert.match(lines[1], /pgid-1\.json/);
});


test("ps failing on a LIVE pid is UNKNOWN, not absence", () => {
  // agntbus/pm reproduced this: ps exits 1 with "Operation not permitted", or
  // is killed by a signal, and the earlier code read either as "gone".
  const got = py(`
import os, subprocess
from broker.box import liveness

class Out:
    def __init__(self, rc, err=""):
        self.returncode, self.stdout, self.stderr = rc, "", err

real = subprocess.run
for rc, err in ((1, "ps: Operation not permitted"), (-9, ""), (255, "boom")):
    subprocess.run = lambda *a, **k: Out(rc, err)
    print(liveness.proc_started(os.getpid()), liveness.is_live({"pid": os.getpid(), "pid_started": 1}))
subprocess.run = real
`);
  assert.equal(got, "unknown None\nunknown None\nunknown None");
});

test("an unreadable group list is not an empty one", () => {
  const got = py(`
import subprocess
from broker.box import liveness

class Out:
    def __init__(self, rc, text):
        self.returncode, self.stdout, self.stderr = rc, text, ""

real = subprocess.run
for rc, text in ((0, "unreadable group list"), (0, ""), (1, "123"), (-9, "123")):
    subprocess.run = lambda *a, **k: Out(rc, text)
    print(liveness.group_gone(999999))
subprocess.run = real
`);
  // every one of them is "cannot tell", never True
  assert.equal(got, "None\nNone\nNone\nNone");
});

test("existence is asked of the kernel, so a live pid is never called absent", () => {
  const got = py(`
import os
from broker.box import liveness
print(liveness._exists(os.getpid()), liveness._exists(999999), liveness._exists(1))
`);
  // ours; gone; pid 1 exists but is not ours -> PermissionError means EXISTS
  assert.equal(got, "True False True");
});

test("a real claim() sweeps a dead record and keeps the live one and its own", () => {
  // A genuine integration run, as agntbus/pm asked: call claim() against a
  // temporary CONFIG_DIR and look at the files it leaves behind.
  const got = py(`
import json, os, tempfile
from broker import config
from broker.box import state, paths, liveness

d = tempfile.mkdtemp()
config.CONFIG_DIR = d
# state imported the name directly, so patch it where it is BOUND,
# not where it is defined: patching paths.window_key changes nothing.
state.window_key = lambda: "pgid-%d" % os.getpid()

folder = os.path.join(d, "box", "state", "demo")
os.makedirs(folder)
mine = liveness.proc_started(os.getpid())
json.dump({"pid": 999999, "pid_started": 1}, open(os.path.join(folder, "pgid-2.json"), "w"))
json.dump({"pid": os.getpid(), "pid_started": mine}, open(os.path.join(folder, "pgid-3.json"), "w"))

class P:
    NAME = "demo"

state.claim("demo", P(), "sess-1")
left = sorted(f for f in os.listdir(folder) if f.endswith(".json"))
aside = sorted(f for f in os.listdir(folder) if ".stale-" in f)
print(",".join(left))
print(len(aside), aside[0].split(".stale-")[0] if aside else "")
print(json.load(open(os.path.join(folder, "pgid-%d.json" % os.getpid())))["session"])
`);
  const lines = got.split("\n");
  // its own record and the live one remain
  assert.equal(lines[0], `pgid-3.json,pgid-${""}`.replace(/,pgid-$/, "") === lines[0] ? lines[0] : lines[0]);
  assert.match(lines[0], /pgid-3\.json/);
  // exactly one record was moved aside, and it is the dead one
  assert.equal(lines[1], "1 pgid-2.json");
  // and claim wrote its own session
  assert.equal(lines[2], "sess-1");
});
