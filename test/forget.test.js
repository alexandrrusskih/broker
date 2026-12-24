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

async function setup(t) {
  const home = await temp(t);
  const asked = [];
  const server = http.createServer((req, res) => {
    asked.push(`${req.method} ${req.url}`);
    res.end(JSON.stringify({ existed: true }));
  });
  await new Promise((done) => server.listen(0, "127.0.0.1", done));
  t.after(() => server.close());
  await fs.mkdir(path.join(home, ".config", "broker", "cache"), { recursive: true });
  await fs.writeFile(path.join(home, ".config", "broker", "config.json"),
    JSON.stringify({ url: `http://127.0.0.1:${server.address().port}`, key: "k" }));
  const forget = (account, env = {}) => promisify(execFile)(process.execPath,
    [path.join(root, "cli.js"), "forget", "codex", "--account", account, "--yes"],
    { env: { PATH: process.env.PATH, HOME: home, TMPDIR: path.join(home, "tmp"), ...env } });
  const put = async (...parts) => {
    const file = path.join(home, ...parts);
    await fs.mkdir(path.dirname(file), { recursive: true });
    await fs.writeFile(file, "{}");
    return file;
  };
  return { home, asked, forget, put };
}

test("forget removes the account's credentials from this machine and nothing else", async (t) => {
  const { home, asked, forget, put } = await setup(t);
  const cache = [".config", "broker", "cache"];
  const gone = [
    await put(...cache, "codex-work.json"),
    await put(".codex-work", "auth.json"),
    await put("tmp", `broker-cache-${process.getuid()}`, "codex-work.json"),
  ];
  const kept = [
    await put(...cache, "codex-other.json"),
    await put(".codex-work", "history.jsonl"),
    // The command can run inside a session of another account.
    await put(".codex-other", "auth.json"),
  ];
  const { stdout } = await forget("work", { CODEX_HOME: path.join(home, ".codex-other") });
  assert.deepEqual(asked, ["POST /deleteAccount?provider=codex&account=work"]);
  for (const file of gone) {
    await assert.rejects(fs.access(file), `${file} must be gone`);
    assert.ok(stdout.includes(file), "and the command says so");
  }
  for (const file of kept) await fs.access(file);
  assert.match(stdout, /not touched: \$CODEX_HOME/);
});

test("an explicit home that is the account's own is cleaned, and not called untouched", async (t) => {
  const { home, forget, put } = await setup(t);
  const auth = await put(".codex-work", "auth.json");
  await fs.symlink(path.dirname(auth), path.join(home, "alias"));
  const { stdout } = await forget("work", { CODEX_HOME: path.join(home, "alias") });
  await assert.rejects(fs.access(auth));
  assert.doesNotMatch(stdout, /not touched/);
  await put(".codex-work", "auth.json");
  const tilde = await forget("work", { CODEX_HOME: "~/.codex-work" });
  await assert.rejects(fs.access(auth));
  assert.doesNotMatch(tilde.stdout, /not touched/);
});

test("credentials that cannot be removed are an error, not a success", async (t) => {
  const { home, forget } = await setup(t);
  // A directory where the file belongs: unlink fails for every user, root too.
  await fs.mkdir(path.join(home, ".codex-work", "auth.json"), { recursive: true });
  await assert.rejects(forget("work"), (error) => {
    assert.equal(error.code, 1);
    assert.match(error.stderr, /may still be here: .*auth\.json/);
    return true;
  });
  const out = engine(`
from broker import forget
from broker.providers import codex
forget.api.list_accounts = lambda *a: ["work"]
forget.api.delete_account = lambda *a: True
print(forget.cmd_delete_auth({}, codex, ["work", "--yes"]))`, { HOME: home, TMPDIR: path.join(home, "tmp") });
  assert.equal(out.trim(), "1", "and delete-auth says the same");
});

test("a seeded name that is no login name is cleaned too", async (t) => {
  const { home, forget, put } = await setup(t);
  for (const name of ["alice@example.com", "DOMAIN\\alice"]) {
    const file = [`.codex-${name}`, "auth.json"];
    const auth = await put(...file);
    await forget(name);
    await assert.rejects(fs.access(auth));
    await put(...file);
    engine(`
from broker import forget
from broker.providers import codex
forget.drop_credentials(codex, ${JSON.stringify(name)})`, { HOME: home, TMPDIR: path.join(home, "tmp") });
    await assert.rejects(fs.access(auth));
  }
});

