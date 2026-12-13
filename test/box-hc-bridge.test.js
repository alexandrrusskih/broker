// herdr-core on the host, the command crossing into the box. box/herdr.py is
// the same door one tool earlier; these pin what is NEW here: hc leads with a
// verb, so the host end refuses one command at a time, and two commands are
// refused whatever the profile says.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const { root, temp } = require("./helpers");

function run(home, groups, asks) {
  const body = `
import json, os, socket, sys, threading, time
sys.path.insert(0, ${JSON.stringify(path.join(root, "lib", "wrappers"))})
from broker.box import bridge, hc

name, binary = "boxy", os.path.join(os.environ["HOME"], "fake-hc")
threading.Thread(target=hc.serve, args=(name, binary, ${JSON.stringify(groups)}),
                 daemon=True).start()

state = None
for _ in range(100):
    state = bridge.live("hc", name)
    if state:
        break
    time.sleep(0.05)
assert state, "the listener never came up"

said = []
for argv in json.loads(${JSON.stringify(JSON.stringify(asks))}):
    conn = socket.create_connection(("127.0.0.1", state["port"]), timeout=10)
    conn.sendall(json.dumps({"token": state["token"], "argv": argv}).encode() + b"\\n")
    conn.shutdown(socket.SHUT_WR)
    body = b""
    while True:
        chunk = conn.recv(65536)
        if not chunk:
            break
        body += chunk
    conn.close()
    said.append(json.loads(body.decode() or "null"))

print(json.dumps({"said": said, "groups": state["groups"]}))
`;
  return JSON.parse(execFileSync("python3", ["-c", body], {
    encoding: "utf8",
    env: { ...process.env, HOME: home, PYTHONDONTWRITEBYTECODE: "1" }
  }).trim().split("\n").pop());
}

// Says what it was given, and leaves a mark, so a call that should never have
// happened can be proven not to have.
async function fakeHc(home) {
  const file = path.join(home, "fake-hc");
  await fs.writeFile(file,
    `#!/bin/sh\nprintf 'ran %s\\n' "$*"\n` +
    `printf '%s\\n' "$*" >> ${path.join(home, "calls")}\n`);
  await fs.chmod(file, 0o700);
  return file;
}

test("a box given starting and watching does not get typing or running", async (t) => {
  const home = await temp(t);
  await fakeHc(home);

  const out = run(home, ["run", "ls", "get", "read"], [
    ["ls"],
    ["run", "--bg", "claude"],
    ["--json", "get", "t7"],
    ["send", "t7", "rm -rf /"],
    ["exec", "whoami"]
  ]);

  assert.equal(out.said[0].code, 0, "watching works");
  assert.equal(out.said[1].code, 0, "and starting works");
  assert.equal(out.said[2].code, 0, "a flag before the command decides nothing");
  // `hc send` types into ANY terminal, other agents' sessions included, and
  // `hc exec` runs any program on the host. Neither is part of starting and
  // watching, and a profile that lists the one must not hand over the other.
  assert.equal(out.said[3].code, 1, "typing into a terminal is not given");
  assert.match(out.said[3].err, /may run get, ls, read, run, not send/);
  assert.equal(out.said[4].code, 1, "running any program on the host is not given");

  const calls = await fs.readFile(path.join(home, "calls"), "utf8");
  assert.ok(!calls.includes("send"), "the refused command never reached hc");
  assert.ok(!calls.includes("whoami"), "nor did the refused exec");
});

test("connect is refused even when the box may use everything", async (t) => {
  const home = await temp(t);
  await fakeHc(home);

  const out = run(home, ["*"], [["connect"], ["ls"], []]);

  // `hc connect` is the whole API over stdin and stdout. Allowed, it would
  // make every rule in boxes.json unreadable: one word standing for all.
  assert.equal(out.said[0].code, 1, "connect does not cross, whatever the profile says");
  assert.match(out.said[0].err, /never bridged/);
  assert.equal(out.said[1].code, 0, "everything else under * still works");
  assert.equal(out.said[2].code, 1, "a bare hc draws a picker the box cannot show");
  assert.match(out.said[2].err, /a bare hc/);

  const calls = await fs.readFile(path.join(home, "calls"), "utf8");
  assert.ok(!calls.includes("connect"), "connect never reached hc");
});

test("a box that declares nothing gets no stand-in", async (t) => {
  const home = await temp(t);
  const said = execFileSync("python3", ["-c",
    `import sys; sys.path.insert(0, ${JSON.stringify(path.join(root, "lib", "wrappers"))});` +
    "from broker.box import hc;" +
    "print(hc.mount('claude', {}, 'boxy'), hc.mount('claude', {'browser': True}, 'boxy'))"
  ], { encoding: "utf8", env: { ...process.env, HOME: home, PYTHONDONTWRITEBYTECODE: "1" } });

  assert.equal(said.trim(), "[] []",
    "reaching the terminal manager is a privilege, not a part of being a box");
});
