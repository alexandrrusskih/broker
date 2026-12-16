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
from broker.box import state
print(state.is_live({"pid": os.getpid(), "pid_started": state._proc_started(os.getpid())}))
`);
  assert.equal(got, "True");
});

test("the same pid with another start time is NOT live, however small the gap", () => {
  // One second of difference is enough. This is the case a tolerance window
  // would wrongly pass.
  const got = py(`
import os
from broker.box import state
started = state._proc_started(os.getpid())
print(state.is_live({"pid": os.getpid(), "pid_started": started + 1}))
print(state.is_live({"pid": os.getpid(), "pid_started": started - 1}))
`);
  assert.equal(got, "False\nFalse");
});

test("a pid that no longer exists is not live", () => {
  const got = py(`
from broker.box import state
print(state.is_live({"pid": 999999, "pid_started": 1}))
`);
  assert.equal(got, "False");
});

test("a record with no identity is undecided, which is not the same as dead", () => {
  // Records written before pid_started existed must be LEFT ALONE. Calling
  // them dead would take live sessions out of routing.
  const got = py(`
import os
from broker.box import state
print(state.is_live({"pid": os.getpid()}))
print(state.is_live({}))
print(state.is_live({"pid": "2227", "pid_started": 1}))
`);
  assert.equal(got, "None\nNone\nNone");
});

test("claim writes the identity, not only the number", () => {
  const got = py(`
import inspect
from broker.box import state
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
from broker.box import state
d = tempfile.mkdtemp()
p = os.path.join(d, "x.json")
mine = state._proc_started(os.getpid())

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
from broker.box import state

def blow_up(*a, **k):
    raise OSError("the OS could not be asked")

real = subprocess.run
subprocess.run = blow_up
print(state._proc_started(os.getpid()))
print(state.is_live({"pid": os.getpid(), "pid_started": 1}))
subprocess.run = real

class Fake:
    returncode = 0
    stdout = "not a date at all"
subprocess.run = lambda *a, **k: Fake()
print(state._proc_started(os.getpid()))
print(state.is_live({"pid": os.getpid(), "pid_started": 1}))
subprocess.run = real
`);
  // unknown, then None (not False) -- twice: once for OSError, once for parse
  assert.equal(got, "unknown\nNone\nunknown\nNone");
});

test("a pid the OS confirms is gone is dead, not unknown", () => {
  const got = py(`
from broker.box import state
print(state._proc_started(999999))
print(state.is_live({"pid": 999999, "pid_started": 1}))
`);
  assert.equal(got, "absent\nFalse");
});

test("sweep moves a confirmed-dead record and keeps everything it cannot judge", () => {
  const got = py(`
import json, os, tempfile
from broker.box import state

d = tempfile.mkdtemp()
state.path = lambda box: os.path.join(d, "pgid-1.json")
mine = state._proc_started(os.getpid())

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

test("claim actually calls the sweep, so the contract is wired and not just defined", () => {
  const got = py(`
import inspect
from broker.box import state
print("sweep(box" in inspect.getsource(state.claim))
`);
  assert.equal(got, "True");
});
