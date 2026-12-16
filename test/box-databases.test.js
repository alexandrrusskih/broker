// The files a box must not share with the machine, and the ones it must.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const os = require("node:os");
const path = require("node:path");
const { root, temp, engine } = require("./helpers");

test("the links to the machine's databases are taken out of a profile", async (t) => {
  const dir = await temp(t);
  const shared = path.join(dir, ".codex");
  const profile = path.join(dir, ".codex-ar");
  const databases = path.join(dir, "db", "w1");
  await fs.mkdir(shared, { recursive: true });
  await fs.mkdir(profile, { recursive: true });
  await fs.writeFile(path.join(shared, "logs_2.sqlite"), "the machine's own");
  // What the harness leaves behind on every start.
  await fs.symlink(path.join(shared, "logs_2.sqlite"), path.join(profile, "logs_2.sqlite"));
  // And something real, which is nobody's business to remove.
  await fs.writeFile(path.join(profile, "state_5.sqlite"), "real file");

  const out = engine(`
import json, os
from broker.providers import codex
codex.CANONICAL_HOME = ${JSON.stringify(shared)}
env = {"CODEX_HOME": ${JSON.stringify(profile)},
       "CODEX_SQLITE_HOME": ${JSON.stringify(databases)}}
codex.harness_env(env)
print(json.dumps(sorted(os.listdir(${JSON.stringify(profile)}))))
`, { BROKER_CONFIG_DIR: dir, HOME: dir });

  // The link goes: it points at the database every other process on this
  // machine has open, and a start is refused while any of them holds it.
  // The real file stays: it is data, not a pointer at someone else's.
  assert.deepEqual(JSON.parse(out), ["state_5.sqlite"]);
  assert.equal(await fs.readFile(path.join(shared, "logs_2.sqlite"), "utf8"),
    "the machine's own", "and the machine's own database is untouched");
});

test("a database the harness invents in a profile becomes everyone's", () => {
  // codex added state_5.sqlite, and later thread_history_1.sqlite, at a moment
  // when the canonical home had no such name. There was nothing to link to, so
  // whichever profile ran first wrote its own — and the accounts drifted apart
  // in silence until one held the only real history.
  const out = engine(`
import json, os, tempfile
from broker import layout

class Provider:
    SHARED_GLOBS = ("*.sqlite",)
    SHARED = ()

with tempfile.TemporaryDirectory() as root:
    Provider.CANONICAL_HOME = os.path.join(root, "home")
    prof = os.path.join(root, "home-acct")
    os.makedirs(Provider.CANONICAL_HOME)
    os.makedirs(prof)

    # One the canonical home has never heard of, with a checkpoint beside it.
    open(os.path.join(prof, "state_5.sqlite"), "w").write("new")
    open(os.path.join(prof, "state_5.sqlite-wal"), "w").write("wal")
    # ...and one it already has: that one is a choice between two copies, and
    # stays a deliberate act rather than something a plain run decides.
    open(os.path.join(Provider.CANONICAL_HOME, "logs_2.sqlite"), "w").write("theirs")
    open(os.path.join(prof, "logs_2.sqlite"), "w").write("mine")

    moved = layout.promote(Provider, prof)
    link = os.path.join(prof, "state_5.sqlite")
    print(json.dumps({
        "moved": moved,
        "now_a_link": os.path.islink(link),
        # realpath both sides: on macOS the temp root is /var, a symlink to
        # /private/var, and only one of the two comes back resolved.
        "points_at_canonical": os.path.realpath(link) == os.path.realpath(
            os.path.join(Provider.CANONICAL_HOME, "state_5.sqlite")),
        "content_kept": open(link).read(),
        "wal_followed": os.path.exists(os.path.join(Provider.CANONICAL_HOME, "state_5.sqlite-wal")),
        "existing_untouched": open(os.path.join(prof, "logs_2.sqlite")).read(),
        "canonical_untouched": open(os.path.join(Provider.CANONICAL_HOME, "logs_2.sqlite")).read(),
    }))
`);
  const got = JSON.parse(out);
  assert.deepEqual(got.moved, ["state_5.sqlite"]);
  assert.equal(got.now_a_link, true, "the profile keeps reaching it, by link");
  assert.equal(got.points_at_canonical, true);
  assert.equal(got.content_kept, "new", "the data moves, it is not recreated empty");
  assert.equal(got.wal_followed, true, "a stranded -wal would lose a checkpoint");
  // Nothing is overwritten when both sides have a copy.
  assert.equal(got.existing_untouched, "mine");
  assert.equal(got.canonical_untouched, "theirs");
});

