// Folding a token a box refreshed back into the account's profile: which of
// the two records is newer, and what the merge is allowed to drop.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { temp, engine } = require("./helpers");

// The two writers of this file state the same instant in two shapes: a refresh
// out here writes the local offset, the harness inside a box writes UTC.
const inBox = {
  auth_method: "consumer",
  id_token_email: "person@example.com",
  token: { access_token: "fresh", refresh_token: "r2", token_type: "Bearer",
           expiry: "2026-11-05T18:31:00.402123095Z" },
};
const inProfile = {
  auth_method: "consumer",
  id_token: "header.payload.signature",
  token: { access_token: "older", refresh_token: "r1", token_type: "Bearer",
           expiry: "2026-11-05T18:45:53.906592+01:00" },
};

async function pair(dir) {
  const copy = path.join(dir, "auth-copy.json");
  const source = path.join(dir, "profile.json");
  await fs.writeFile(copy, JSON.stringify(inBox));
  await fs.writeFile(source, JSON.stringify(inProfile));
  return { copy, source };
}

test("an hour ahead in UTC beats a nearer instant with an offset", async (t) => {
  const dir = await temp(t);
  const { copy, source } = await pair(dir);

  const out = engine(`
from broker.box import harness
print(harness._expiry("${copy}") > harness._expiry("${source}"))
`);

  // 18:31Z is 19:31 where 18:45+01:00 is 17:45Z. Compared as text the first
  // one sorts lower, and the box's refreshed token was discarded for it.
  assert.match(out, /True/);
});

test("the carried record keeps a field the box's own record does not have", async (t) => {
  const dir = await temp(t);
  const { copy, source } = await pair(dir);

  engine(`
from broker.box import harness
harness._carry_credentials_back("${copy}", "${source}")
`);
  const held = JSON.parse(await fs.readFile(source, "utf8"));

  // The refreshed token arrives...
  assert.equal(held.token.access_token, "fresh");
  assert.equal(held.id_token_email, "person@example.com");
  // ...and id_token, which only the profile's own writer sets, stays. Copying
  // the file whole deleted it, so one box run cost the host account a field.
  assert.equal(held.id_token, "header.payload.signature");
});

test("a box holding an older token is not carried back", async (t) => {
  const dir = await temp(t);
  const copy = path.join(dir, "auth-copy.json");
  const source = path.join(dir, "profile.json");
  await fs.writeFile(copy, JSON.stringify({
    ...inBox, token: { ...inBox.token, expiry: "2026-11-05T10:00:00Z" },
  }));
  await fs.writeFile(source, JSON.stringify(inProfile));

  engine(`
from broker.box import harness
harness._carry_credentials_back("${copy}", "${source}")
`);
  const held = JSON.parse(await fs.readFile(source, "utf8"));

  assert.equal(held.token.access_token, "older");
  assert.equal(held.id_token_email, undefined);
});

test("an unreadable copy is left where it is", async (t) => {
  const dir = await temp(t);
  const copy = path.join(dir, "auth-copy.json");
  const source = path.join(dir, "profile.json");
  await fs.writeFile(copy, "half a record");
  await fs.writeFile(source, JSON.stringify(inProfile));

  engine(`
from broker.box import harness
harness._carry_credentials_back("${copy}", "${source}")
`);
  const held = JSON.parse(await fs.readFile(source, "utf8"));

  assert.equal(held.token.access_token, "older");
});

// One copy per box and account. With one per box, a box that last ran on main
// and next on second folded main's newer token into second's profile, and agy
// in the box ran as main on main's spent quota.
test("a box's copy from one account is never carried into another's profile", async (t) => {
  const home = await temp(t);
  const profileToken = (account) =>
    path.join(home, `.agy-${account}`, ".gemini", "antigravity-cli", "antigravity-oauth-token");
  const token = (who, expiry) => ({ auth_method: "consumer", id_token: `h.${who}.s`,
    token: { access_token: who, refresh_token: who, token_type: "Bearer", expiry } });
  for (const account of ["main", "second"]) {
    await fs.mkdir(path.dirname(profileToken(account)), { recursive: true });
    await fs.writeFile(profileToken(account), JSON.stringify(token(account, "2026-12-03T15:00:00Z")));
  }
  const start = (account) => JSON.parse(engine(`
import json, os
from broker.box import harness
from broker.providers import agy
args = harness._account_credentials(agy, {"BROKER_ACTIVE": "agy:${account}"}, "demo",
                                    [os.path.expanduser("~")])
print(json.dumps(args))
`, { HOME: home }));
  const copyOf = (args) => args.join(" ").match(/source=([^,]+)/)[1];

  const mainCopy = copyOf(start("main"));
  // The harness in the box refreshes main's token: its copy is now the newest.
  await fs.writeFile(mainCopy, JSON.stringify({ ...token("main", "2026-12-03T16:30:00Z"),
                                                id_token_email: "main@example.com" }));
  const secondCopy = copyOf(start("second"));

  const held = JSON.parse(await fs.readFile(profileToken("second"), "utf8"));
  assert.equal(held.token.access_token, "second");
  assert.equal(held.id_token_email, undefined);
  assert.notEqual(secondCopy, mainCopy);
  assert.equal(JSON.parse(await fs.readFile(secondCopy, "utf8")).token.access_token, "second");
});
