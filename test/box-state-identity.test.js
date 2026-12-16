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