test("a box works on this window's databases, at their own path", async (t) => {
  const dir = await temp(t);
  const home = path.join(dir, ".codex");
  const project = path.join(dir, "project");
  const databases = path.join(dir, "codex-db", "w1");
  await fs.mkdir(home, { recursive: true });
  await fs.mkdir(project, { recursive: true });
  // The shared directory still has the old databases in it — a box must not
  // take those, and must not clone them either.
  await fs.writeFile(path.join(home, "state_5.sqlite"), "db");
  await fs.writeFile(path.join(home, "state_5.sqlite-wal"), "pages not yet folded in");
  await fs.writeFile(path.join(dir, "boxes.json"), JSON.stringify({
    demo: { rw: [project] },
  }));

  const out = engine(`
import json
from broker import box
from broker.box import boxes
from broker.providers import codex
box.boxes.PATH = ${JSON.stringify(path.join(dir, "boxes.json"))}
codex.CANONICAL_HOME = ${JSON.stringify(home)}
codex.BOX_HOME = (${JSON.stringify(home)},)
cmd = box.command(codex, "demo", boxes.profiles()["demo"], [],
                  {"CODEX_HOME": ${JSON.stringify(home)},
                   "CODEX_SQLITE_HOME": ${JSON.stringify(databases)}})
mounts = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--mount"]
inside = {}
for m in mounts:
    inside[m.split("target=")[1].split(",")[0]] = m.split("source=")[1].split(",")[0]
print(json.dumps({
    "databases": inside.get(${JSON.stringify(databases)}),
    "cloned": sorted(t for t, src in inside.items() if "/box/private/" in src),
}))
`, { BROKER_CONFIG_DIR: dir, HOME: dir });

  const got = JSON.parse(out);
  // Mounted as a DIRECTORY, at the same path inside as out: the harness is
  // pointed at it by its own variable, and a directory can be written in,
  // added to, and — when a database is damaged — have that file renamed out of
  // the way. A database mounted as a file cannot be renamed at all, and the
  // harness that tries refuses to start: "Resource busy".
  assert.equal(got.databases, databases, "this window's databases come in at their own path");
  assert.deepEqual(got.cloned, [], "and nothing is cloned — there is nothing shared left to clone");
});

test("state a box must not share can be keyed to the window", async (t) => {
  // A box's name is the same in every window, so a directory named after the
  // box is one directory for all of them. Measured here as thirteen boxes
  // writing into a single runner state, where one run's teardown deleted
  // another's job files mid-run.
  const out = engine(`
import json, os
from broker.box import paths

os.environ["HERDR_PANE_ID"] = "wM:p8"
first = paths.expand("~/.cache/box/{window}/state")
key_one = paths.window_key()

os.environ["HERDR_PANE_ID"] = "wM:pK"
second = paths.expand("~/.cache/box/{window}/state")

os.environ.pop("HERDR_PANE_ID", None)
print(json.dumps({
    "first": first,
    "second": second,
    "differ": first != second,
    "key_not_empty": bool(key_one),
    # A path without the placeholder is untouched: every other box keeps
    # sharing what it was already sharing.
    "plain": paths.expand("~/.cache/box/state"),
    "no_braces_left": "{window}" not in first,
}))
`);
  const got = JSON.parse(out);
  assert.equal(got.differ, true, "two windows must not land on one directory");
  assert.equal(got.key_not_empty, true, "an empty key would rebuild the shared path");
  assert.equal(got.no_braces_left, true);
  assert.ok(got.plain.endsWith("/.cache/box/state"), "paths without the placeholder are untouched");
});