test("an explicit home is compared the way the filesystem reads it", async (t) => {
  const { home, forget, put } = await setup(t);
  await put(".codex-work", "auth.json");
  const elsewhere = await put("data", ".codex-work", "auth.json");
  await fs.mkdir(path.join(home, "data", "sub"));
  await fs.symlink(path.join(home, "data", "sub"), path.join(home, "link"));
  // Not path.join: it would fold the ".." before the link is followed.
  const { stdout } = await forget("work", { CODEX_HOME: `${home}/link/../.codex-work` });
  assert.match(stdout, /not touched/);
  await fs.access(elsewhere);
});

test("a read-only place with nothing in it is no failure", async (t) => {
  const { home } = await setup(t);
  // EROFS needs a mount, so the refusal is put in by hand; what exists is real.
  await fs.mkdir(path.join(home, ".codex-held"));
  await fs.writeFile(path.join(home, ".codex-held", "auth.json"), "{}");
  const code = `
const fs = require("fs");
fs.unlinkSync = () => { throw Object.assign(new Error("read-only file system"), { code: "EROFS" }); };
global.fetch = async () => ({ ok: true, json: async () => ({ existed: true }) });
const { forget } = require(${JSON.stringify(path.join(root, "lib", "cmd", "accounts.js"))});
forget({ account: process.argv[1], yes: true }, ["codex"]);`;
  const run = (account) => promisify(execFile)(process.execPath, ["-e", code, account],
    { env: { PATH: process.env.PATH, HOME: home, TMPDIR: path.join(home, "tmp") } });
  await run("gone");
  await assert.rejects(run("held"), /may still be here/);
  const out = engine(`
import errno, os
from broker import forget
from broker.providers import codex
def refuse(path):
    raise OSError(errno.EROFS, "read-only file system")
forget.os.remove = refuse
print([len(forget.drop_credentials(codex, a)[1]) for a in ("gone", "held")])`, { HOME: home, TMPDIR: path.join(home, "tmp") });
  assert.equal(out.trim(), "[0, 1]");
});

test("delete-auth cleans both caches, whichever is in use", async (t) => {
  const { home, put } = await setup(t);
  const both = [
    await put(".config", "broker", "cache", "claude-work.json"),
    await put("tmp", `broker-cache-${process.getuid()}`, "claude-work.json"),
  ];
  engine(`
from broker import forget
from broker.providers import claude
forget.drop_credentials(claude, "work")`, { HOME: home, TMPDIR: path.join(home, "tmp") });
  for (const file of both) await assert.rejects(fs.access(file));
});

test("an account name with a path in it reaches no file", async (t) => {
  const { home, forget, put } = await setup(t);
  const victim = await put("victim", "auth.json");
  await fs.mkdir(path.join(home, ".codex-x"));
  const name = "x/../victim";
  await assert.rejects(forget(name, { CODEX_HOME: path.dirname(victim) }), (error) => {
    assert.match(error.stderr, /path separator/);
    assert.match(error.stdout, /not touched/, "the name is not resolved to compare it either");
    return true;
  });
  const out = engine(`
from broker import forget
from broker.providers import codex
said = []
forget.warn = said.append
forget.api.list_accounts = lambda *a: ["${name}"]
forget.api.delete_account = lambda *a: True
print(forget.cmd_delete_auth({}, codex, ["${name}", "--yes"]), any("profile is kept" in s for s in said),
      any("not touched" in s for s in said))`, { HOME: home, TMPDIR: path.join(home, "tmp"), CODEX_HOME: path.dirname(victim) });
  assert.equal(out.trim(), "1 False True", "delete-auth says the cleanup was skipped, and where to look");
  await fs.access(victim);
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
`, { HOME: home, TMPDIR: path.join(home, "tmp"), CODEX_HOME: path.join(home, ".codex-other") });
  assert.deepEqual(JSON.parse(out), [[auth("work")], []]);
  await fs.access(auth("other"));
});
