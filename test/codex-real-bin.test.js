// Which codex the shim runs. On a mini shared by an admin and an agents
// account, the agents account installs codex in its own ~/.npm-global; the
// shim ran the admin's /opt/homebrew copy instead, one only the admin updates.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { engine, temp } = require("./helpers");

test("codex from the user's own ~/.npm-global comes before any other install", async (t) => {
  const home = await temp(t);
  const bin = path.join(home, ".npm-global/lib/node_modules/@openai/codex/node_modules",
    "@openai/codex-darwin-arm64/vendor/aarch64-apple-darwin/bin/codex");
  fs.mkdirSync(path.dirname(bin), { recursive: true });
  fs.writeFileSync(bin, "#!/bin/sh\n", { mode: 0o755 });
  const found = JSON.parse(engine(`
import json
from broker.providers import codex
print(json.dumps(codex.vendored_bins()))
`, { HOME: home }));
  assert.equal(fs.realpathSync(found[0]), fs.realpathSync(bin));
});