test("a pane keeps its own key, and without one the workspace key is used", async (t) => {
  // Measured on finik, 15 December: seven codex processes, each its own process
  // group and not one with a pane, all keyed to the same workspace and so to
  // ONE database set. Seven writers on a 26.9 GB SQLite file, which is what one
  // set per window exists to prevent.
  const out = engine(`
import json, os
from broker.box import paths
from broker.providers import codex_db

os.environ.pop("HERDR_PANE_ID", None)
os.environ["HERDR_WORKSPACE_ID"] = "wM"
paneless_window = paths.window_key()
paneless_db = codex_db._db_key()

os.environ["HERDR_PANE_ID"] = "wM:p8"
pane_window = paths.window_key()
pane_db = codex_db._db_key()

os.environ.pop("HERDR_PANE_ID", None)
os.environ.pop("HERDR_WORKSPACE_ID", None)
print(json.dumps({
    "paneless_window": paneless_window,
    "paneless_db": paneless_db,
    "pane_window": pane_window,
    "pane_db": pane_db,
    "group": "pgid-%d" % os.getpgrp(),
}))
`);
  const got = JSON.parse(out);
  // Every case lands on the workspace key, pane or no pane. That is the thing
  // this test used to forbid, and it is back on purpose.
  assert.ok(got.paneless_window, "a workspace alone still answers window_key");
  assert.equal(got.paneless_db, got.paneless_window,
               "without a pane the set is keyed by the workspace");
  assert.notEqual(got.paneless_db, got.group,
               "NOT by the process group: that cost 2.6 GiB a process, measured");
  assert.equal(got.pane_db, got.pane_window, "a pane keeps the window key, hash and all");
});

// The hazard the workspace key leaves, written down so nobody has to measure it
// twice. Seven paneless codex processes on finik, 15 December, every one in its
// own process group and none with a pane, all resolved to ONE key and so to one
// set - seven writers on a 26.9 GB SQLite file.
//
// Keying by process group fixed that and cost more than it saved: one clone of
// the window's databases per process, and a clone is free only until something
// writes. Measured on finik with it live, 08:31 to 08:50 on 16 December: 33
// sets became 53 and the volume went from 667 GiB used to 701, about 2.6 GiB a
// set. The remaining 199 GiB would have gone in under two hours, and a full
// disk corrupts every live set at once.
//
// So the real fix is a set that is cheap to own, not one copy per process. Until
// then this test records what is wrong rather than pretending it is right.
test("paneless processes share one set, which is the known hazard, not a feature", async (t) => {
  const dir = await temp(t);
  const out = engine(`
import json, os
from broker.box import paths
from broker.providers import codex_db
os.environ["HERDR_WORKSPACE_ID"] = "w1"
os.environ.pop("HERDR_PANE_ID", None)
print(json.dumps({
    "first": codex_db._db_key(),
    "group": "pgid-%d" % os.getpgrp(),
}))
`, { HOME: dir, BROKER_REAL_HOME: dir });
  const got = JSON.parse(out);
  assert.notEqual(got.first, got.group,
                  "the set is not separated per process, and the cost of doing so is why");
});

test("a file the harness will not open through a link gets a second name instead", async (t) => {
  const dir = await temp(t);
  const canonical = path.join(dir, ".codex");
  const profile = path.join(dir, ".codex-other");
  await fs.mkdir(canonical, { recursive: true });
  // The profile directory exists before this runs: the broker makes it when it
  // writes the account's own credentials into it.
  await fs.mkdir(profile, { recursive: true });
  await fs.writeFile(path.join(canonical, ".credentials.json"), '{"ntk":"x"}');
  await fs.writeFile(path.join(canonical, "config.toml"), "");

  const out = engine(`
import json, os
from broker import layout
from broker.providers import codex
codex.CANONICAL_HOME = ${JSON.stringify(canonical)}
layout.prepare(codex, ${JSON.stringify(profile)})

creds = os.path.join(${JSON.stringify(profile)}, ".credentials.json")
conf = os.path.join(${JSON.stringify(profile)}, "config.toml")
print(json.dumps({
    "creds_is_symlink": os.path.islink(creds),
    "same_file": os.stat(creds).st_ino == os.stat(os.path.join(${JSON.stringify(canonical)}, ".credentials.json")).st_ino,
    "conf_is_symlink": os.path.islink(conf),
}))
`, { HOME: dir });

  const seen = JSON.parse(out);
  // Not a symlink: this harness refuses to open its token file through one and
  // reports "too many levels of symbolic links" for a single link.
  assert.equal(seen.creds_is_symlink, false);
  // But still ONE file — copies would drift, and OAuth rotates the refresh
  // token, so the profile that refreshed last would strand all the others.
  assert.equal(seen.same_file, true);
  // Everything else is shared the ordinary way.
  assert.equal(seen.conf_is_symlink, true);
});

