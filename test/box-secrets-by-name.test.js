// A box's secrets travel in docker's environment, not on its command line.
// Every account on the machine reads command lines through `ps`: on a mini
// shared with a non-admin agents account, the agents saw the admin's
// CLAUDE_CODE_OAUTH_TOKEN in the process list of every running box.
const test = require("node:test");
const assert = require("node:assert/strict");
const { engine } = require("./helpers");

function byName(cmd) {
  return JSON.parse(engine(`
import json
from broker.box import environ
cmd = json.loads(${JSON.stringify(JSON.stringify(cmd))})
image = cmd.index("broker-box-entry") - 1
out, values = environ.by_name(cmd, image)
print(json.dumps({"cmd": out, "env": values}))
`));
}

const TOKEN = "sk-ant-oat01-secret-value";

test("the token's value leaves the command line and goes to docker's environment", () => {
  const { cmd, env } = byName(["docker", "run", "-e", "CLAUDE_CODE_OAUTH_TOKEN=" + TOKEN,
    "-e", "TERM=xterm", "broker-box", "broker-box-entry", "claude"]);
  assert.ok(!cmd.join(" ").includes(TOKEN), "no secret value in argv");
  assert.deepEqual(cmd.slice(0, 6), ["docker", "run", "-e", "CLAUDE_CODE_OAUTH_TOKEN", "-e", "TERM=xterm"]);
  assert.equal(env.CLAUDE_CODE_OAUTH_TOKEN, TOKEN);
  assert.equal(env.TERM, undefined, "an ordinary variable stays where it was");
});

test("the last value given for a name wins, as it does in docker", () => {
  const { cmd, env } = byName(["docker", "run", "-e", "CLAUDE_CODE_OAUTH_TOKEN=first",
    "-e", "CLAUDE_CODE_OAUTH_TOKEN=" + TOKEN, "broker-box", "broker-box-entry", "claude"]);
  assert.equal(env.CLAUDE_CODE_OAUTH_TOKEN, TOKEN);
  assert.ok(!cmd.join(" ").includes("first"));
});

test("docker's own variables and the harness's command line are left alone", () => {
  const { cmd, env } = byName(["docker", "run", "-e", "DOCKER_API_KEY=x",
    "broker-box", "broker-box-entry", "codex", "-e", "MY_TOKEN=keep"]);
  assert.deepEqual(env, {});
  assert.deepEqual(cmd.slice(-3), ["codex", "-e", "MY_TOKEN=keep"]);
  assert.ok(cmd.includes("DOCKER_API_KEY=x"));
});
