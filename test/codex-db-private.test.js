// A window's databases are a clone, and every row the broker rewrites in one
// is a private copy of that row. Rewriting the whole index at each start cost
// a gigabyte per window on finik, for sessions no person can even pick.
const test = require("node:test");
const assert = require("node:assert/strict");
const { temp, engine } = require("./helpers");

const PERSON = "11111111-1111-4111-8111-111111111111";
const FLEET = "22222222-2222-4222-8222-222222222222";
const OTHER = "33333333-3333-4333-8333-333333333333";

async function repaired(t, argv, { source = true } = {}) {
  const home = await temp(t);
  const out = engine(`
import json, os, sqlite3
from broker.providers import codex_db
home = ${JSON.stringify(home)}
shared, own = home + "/shared", home + "/own"
day = shared + "/sessions/2026/12/20"
os.makedirs(day); os.makedirs(own)
rows = [(${JSON.stringify(PERSON)}, "cli"), (${JSON.stringify(FLEET)}, "exec"), (${JSON.stringify(OTHER)}, "exec")]
with sqlite3.connect(own + "/state_5.sqlite") as db:
    db.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT${source ? ", source TEXT" : ""})")
    for ident, kind in rows:
        name = "rollout-2026-12-20T10-00-00-%s.jsonl" % ident
        open(day + "/" + name, "w").close()
        gone = home + "/gone/sessions/2026/12/20/" + name
        db.execute("INSERT INTO threads VALUES (%s)" % ", ".join("?" * ${source ? 3 : 2}), (ident, gone, kind)[:${source ? 3 : 2}])
codex_db._repair_rollout_paths(own, shared, ${JSON.stringify(argv)})
with sqlite3.connect(own + "/state_5.sqlite") as db:
    print(json.dumps(sorted(i for i, p in db.execute("SELECT id, rollout_path FROM threads") if p.startswith(shared))))
`, { HOME: home });
  return JSON.parse(out);
}

test("a plain start repairs what a person can pick, and leaves the fleet's rows shared", async (t) => {
  assert.deepEqual(await repaired(t, []), [PERSON]);
  assert.deepEqual(await repaired(t, ["resume"]), [PERSON]);
});

test("a session named on the command line is repaired whatever started it", async (t) => {
  assert.deepEqual(await repaired(t, ["exec", "resume", FLEET, "go on"]), [PERSON, FLEET]);
  assert.deepEqual(await repaired(t, ["resume", FLEET.toUpperCase()]), [PERSON, FLEET]);
});

test("a command that chooses among exec runs by itself still finds them all", async (t) => {
  assert.deepEqual(await repaired(t, ["exec", "resume", "--last"]), [PERSON, FLEET, OTHER]);
  assert.deepEqual(await repaired(t, ["resume", "--include-non-interactive"]), [PERSON, FLEET, OTHER]);
});

test("an index that does not record the source is repaired whole, as before", async (t) => {
  assert.deepEqual(await repaired(t, [], { source: false }), [PERSON, FLEET, OTHER]);
});
