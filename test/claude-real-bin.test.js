// Which claude the shim runs. The 2.1.355 installer puts a `bundles/`
// directory inside claude/versions, and `bundles` sorts above every version
// number. A directory carries the execute bit too, so a pick made on
// os.access(X_OK) alone returned the directory and execv raised
// PermissionError: on mini, 22 December, that took claude away from every
// agent on the machine until the broker was fixed.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { engine, temp } = require("./helpers");

function versions(home) {
  const dir = path.join(home, ".local/share/claude/versions");
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

test("a directory in versions/ is not a program, however it sorts", async (t) => {
  const home = await temp(t);
  const dir = versions(home);
  // The real layout: the program lives under bundles/, and the version name is
  // a link to it. Both are listed; only one of them may be run.
  const real = path.join(dir, "bundles/2.1.355@abc.def/claude.app/Contents/MacOS/claude");
  fs.mkdirSync(path.dirname(real), { recursive: true });
  fs.writeFileSync(real, "#!/bin/sh\n", { mode: 0o755 });
  fs.symlinkSync(real, path.join(dir, "2.1.355"));

  const found = JSON.parse(engine(`
import json
from broker.providers import claude
print(json.dumps(claude.vendored_bins()))
`, { HOME: home }));

  assert.ok(!found.some((f) => f.endsWith("/bundles")), "bundles/ was offered as a program");
  assert.equal(fs.realpathSync(found[0]), fs.realpathSync(real));
});

test("real_bin hands execv a file, never a directory", async (t) => {
  const home = await temp(t);
  const dir = versions(home);
  // Only the directory is on disk: nothing here may be run at all. The point
  // is the refusal — real_bin must not answer with the directory.
  fs.mkdirSync(path.join(dir, "bundles"), { recursive: true });

  const picked = JSON.parse(engine(`
import json, os
from broker import run
from broker.providers import claude
found = run.real_bin(claude)
print(json.dumps({"found": found, "isdir": bool(found) and os.path.isdir(found)}))
`, { HOME: home }));

  assert.equal(picked.isdir, false, "real_bin returned a directory");
});
