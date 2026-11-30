// The broker is not always started from a login shell. The Herdr app runs a
// plain zsh with the PATH launchd gives an app, and there a box said "docker is
// not installed" while Docker Desktop's docker sat in /usr/local/bin.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { temp, engine } = require("./helpers");

const BARE = "/usr/bin:/bin:/usr/sbin:/sbin";

// A runtime that answers nothing: the box only has to find it, not run it.
async function runtime(dir, name) {
  await fs.mkdir(dir, { recursive: true });
  for (const file of [name, `${name}-helper`]) {
    await fs.writeFile(path.join(dir, file), "#!/bin/sh\nexit 1\n", { mode: 0o755 });
  }
}

test("a runtime missing from PATH is found where it is usually installed", async (t) => {
  const home = await temp(t);
  const usual = path.join(home, ".docker", "bin");
  await runtime(usual, "broker-test-runtime");
  const out = JSON.parse(engine(`
import json, os, shutil
os.environ["PATH"] = "${BARE}"
from broker.box.paths import which
found = which("broker-test-runtime")
print(json.dumps({"found": found, "path": os.environ["PATH"],
                  "helper": shutil.which("broker-test-runtime-helper")}))
`, { HOME: home }));
  assert.equal(out.found, path.join(usual, "broker-test-runtime"));
  // docker runs its credential helper by name, and Docker Desktop keeps it
  // beside docker: the directory has to reach whatever docker starts.
  assert.equal(out.path, `${BARE}:${usual}`, "joins PATH at the end");
  assert.equal(out.helper, path.join(usual, "broker-test-runtime-helper"));
});

test("what PATH already finds wins, and PATH stays as it was", async (t) => {
  const home = await temp(t);
  const chosen = path.join(home, "chosen");
  await runtime(chosen, "broker-test-runtime");
  await runtime(path.join(home, ".docker", "bin"), "broker-test-runtime");
  const out = JSON.parse(engine(`
import json, os
os.environ["PATH"] = "${chosen}:${BARE}"
from broker.box.paths import which
print(json.dumps({"found": which("broker-test-runtime"), "path": os.environ["PATH"]}))
`, { HOME: home }));
  assert.equal(out.found, path.join(chosen, "broker-test-runtime"));
  assert.equal(out.path, `${chosen}:${BARE}`);
});

test("a box started with a bare PATH runs the runtime it found", async (t) => {
  const home = await temp(t);
  const project = path.join(home, "project");
  await fs.mkdir(project);
  const usual = path.join(home, ".docker", "bin");
  await runtime(usual, "broker-test-runtime");
  const out = JSON.parse(engine(`
import json, os
os.environ["PATH"] = "${BARE}"
from broker import box
from broker.providers import claude
claude.MCP_CONFIG = None
print(json.dumps(box.command(claude, "demo", {
  "rw": ["${project}"], "runtime": "broker-test-runtime"}, [], {})))
`, { HOME: home }));
  assert.equal(out[0], path.join(usual, "broker-test-runtime"));
});

test("a runtime found nowhere says where it was looked for", async (t) => {
  const home = await temp(t);
  let said = "";
  try {
    engine(`
import os
os.environ["PATH"] = "${BARE}"
from broker import box
from broker.providers import claude
box.command(claude, "demo", {"runtime": "broker-test-absent"}, [], {})
`, { HOME: home });
  } catch (err) {
    said = err.stderr;
  }
  assert.match(said, /broker-test-absent is not installed/);
  assert.match(said, /looked on PATH and in .*\/opt\/homebrew\/bin, \/usr\/local\/bin, ~\/\.docker\/bin/);
});
