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

test("sweep moves a confirmed-dead record and keeps what it cannot judge", () => {
  const got = py(`
import json, os, tempfile
from broker.box import state_clean, liveness

d = tempfile.mkdtemp()
own = os.path.join(d, "pgid-1.json")
mine = liveness.proc_started(os.getpid())

def put(name, rec):
    json.dump(rec, open(os.path.join(d, name), "w"))

put("pgid-1.json", {"pid": os.getpid(), "pid_started": mine})
put("pgid-2.json", {"pid": 999999, "pid_started": 1})
put("pgid-999998.json", {"pid": 999998})
put("pane-x.json", {"pid": 999997})
print(",".join(sorted(state_clean.sweep(own, keep=own))))
print(",".join(sorted(f for f in os.listdir(d) if f.endswith(".json"))))
`);
  const lines = got.split("\n");
  assert.equal(lines[0], "pgid-2.json,pgid-999998.json");
  assert.equal(lines[1], "pane-x.json,pgid-1.json");
});

test("while one holder has the lock, nobody else may change the state", () => {
  // The property the fix adds, tested on purpose rather than hoped for.
  //
  // The first attempt here spawned a competitor and watched for the race. It
  // passed five times out of five with the lock REMOVED, so it proved nothing:
  // the window is too small to hit by chance. agntbus/pm asked for a
  // controlled concurrent write, and this is it - the lock is held across a
  // measured pause while a second process tries to write, and the file is read
  // before the lock is given up.
  const got = py(`
import json, os, subprocess, sys, tempfile, time
from broker.box import state_clean

d = tempfile.mkdtemp()
own = os.path.join(d, "pgid-1.json")
target = os.path.join(d, "pgid-2.json")
json.dump({"session": "before"}, open(target, "w"))

script = os.path.join(d, "writer.py")
open(script, "w").write(
    "import json, sys\\n"
    "sys.path.insert(0, sys.argv[1])\\n"
    "from broker.box import state_clean\\n"
    "with state_clean.locked(sys.argv[2]):\\n"
    "    json.dump({'session': 'after'}, open(sys.argv[3], 'w'))\\n")

with state_clean.locked(own):
    writer = subprocess.Popen([sys.executable, "-I", script, sys.path[0], own, target])
    time.sleep(1.0)
    held = json.load(open(target))["session"]
writer.wait(timeout=20)
print("during:" + held)
print("after:" + json.load(open(target))["session"])
`);
  const lines = got.split("\n");
  // Held: the other process was kept out for the whole second.
  assert.equal(lines[0], "during:before");
  // Released: its write landed as soon as the lock was free.
  assert.equal(lines[1], "after:after");
});