test("a dead window's databases are swept, a live or recent one is not", async (t) => {
  // Every scripted run of the harness is a new process group, so it got its own
  // seeded copy and nothing took it away: 199 of them, 71 GB, on one host.
  const base = await temp(t);
  const out = engine(`
import json, os, subprocess, time
from broker.providers import codex_db

base = ${JSON.stringify(base)}
gone = subprocess.Popen(["sleep", "30"], start_new_session=True)
dead = gone.pid
gone.kill(); gone.wait()

def make(name, age):
    path = os.path.join(base, name)
    os.makedirs(path)
    f = os.path.join(path, "logs_2.sqlite")
    open(f, "w").write("x")
    then = time.time() - age
    os.utime(f, (then, then)); os.utime(path, (then, then))

make("pgid-%d" % dead, 3600)            # dead and old: goes
make("pgid-%d" % os.getpgrp(), 3600)    # this group is alive: stays
make("pgid-999999999", 5)               # dead but just written: stays
make("pane-w1", 3600)                   # pane-keyed: never ours to sweep
make("pgid-own", 3600)                  # not a number: left alone
codex_db._sweep_dead_windows(base, os.path.join(base, "pgid-1"))
print(json.dumps(sorted(os.listdir(base))))
print(json.dumps("pgid-%d" % dead))
`);
  const [left, dead] = out.trim().split("\n").map((l) => JSON.parse(l));
  assert.ok(!left.includes(dead), "the dead old window is swept");
  assert.equal(left.length, 4, `the other four stay: ${left}`);
});

// The test above made its pane-keyed set one hour old and called it "never ours
// to sweep". The threshold is five DAYS, so that assertion never ran against
// the branch it described, and the branch took pane-keyed sets too. Measured on
// finik, 16 December: the oldest pane-keyed set stood at 106 hours against 120,
// about fourteen hours from being removed while its pane still existed.
test("a pane's databases survive old age, however long nobody opened that window", async (t) => {
  const base = await temp(t);
  const out = engine(`
import json, os, subprocess, time
from broker.providers import codex_db

base = ${JSON.stringify(base)}
gone = subprocess.Popen(["sleep", "30"], start_new_session=True)
dead = gone.pid
gone.kill(); gone.wait()

def make(name, age):
    path = os.path.join(base, name)
    os.makedirs(path)
    f = os.path.join(path, "logs_2.sqlite")
    open(f, "w").write("x")
    then = time.time() - age
    os.utime(f, (then, then)); os.utime(path, (then, then))

old = codex_db.SWEEP_OLD_S + 86400     # a day past the age threshold
make("714c2ed4", old)                  # pane-keyed and very old: MUST stay
make("pgid-%d" % dead, old)            # dead group, same age: goes
codex_db._sweep_dead_windows(base, os.path.join(base, "pgid-1"))
print(json.dumps(sorted(os.listdir(base))))
print(json.dumps(["714c2ed4", "pgid-%d" % dead, codex_db.SWEEP_OLD_S]))
`);
  const [left, [pane, deadSet, threshold]] = out.trim().split("\n").map((l) => JSON.parse(l));
  assert.ok(threshold >= 86400, "the threshold is in days, so the ages above mean something");
  assert.ok(left.includes(pane),
            "a pane's history is the only copy of that window and is not swept by age");
  assert.ok(!left.includes(deadSet),
            "a set whose process group is gone still goes, so growth stays bounded");
});
