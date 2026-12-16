// An optional guard the harness runs UNDER, off unless asked for.
//
// Every refusal here must END the run. A guard that was asked for and cannot
// be trusted must never become a run WITHOUT a guard: that turns a confinement
// failure into a silent unconfined agent holding the owner's credentials.

const { test } = require("node:test");
const assert = require("node:assert");
const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const ROOT = path.join(__dirname, "..", "lib", "wrappers");

function prefix(value, mode) {
  const code = `import sys; sys.path.insert(0, ${JSON.stringify(ROOT)})
import os
${value === null ? "os.environ.pop('BROKER_SANDBOX_PREFIX', None)" : `os.environ['BROKER_SANDBOX_PREFIX'] = ${JSON.stringify(value)}`}
from broker import run
try:
    print("OK", run._sandbox_prefix())
except SystemExit as exc:
    print("REFUSED")
`;
  return spawnSync("python3", ["-I", "-c", code], { encoding: "utf8" });
}

function guard(mode) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "guard-"));
  const file = path.join(dir, "guard.sh");
  fs.writeFileSync(file, "#!/bin/sh\nexec \"$@\"\n");
  fs.chmodSync(file, mode);
  return file;
}

test("off unless asked for, so every other machine is unchanged", () => {
  const out = prefix(null);
  assert.match(out.stdout, /^OK \(\)/);
});

test("a trusted guard is accepted and resolved", () => {
  const file = guard(0o755);
  const out = prefix(file);
  assert.match(out.stdout, /^OK \(/);
  assert.match(out.stdout, new RegExp(fs.realpathSync(file).replace(/[/]/g, "/")));
});

test("a guard others may write is REFUSED, because it could be swapped", () => {
  const out = prefix(guard(0o757));
  assert.match(out.stdout, /REFUSED/);
  assert.match(out.stderr, /others may write/);
});

test("a relative path, a missing file and a non-executable are all REFUSED", () => {
  for (const value of ["guard.sh", "/nonexistent/guard.sh"]) {
    assert.match(prefix(value).stdout, /REFUSED/, value);
  }
  assert.match(prefix(guard(0o644)).stdout, /REFUSED/);
});

test("an empty value is REFUSED, never treated as 'no guard'", () => {
  // The dangerous reading: an empty setting meaning "run unconfined".
  const out = prefix("   ");
  assert.match(out.stdout, /REFUSED/);
  assert.match(out.stderr, /was not started without it/);
});

test("the guard receives the resolved harness path, and without one nothing changes", () => {
  // Behaviour, by calling the function. Not a search for text in the source.
  const code = `import sys; sys.path.insert(0, ${JSON.stringify(ROOT)})
from broker import run
print(run._launch_argv((), "/real/claude", "claude", ["-p", "hi"]))
print(run._launch_argv(("/g/guard", "--flag"), "/real/claude", "claude", ["-p", "hi"]))
`;
  const out = spawnSync("python3", ["-I", "-c", code], { encoding: "utf8" });
  const lines = out.stdout.trim().split("\n");
  // No guard: exactly what the broker did before, by name.
  assert.equal(lines[0], "('/real/claude', ['claude', '-p', 'hi'])");
  // With a guard: the guard runs, and it is handed the RESOLVED path.
  assert.equal(lines[1], "('/g/guard', ['/g/guard', '--flag', '/real/claude', '-p', 'hi'])");
});

test("every program in the chain is checked, not only the first", () => {
  // finik/crew's real chain is guard -> wrapper -> sandbox-exec -> harness, so
  // the wrapper arrives as one of the GUARD's arguments. The first version
  // checked prefix[0] alone and never looked at it.
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "chain-"));
  const g = path.join(dir, "guard");
  const w = path.join(dir, "wrapper");
  const lane = path.join(dir, "lane");
  fs.writeFileSync(g, "#!/bin/sh\n"); fs.chmodSync(g, 0o755);
  fs.writeFileSync(w, "#!/bin/sh\n"); fs.chmodSync(w, 0o755);
  fs.mkdirSync(lane); fs.chmodSync(lane, 0o777);

  // A world-writable laneTmp is the CORRECT configuration: the run writes there.
  assert.match(prefix(`${g} --opt -- ${w} ${lane}`).stdout, /^OK \(/);

  // A world-writable wrapper is not: the agent could replace it.
  fs.chmodSync(w, 0o757);
  const out = prefix(`${g} --opt -- ${w} ${lane}`);
  assert.match(out.stdout, /REFUSED/);
  assert.match(out.stderr, /every program in the chain is trusted/);
});
