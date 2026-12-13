// A connector's path carries a digest of its body, and the body carries the
// listener's port. So a new listener means a new path, and the old file stays
// on purpose — a container may still be running it. A file nobody answers is
// the other case: it can only mislead a caller that mounts a remembered name.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const net = require("node:net");
const path = require("node:path");
const { temp, engine } = require("./helpers");

const body = (port) => [
  "#!/usr/bin/env node",
  "// Written by the broker: probe runs on the host; this is the wire to it.",
  `const HOST = "host.docker.internal", PORT = ${port}, TOKEN = "secret";`,
].join("\n");

test("a connector nobody answers is removed, and a live one is kept", async (t) => {
  const dir = await temp(t);
  const out = path.join(dir, "probe-mcp.cjs");

  // One connector pointing at a port that answers, one at a port that does not.
  const live = net.createServer();
  await new Promise((r) => live.listen(0, "127.0.0.1", r));
  t.after(() => new Promise((r) => live.close(r)));
  const livePort = live.address().port;

  const dead = net.createServer();
  await new Promise((r) => dead.listen(0, "127.0.0.1", r));
  const deadPort = dead.address().port;
  await new Promise((r) => dead.close(r));

  const livePath = `${out}-aaaaaaaa`;
  const deadPath = `${out}-bbbbbbbb`;
  const keepPath = `${out}-cccccccc`;
  await fs.writeFile(livePath, body(livePort));
  await fs.writeFile(deadPath, body(deadPort));
  await fs.writeFile(keepPath, body(deadPort));  // the one being written now

  const out2 = engine(`
from broker.box.shim import _sweep_dead_connectors
print("gone:", sorted(_sweep_dead_connectors(${JSON.stringify(out)}, ${JSON.stringify(keepPath)})))
`);
  assert.match(out2, /gone: \['probe-mcp\.cjs-bbbbbbbb'\]/, "only the unanswered one goes");

  const left = (await fs.readdir(dir)).sort();
  assert.deepEqual(left, ["probe-mcp.cjs-aaaaaaaa", "probe-mcp.cjs-cccccccc"],
    "the answering connector and the one just written both stay");
});

test("the port is read from either language, and unreadable text is left alone", async (t) => {
  const dir = await temp(t);
  const out = path.join(dir, "probe-mcp.py");
  await fs.writeFile(`${out}-dddddddd`, "nothing a connector would say");

  const seen = engine(`
from broker.box.shim import _connector_port, _sweep_dead_connectors, SHIM_TEMPLATE, SHIM_TEMPLATE_JS
py = SHIM_TEMPLATE % {"name": "x", "host": repr("h"), "port": 12345, "token": repr("t")}
js = SHIM_TEMPLATE_JS % {"name": "x", "host": '"h"', "port": 54321, "token": '"t"'}
print("py:", _connector_port(py))
print("js:", _connector_port(js))
print("junk:", _connector_port("nothing here"))
print("gone:", _sweep_dead_connectors(${JSON.stringify(out)}, "none"))
`);
  assert.match(seen, /py: 12345/, "the python connector names its port");
  assert.match(seen, /js: 54321/, "so does the node one");
  assert.match(seen, /junk: None/, "and text that is neither says nothing");
  assert.match(seen, /gone: \[\]/, "a file whose port cannot be read is not removed");
  assert.ok((await fs.readdir(dir)).includes("probe-mcp.py-dddddddd"), "it is still there");
});
