// What an agy account has left, read from Antigravity's quota view. A spent
// Gemini week showed as "0% used": the spent models came back with a reset
// time and no remainingFraction, and the reader skipped them.
const test = require("node:test");
const assert = require("node:assert/strict");
const { engine } = require("./helpers");

function read(models) {
  return JSON.parse(engine(`
import json
from broker.providers import agy_usage
print(json.dumps(agy_usage.read_usage({"models": json.loads(${JSON.stringify(JSON.stringify(models))})})))
`));
}

const SOON = new Date(Date.now() + 5 * 3600e3).toISOString();
const WEEK = new Date(Date.now() + 5 * 86400e3).toISOString();

test("a spent model, answered with its reset time alone, is spent", () => {
  const row = read({
    "claude-opus-5-5-high": { quotaInfo: { remainingFraction: 1, resetTime: SOON } },
    "gemini-3-flash": { quotaInfo: { resetTime: WEEK } },
    "gemini-4-hydrogen-sonar": { quotaInfo: { resetTime: WEEK } },
  });
  assert.equal(row.used, 100);
  assert.equal(row.blocked, true);
  assert.ok(row.resets_in > 4 * 86400, "the reset that decides is the spent one");
});

test("a Gemini 4 model counts, not only Gemini 3", () => {
  const row = read({
    "claude-opus-5-5-high": { quotaInfo: { remainingFraction: 1, resetTime: SOON } },
    "gemini-4-hydrogen-sonar": { quotaInfo: { remainingFraction: 0.4, resetTime: WEEK } },
  });
  assert.equal(row.used, 60);
  assert.equal(row.blocked, false);
});

test("a spent tab-completion bucket does not veto the account", () => {
  const row = read({
    "claude-opus-5-5-high": { quotaInfo: { remainingFraction: 1, resetTime: SOON } },
    "gemini-4-hydrogen-sonar": { quotaInfo: { remainingFraction: 1, resetTime: WEEK } },
    "tab_flash_lite_preview": { quotaInfo: { resetTime: WEEK } },
  });
  assert.equal(row.used, 0);
  assert.equal(row.blocked, false);
});

test("a model that says nothing about its quota is not measured", () => {
  const row = read({ "gemini-4-hydrogen-sonar": { quotaInfo: {} }, "claude-opus-5-5-high": {} });
  assert.equal(row.used, null);
  assert.equal(row.blocked, false);
});

test("the email comes from the id_token the broker already holds", () => {
  const claims = Buffer.from(JSON.stringify({ email: "someone@example.com", sub: "1" })).toString("base64url");
  const out = JSON.parse(engine(`
import json
from broker.providers import agy, agy_usage
print(json.dumps([agy.email_of({"id_token": "h.${claims}.s"}),
                  agy_usage.email_of({}), agy_usage.email_of({"id_token": "not-a-jwt"}),
                  agy_usage.email_of(None)]))
`));
  assert.deepEqual(out, ["someone@example.com", null, null, null]);
});
