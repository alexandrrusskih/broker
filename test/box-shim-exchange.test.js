"use strict";
// The connector run for real, against a listener that behaves like one: an MCP
// server says nothing until it is asked. Checking the text of the connector
// let 0.9.51 through, where both ends waited for each other and every bridged
// server in every box timed out at 30 seconds.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const net = require("node:net");
const path = require("node:path");
const { spawn } = require("node:child_process");
const { temp, engine } = require("./helpers");

const ASK = '{"jsonrpc":"2.0","id":1,"method":"initialize"}\n';
const ANSWER = '{"jsonrpc":"2.0","id":1,"result":{}}\n';
const LIMIT_MS = 10000;

const RENDER = {
  "one server": (port) => `shim.SHIM_TEMPLATE % {"name": "probe", "host": repr("127.0.0.1"), "port": ${port}, "token": repr("s")}`,
  "several servers": (port) => `shim.SHIM_TEMPLATE_MANY % {"name": "probe", "host": repr("127.0.0.1"), "routes": repr(json.dumps({"[]": {"port": ${port}, "token": "s"}}))}`,
  "node": (port) => `shim.SHIM_TEMPLATE_JS % {"name": "probe", "host": json.dumps("127.0.0.1"), "port": ${port}, "token": json.dumps("s")}`,
};

async function connector(t, kind, onLine) {
  const server = net.createServer((conn) => {
    let seen = "", lines = 0;
    conn.on("error", () => {});
    conn.on("data", (chunk) => {
      seen += chunk;
      for (let at; (at = seen.indexOf("\n")) >= 0; seen = seen.slice(at + 1)) {
        onLine(conn, lines++, seen.slice(0, at));
      }
    });
  });
  await new Promise((ready) => server.listen(0, "127.0.0.1", ready));
  t.after(() => server.close());
  const dir = await temp(t);
  const file = path.join(dir, "connector");
  await fs.writeFile(file, engine(`
import json, sys
from broker.box import shim
sys.stdout.write(${RENDER[kind](server.address().port)})
`, { HOME: dir }));
  const child = spawn(kind === "node" ? process.execPath : "python3", [file]);
  t.after(() => child.kill("SIGKILL"));
  child.stdin.on("error", () => {});
  const out = { stdout: "", stderr: "" };
  child.stdout.on("data", (chunk) => { out.stdout += chunk; });
  child.stderr.on("data", (chunk) => { out.stderr += chunk; });
  const within = (what, promise) => {
    let timer;
    return Promise.race([promise, new Promise((_, no) => {
      timer = setTimeout(() => no(new Error(`${what}: nothing in ${LIMIT_MS} ms; stderr: ${out.stderr}`)), LIMIT_MS);
    })]).finally(() => clearTimeout(timer));
  };
  const exited = new Promise((done) => child.on("close", done));
  return { child, out, within, exited };
}

for (const kind of Object.keys(RENDER)) {
  test(`${kind}: a server that waits to be asked gets the question`, async (t) => {
    const { child, out, within } = await connector(t, kind, (conn, n, line) => {
      if (n === 1) { assert.equal(line + "\n", ASK); conn.write(ANSWER); }
    });
    const answered = new Promise((done) => child.stdout.on("data", () => out.stdout.includes("\n") && done()));
    child.stdin.write(ASK);
    await within("answer", answered);
    assert.equal(out.stdout, ANSWER);
  });

  // stdin stays open in both: a client waiting for an answer never closes it.
  test(`${kind}: a refusal goes to stderr and ends the connector, stdin still open`, async (t) => {
    const { child, out, within, exited } = await connector(t, kind, (conn, n) => {
      if (n === 0) conn.end('{"error":"held off"}\n');
    });
    child.stdin.write(ASK);
    assert.equal(await within("exit", exited), 1);
    assert.equal(out.stdout, "");
    assert.equal(out.stderr, "broker: held off\n");
  });

  test(`${kind}: a server that goes away ends the connector, stdin still open`, async (t) => {
    const { child, out, within, exited } = await connector(t, kind, (conn, n) => {
      if (n === 1) conn.end(ANSWER);
    });
    child.stdin.write(ASK);
    assert.equal(await within("exit", exited), 0, out.stderr);
    assert.equal(out.stdout, ANSWER);
    assert.equal(out.stderr, "");
  });
}
