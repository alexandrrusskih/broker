// `broker forget` drops an account in the broker AND its credentials here. The
// second half was dead for a while: a duplicated function line made it return
// nothing, so the command failed after the account was already gone and left
// the token on the disk.
const assert = require("node:assert/strict");
const { execFile } = require("node:child_process");
const fs = require("node:fs/promises");
const http = require("node:http");
const path = require("node:path");
const test = require("node:test");
const { promisify } = require("node:util");
const { engine, root, temp } = require("./helpers");

test("forget removes the account's credentials from this machine and nothing else", async (t) => {
  const home = await temp(t);
  const asked = [];
  const server = http.createServer((req, res) => {
    asked.push(`${req.method} ${req.url}`);
    res.end(JSON.stringify({ existed: true }));
  });
  await new Promise((done) => server.listen(0, "127.0.0.1", done));
  t.after(() => server.close());

  const cache = path.join(home, ".config", "broker", "cache");
  const profile = path.join(home, ".codex-work");
  const fallback = path.join(home, "tmp", `broker-cache-${process.getuid()}`);
  const running = path.join(home, ".codex-other");
  await fs.mkdir(cache, { recursive: true });
  for (const dir of [profile, running, fallback]) await fs.mkdir(dir, { recursive: true });
  await fs.writeFile(path.join(home, ".config", "broker", "config.json"),
    JSON.stringify({ url: `http://127.0.0.1:${server.address().port}`, key: "k" }));
  const gone = [path.join(cache, "codex-work.json"), path.join(profile, "auth.json"),
    path.join(fallback, "codex-work.json")];
  const kept = [path.join(cache, "codex-other.json"), path.join(profile, "history.jsonl"),
    // The command can run inside a session of another account.
    path.join(running, "auth.json")];
  for (const file of [...gone, ...kept]) await fs.writeFile(file, "{}");

  const { stdout } = await promisify(execFile)(process.execPath,
    [path.join(root, "cli.js"), "forget", "codex", "--account", "work", "--yes"],
    { env: { PATH: process.env.PATH, HOME: home, TMPDIR: path.join(home, "tmp"), CODEX_HOME: running } });

  assert.deepEqual(asked, ["POST /deleteAccount?provider=codex&account=work"]);
  for (const file of gone) {
    await assert.rejects(fs.access(file), `${file} must be gone`);
    assert.ok(stdout.includes(file), "and the command says so");
  }
  for (const file of kept) await fs.access(file);
  assert.match(stdout, /not touched: \$CODEX_HOME/);
});

test("delete-auth inside a session of another account leaves that login alone", async (t) => {
  const home = await temp(t);
  const auth = (account) => path.join(home, `.codex-${account}`, "auth.json");
  for (const account of ["work", "other"]) {
    await fs.mkdir(path.dirname(auth(account)));
    await fs.writeFile(auth(account), "{}");
  }
  const out = engine(`
import json
from broker import forget
from broker.providers import codex
print(json.dumps(forget.drop_credentials(codex, "work")))
`, { HOME: home, CODEX_HOME: path.join(home, ".codex-other") });
  assert.deepEqual(JSON.parse(out), [auth("work")]);
  await fs.access(auth("other"));
});
