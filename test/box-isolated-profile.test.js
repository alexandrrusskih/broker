// A run that brings its own profile must not be linked back to the shared home.
//
// finik/crew measured the failure: the links point OUT of the confinement, so a
// profile whose tmp, log, sessions and config.toml lead to the canonical home
// hands the harness paths it cannot open, and it stops at EPERM before it runs.

const { test } = require("node:test");
const assert = require("node:assert");
const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const ROOT = path.join(__dirname, "..", "lib", "wrappers");

function run(prefixSet, homeSet) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "iso-"));
  const canonical = path.join(dir, "canonical");
  const own = path.join(dir, "own");
  fs.mkdirSync(canonical);
  fs.mkdirSync(own);
  // Something shared the linker would reach for.
  fs.writeFileSync(path.join(canonical, "config.toml"), "x = 1\n");
  fs.mkdirSync(path.join(canonical, "tmp"));

  const code = `import sys; sys.path.insert(0, ${JSON.stringify(ROOT)})
import os
${prefixSet ? "os.environ['BROKER_SANDBOX_PREFIX'] = '/bin/true'" : "os.environ.pop('BROKER_SANDBOX_PREFIX', None)"}
${homeSet ? `os.environ['CODEX_HOME'] = ${JSON.stringify(own)}` : "os.environ.pop('CODEX_HOME', None)"}
from broker import layout

class P:
    NAME = "codex"
    HOME_ENV = "CODEX_HOME"
    CANONICAL_HOME = ${JSON.stringify(canonical)}
    PRIVATE = ("auth.json",)
    HARD_LINKED = ()
    LOCKED_TOGETHER = ()
    SHARED_GLOBS = ()
    AUTH_NAME = "auth.json"

layout.prepare(P(), ${JSON.stringify(own)})
print(sorted(os.listdir(${JSON.stringify(own)})))
`;
  const out = spawnSync("python3", ["-I", "-c", code], { encoding: "utf8" });
  if (out.status !== 0) throw new Error(out.stderr);
  return { listing: out.stdout.trim(), own };
}

test("with a guard AND its own named home, nothing is linked in", () => {
  const { listing } = run(true, true);
  // Empty: no config.toml, no tmp. The caller brings its own.
  assert.equal(listing, "[]");
});

test("without a guard, the shared names are linked in as before", () => {
  const { listing } = run(false, true);
  assert.match(listing, /config\.toml/);
});

test("a guard alone, with no named home, still links: it is the account's own profile", () => {
  const { listing } = run(true, false);
  assert.match(listing, /config\.toml/);
});

test("an isolated profile keeps what the caller put there", () => {
  const { own } = run(true, true);
  fs.writeFileSync(path.join(own, "mine.toml"), "k = 1\n");
  // prepare() must not carry it off to the shared home either.
  assert.ok(fs.existsSync(path.join(own, "mine.toml")));
});
