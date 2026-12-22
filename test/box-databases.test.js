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

// The case the test above does NOT cover, and the one that actually happened.
//
// That test sets HERDR_WORKSPACE_ID before it asserts "not the process group".
// With a workspace id the key never COULD be the group, so the assertion holds
// and guards nothing. The expensive case is the one with no pane AND no
// workspace id AND no agentbus home, where identity_key() returns "" and
// window_key() falls back to the group. Measured on finik, 19 December: six
// codex processes with no identity, six sets, each holding its own copy of a
// 26 GB thread_history_1.sqlite. Sampling 128 blocks of each with
// F_LOG2PHYS_EXT found 0 shared with the canonical file, so those copies were
// 214 GiB of real disk, not clones. A clone is free only until something
// writes, and SQLite in WAL rewrites pages across the whole file.
//
// So this test pins the fallback itself. It is the hazard's trigger, and it
// must not change without someone deciding that it should.
test("with no identity at all the set IS the process group, which is what costs", async (t) => {
  const dir = await temp(t);
  const out = engine(`
import json, os
from broker import mcpbridge
from broker.box import paths
from broker.providers import codex_db

# Every variable identity_key reads, gone. This is a codex started outside
# herdr: no pane, no workspace, no bus.
for name in mcpbridge.IDENTITY_ENV:
    os.environ.pop(name, None)
bare_identity = mcpbridge.identity_key()
bare_window = paths.window_key()
bare_db = codex_db._db_key()

# One variable is enough to leave the fallback, and that is the cheap way out.
os.environ["HERDR_WORKSPACE_ID"] = "w-shared"
named_db = codex_db._db_key()

print(json.dumps({
    "bare_identity": bare_identity,
    "bare_window": bare_window,
    "bare_db": bare_db,
    "group": "pgid-%d" % os.getpgrp(),
    "named_db": named_db,
}))
`, { HOME: dir, BROKER_REAL_HOME: dir });
  const got = JSON.parse(out);
  assert.equal(got.bare_identity, "", "with none of those variables there is no identity");
  assert.equal(got.bare_window, got.group,
               "and then the window IS the process group, by the fallback in window_key");
  assert.equal(got.bare_db, got.group,
               "so the database set is per PROCESS: six processes, six copies of 26 GB");
  // The way out, so the fix is pinned next to the defect it fixes.
  assert.notEqual(got.named_db, got.group,
                  "one shared workspace id collapses those sets into one");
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

// Which sets the floor-triggered sweep may take, and which it must never touch.
//
// _sweep_for_room checked the process group for a "pgid-" name and let every
// OTHER name reach the candidate list unchecked. The canonical set is such a
// name, and it is the file every window clones FROM: taking it frees nothing in
// the clones and costs the next start a rebuild from every rollout on disk.
// Measured on finik, 20 December: twelve sets at the time, the canonical one
// the largest, and the floor about to be crossed by short runs that nothing was
// collecting. Nothing caught this, because nothing tested it.
test("the floor sweep takes only a pgid set whose group is confirmed gone", async (t) => {
  const dir = await temp(t);
  const out = engine(`
import json, os, subprocess
from broker.providers import codex_db

base = os.path.join(${JSON.stringify(dir)}, "codex-db")
os.makedirs(base)

def mkset(name):
    path = os.path.join(base, name)
    os.makedirs(path)
    with open(os.path.join(path, "thread_history_1.sqlite"), "w") as fh:
        fh.write("x")
    return path

# This window's own set. Excluded by name, and that already worked.
own = mkset("pgid-%d" % os.getpgrp())

# A group that really is gone: start one in its own group, let it exit, reap it.
done = subprocess.Popen(["true"], start_new_session=True)
done.wait()
dead = mkset("pgid-%d" % done.pid)

# A group that really is alive, and is not ours.
busy = subprocess.Popen(["sleep", "30"], start_new_session=True)
alive = mkset("pgid-%d" % busy.pid)

# The canonical set: a digest, not a group. This is the one that was unprotected.
canonical = mkset("30d9d867")
# A name this code cannot parse. Not a dead group - an unknown.
unknown = mkset("pgid-abc")

# Put the floor above any real free space, so the sweep actually runs and keeps
# going: it stops only when free >= floor, which here never happens.
os.environ["BROKER_CODEX_DB_FLOOR_GB"] = "999999999"
try:
    codex_db._sweep_for_room(base, own)
finally:
    busy.terminate()
    busy.wait()

print(json.dumps({
    "own": os.path.isdir(own),
    "dead": os.path.isdir(dead),
    "alive": os.path.isdir(alive),
    "canonical": os.path.isdir(canonical),
    "unknown": os.path.isdir(unknown),
}))
`, { HOME: dir, BROKER_REAL_HOME: dir });
  const got = JSON.parse(out);
  assert.equal(got.dead, false, "a pgid set whose group is gone is what this sweep is for");
  assert.equal(got.own, true, "this window's own set is never taken");
  assert.equal(got.alive, true, "a group that still exists keeps its set");
  // The two the old code would have taken.
  assert.equal(got.canonical, true,
               "the canonical set is not a window, and the clones do not survive its removal");
  assert.equal(got.unknown, true,
               "a name this code cannot check is kept, because unknown is not the same as gone");
});

// A set reached through a link is not this sweep's to take. os.path.isdir says
// yes for a link to a directory, so the old shape let one into the candidate
// list; rmtree then refuses a symlink, the error is ignored, and the sweep
// announces a removal that did not happen while the free space never moves.
test("the floor sweep does not follow a link out of the pool", async (t) => {
  const dir = await temp(t);
  const out = engine(`
import json, os, subprocess
from broker.providers import codex_db
from broker import out

base = os.path.join(${JSON.stringify(dir)}, "codex-db")
os.makedirs(base)
outside = os.path.join(${JSON.stringify(dir)}, "elsewhere")
os.makedirs(outside)
with open(os.path.join(outside, "thread_history_1.sqlite"), "w") as fh:
    fh.write("x")

own = os.path.join(base, "pgid-%d" % os.getpgrp())
os.makedirs(own)

# A link named exactly like a group that really is gone.
done = subprocess.Popen(["true"], start_new_session=True)
done.wait()
link = os.path.join(base, "pgid-%d" % done.pid)
os.symlink(outside, link)

said = []
out.warn = lambda message: said.append(message)
os.environ["BROKER_CODEX_DB_FLOOR_GB"] = "999999999"
codex_db._sweep_for_room(base, own)

print(json.dumps({
    "link": os.path.islink(link),
    "target": os.path.isfile(os.path.join(outside, "thread_history_1.sqlite")),
    "took": [m for m in said if m.startswith("  took")],
}))
`, { HOME: dir, BROKER_REAL_HOME: dir });
  const got = JSON.parse(out);
  assert.equal(got.link, true, "the link itself stays");
  assert.equal(got.target, true, "and so does whatever it pointed at");
  assert.deepEqual(got.took, [], "and the sweep claims no removal it did not make");
});

// The list is built before the sort and before every earlier removal, so the
// answer that put a set on it is already old by the time the set is taken. A
// group number is reused: the kernel hands it to a new process once the old one
// is reaped. Asking once is asking about a moment that has passed.
test("the floor sweep asks about the group again, immediately before it removes", async (t) => {
  const dir = await temp(t);
  const out = engine(`
import json, os, subprocess
from broker.providers import codex_db

base = os.path.join(${JSON.stringify(dir)}, "codex-db")
os.makedirs(base)

def mkset(name):
    path = os.path.join(base, name)
    os.makedirs(path)
    with open(os.path.join(path, "thread_history_1.sqlite"), "w") as fh:
        fh.write("x")
    return path

own = mkset("pgid-%d" % os.getpgrp())
done = subprocess.Popen(["true"], start_new_session=True)
done.wait()
dead = mkset("pgid-%d" % done.pid)

# Gone when the list was built, somebody's again by the time it is taken.
real = codex_db._confirmed_gone
asked = []

def again(name):
    asked.append(name)
    return None if asked.count(name) > 1 else real(name)

codex_db._confirmed_gone = again
os.environ["BROKER_CODEX_DB_FLOOR_GB"] = "999999999"
try:
    codex_db._sweep_for_room(base, own)
finally:
    codex_db._confirmed_gone = real

print(json.dumps({
    "dead": os.path.isdir(dead),
    "asked": asked.count(os.path.basename(dead)),
}))
`, { HOME: dir, BROKER_REAL_HOME: dir });
  const got = JSON.parse(out);
  assert.equal(got.asked, 2, "the group is checked when listed and again when taken");
  assert.equal(got.dead, true, "a set whose group came back is left where it is");
});

// The age branch of _sweep_dead_windows ran rmtree before the process group was
// ever checked, so a window that is RUNNING but has written nothing for five
// days lost its databases underneath itself. Found by finik/pm, 22 December,
// reading the backport diff.
test("a live window keeps its databases however long it has been quiet", async (t) => {
  const base = await temp(t);
  const out = engine(`
import json, os, subprocess, time
from broker.providers import codex_db

base = ${JSON.stringify(base)}

def make(name, age):
    path = os.path.join(base, name)
    os.makedirs(path)
    f = os.path.join(path, "logs_2.sqlite")
    open(f, "w").write("x")
    then = time.time() - age
    os.utime(f, (then, then)); os.utime(path, (then, then))
    return path

old = codex_db.SWEEP_OLD_S + 86400

# A group that really is alive, with a set nobody has written for six days.
busy = subprocess.Popen(["sleep", "30"], start_new_session=True)
alive = make("pgid-%d" % busy.pid, old)

# A dead group of the same age, to show the sweep did run.
gone = subprocess.Popen(["sleep", "30"], start_new_session=True)
dead_pid = gone.pid
gone.kill(); gone.wait()
dead = make("pgid-%d" % dead_pid, old)

try:
    codex_db._sweep_dead_windows(base, os.path.join(base, "pgid-1"))
finally:
    busy.terminate()
    busy.wait()

print(json.dumps({"alive": os.path.isdir(alive), "dead": os.path.isdir(dead)}))
`);
  const got = JSON.parse(out);
  assert.equal(got.alive, true,
               "a running window's set is not taken by age: age never says whose it is");
  assert.equal(got.dead, false, "and a gone group's set still goes, so the sweep did run");
});

// A name is not a number because int() can read it. "pgid-007" and "pgid-+5"
// are five and seven to int() and names this code did not write; "pgid-0" is
// OUR OWN group, which always exists; and a number past pid_t raises
// OverflowError, which is not an OSError and would have left this sweep
// through the top, taking the window's start with it.
test("only a canonical positive group number is a group at all", async (t) => {
  const base = await temp(t);
  const out = engine(`
import json, os, subprocess, time
from broker.providers import codex_db

base = ${JSON.stringify(base)}

def make(name):
    path = os.path.join(base, name)
    os.makedirs(path)
    f = os.path.join(path, "logs_2.sqlite")
    open(f, "w").write("x")
    then = time.time() - (codex_db.SWEEP_OLD_S + 86400)
    os.utime(f, (then, then)); os.utime(path, (then, then))
    return name

odd = [make(n) for n in ("pgid-007", "pgid-+5", "pgid-0", "pgid--1", "pgid-5 ",
                         "pgid-99999999999999999999", "pgid-", "pgid-abc")]

gone = subprocess.Popen(["sleep", "30"], start_new_session=True)
dead_pid = gone.pid
gone.kill(); gone.wait()
dead = make("pgid-%d" % dead_pid)

raised = None
try:
    codex_db._sweep_dead_windows(base, os.path.join(base, "pgid-1"))
    codex_db._sweep_for_room(base, os.path.join(base, "pgid-1"))
except BaseException as exc:
    raised = "%s: %s" % (type(exc).__name__, exc)

print(json.dumps({
    "raised": raised,
    "kept": sorted(n for n in odd if os.path.isdir(os.path.join(base, n))),
    "odd": sorted(odd),
    "dead": os.path.isdir(os.path.join(base, dead)),
}))
`);
  const got = JSON.parse(out);
  assert.equal(got.raised, null, "a number past pid_t must not leave the sweep");
  assert.deepEqual(got.kept, got.odd, "every name this code cannot vouch for is kept");
  assert.equal(got.dead, false, "the one real dead group still goes");
});

test("the age sweep asks about the group again, immediately before it removes", async (t) => {
  const dir = await temp(t);
  const out = engine(`
import json, os, subprocess, time
from broker.providers import codex_db

base = os.path.join(${JSON.stringify(dir)}, "codex-db")
os.makedirs(base)

def mkset(name, age):
    path = os.path.join(base, name)
    os.makedirs(path)
    inner = os.path.join(path, "thread_history_1.sqlite")
    with open(inner, "w") as fh:
        fh.write("x")
    old = time.time() - age
    os.utime(inner, (old, old))
    os.utime(path, (old, old))
    return path

own = mkset("pgid-%d" % os.getpgrp(), 0)
done = subprocess.Popen(["true"], start_new_session=True)
done.wait()
# Quiet for well past the ten minutes the branch waits for.
dead = mkset("pgid-%d" % done.pid, codex_db.SWEEP_AFTER_S * 4)

# Gone when the loop asked, somebody's again by the time it would remove. The
# walk that measures age sits between those two moments.
real = codex_db._confirmed_gone
asked = []

def again(name):
    asked.append(name)
    return None if asked.count(name) > 1 else real(name)

codex_db._confirmed_gone = again
try:
    codex_db._sweep_dead_windows(base, own)
finally:
    codex_db._confirmed_gone = real

print(json.dumps({
    "dead": os.path.isdir(dead),
    "own": os.path.isdir(own),
    "asked": asked.count(os.path.basename(dead)),
}))
`, { HOME: dir, BROKER_REAL_HOME: dir });
  const got = JSON.parse(out);
  assert.equal(got.asked, 2, "the group is checked when listed and again when taken");
  assert.equal(got.dead, true, "a group that came back keeps its databases");
  assert.equal(got.own, true, "this window's own set is never a candidate");
});

test("a set whose window lock is held is never taken, however dead it looks", async (t) => {
  const dir = await temp(t);
  const out = engine(`
import fcntl, json, os, subprocess, time
from broker.providers import codex_db

base = os.path.join(${JSON.stringify(dir)}, "codex-db")
os.makedirs(base)

def mkset(name):
    path = os.path.join(base, name)
    os.makedirs(path)
    with open(os.path.join(path, "thread_history_1.sqlite"), "w") as fh:
        fh.write("x")
    return path

own = mkset("pgid-%d" % os.getpgrp())
# A group that really is gone, so every other check says "take it".
done = subprocess.Popen(["true"], start_new_session=True)
done.wait()
dead = mkset("pgid-%d" % done.pid)

# Somebody is inside all the same, and says so the only way that cannot lie.
holder = codex_db.hold_own(dead)
assert holder is not None

allowed, held = codex_db._may_take(base, os.path.basename(dead), own)
print(json.dumps({
    "allowed": allowed,
    "handed_a_lock": held is not None,
    "group_says_gone": codex_db._confirmed_gone(os.path.basename(dead)) is not None,
}))
`, { HOME: dir, BROKER_REAL_HOME: dir });
  const got = JSON.parse(out);
  assert.equal(got.group_says_gone, true, "the group really is gone, so only the lock can save it");
  assert.equal(got.allowed, false, "a held lock keeps the set whatever the group says");
  assert.equal(got.handed_a_lock, false, "nothing is handed back for a set that stays");
});

test("a set with no lock file is still judged by its process group", async (t) => {
  const dir = await temp(t);
  const out = engine(`
import json, os, subprocess
from broker.providers import codex_db

base = os.path.join(${JSON.stringify(dir)}, "codex-db")
os.makedirs(base)

def mkset(name):
    path = os.path.join(base, name)
    os.makedirs(path)
    with open(os.path.join(path, "thread_history_1.sqlite"), "w") as fh:
        fh.write("x")
    return path

own = mkset("pgid-%d" % os.getpgrp())
done = subprocess.Popen(["true"], start_new_session=True)
done.wait()
dead = mkset("pgid-%d" % done.pid)          # no lock file: an older window
# A group that really exists: a session leader IS its own group, which a bare
# parent pid is not. Using os.getppid() here asked about a group nobody had.
living = subprocess.Popen(["sleep", "30"], start_new_session=True)
alive = mkset("pgid-%d" % living.pid)       # no lock file, group still there

try:
    dead_ok, _h1 = codex_db._may_take(base, os.path.basename(dead), own)
    alive_ok, _h2 = codex_db._may_take(base, os.path.basename(alive), own)
finally:
    living.terminate()
    living.wait()
print(json.dumps({
    "locks": [os.path.exists(codex_db._lock_path(base, os.path.basename(p)))
              for p in (dead, alive)],
    "dead_ok": dead_ok,
    "alive_ok": alive_ok,
}))
`, { HOME: dir, BROKER_REAL_HOME: dir });
  const got = JSON.parse(out);
  assert.deepEqual(got.locks, [false, false], "neither set has a lock, which is the point");
  assert.equal(got.dead_ok, true, "an older set whose group is gone is still taken");
  assert.equal(got.alive_ok, false, "an older set whose group lives is still kept");
});

test("a set is detached from its name before it is deleted", async (t) => {
  const dir = await temp(t);
  const out = engine(`
import json, os, subprocess
from broker.providers import codex_db

base = os.path.join(${JSON.stringify(dir)}, "codex-db")
os.makedirs(base)

def mkset(name):
    path = os.path.join(base, name)
    os.makedirs(path)
    with open(os.path.join(path, "thread_history_1.sqlite"), "w") as fh:
        fh.write("x")
    return path

own = mkset("pgid-%d" % os.getpgrp())
done = subprocess.Popen(["true"], start_new_session=True)
done.wait()
name = "pgid-%d" % done.pid
dead = mkset(name)
# A lock nobody holds, in the place the agreement actually lives: beside the
# pool, not inside the set. Inside is what defeated the first version.
os.makedirs(os.path.join(base, codex_db.LOCK_DIR), exist_ok=True)
open(codex_db._lock_path(base, name), "w").close()
inside = os.path.exists(os.path.join(dead, "window.lock"))

took = codex_db._take_set(base, name, own)
leftovers = [n for n in os.listdir(base) if n.startswith(codex_db.GOING_PREFIX)]
print(json.dumps({
    "took": took,
    "lock_inside_the_set": inside,
    "name_is_free": not os.path.exists(dead),
    "nothing_detached_left": leftovers == [],
    "own_untouched": os.path.isdir(own),
}))
`, { HOME: dir, BROKER_REAL_HOME: dir });
  const got = JSON.parse(out);
  assert.equal(got.lock_inside_the_set, false, "the agreement is never inside what gets deleted");
  assert.equal(got.took, true, "an unheld lock means the window is gone");
  assert.equal(got.name_is_free, true, "the name is free at once, so a new window gets a clean set");
  assert.equal(got.nothing_detached_left, true, "and the detached copy is gone too");
  assert.equal(got.own_untouched, true, "this window's own set is never a candidate");
});

test("a lock file replaced under the sweep is not judged this round", async (t) => {
  const dir = await temp(t);
  const out = engine(`
import json, os, subprocess
from broker.providers import codex_db

base = os.path.join(${JSON.stringify(dir)}, "codex-db")
os.makedirs(base)
path = os.path.join(base, "pgid-%d" % 999999)
os.makedirs(path)
os.makedirs(os.path.join(base, codex_db.LOCK_DIR), exist_ok=True)
target = codex_db._lock_path(base, os.path.basename(path))
open(target, "w").close()

real = codex_db._same_file
# The file is swapped between the lock and the inode check, which is the race
# measured on 22 December: a held lock does not protect a PATH.
def swapped(handle, where):
    return False

codex_db._same_file = swapped
try:
    empty, held = codex_db._nobody_inside(path)
finally:
    codex_db._same_file = real
print(json.dumps({"empty": empty, "held": held is not None}))
`, { HOME: dir, BROKER_REAL_HOME: dir });
  const got = JSON.parse(out);
  assert.equal(got.empty, false, "a file that was replaced cannot be claimed empty");
  assert.equal(got.held, false, "and no handle is handed out for it");
});

test("no window's databases are swept on a volume this code cannot vouch for", async (t) => {
  const dir = await temp(t);
  const out = engine(`
import json, os
from broker.providers import codex_db

base = os.path.join(${JSON.stringify(dir)}, "codex-db")
os.makedirs(base)
path = os.path.join(base, "pgid-999999")
os.makedirs(path)
with open(os.path.join(path, "thread_history_1.sqlite"), "w") as fh:
    fh.write("x")

real = codex_db._local_volume
codex_db._local_volume = lambda where: False
try:
    allowed = codex_db.sweeps_allowed(base)
finally:
    codex_db._local_volume = real
print(json.dumps({"allowed": allowed, "still_there": os.path.isdir(path)}))
`, { HOME: dir, BROKER_REAL_HOME: dir });
  const got = JSON.parse(out);
  assert.equal(got.allowed, false, "an unknown volume is not swept at all");
  assert.equal(got.still_there, true, "and the set is left exactly where it was");
});

test("the name is already free by the time anything is deleted", async (t) => {
  const dir = await temp(t);
  const out = engine(`
import json, os, shutil, subprocess
from broker.providers import codex_db

base = os.path.join(${JSON.stringify(dir)}, "codex-db")
os.makedirs(os.path.join(base, codex_db.LOCK_DIR))

def mkset(name):
    path = os.path.join(base, name)
    os.makedirs(path)
    with open(os.path.join(path, "thread_history_1.sqlite"), "w") as fh:
        fh.write("x")
    return path

own = mkset("pgid-%d" % os.getpgrp())
done = subprocess.Popen(["true"], start_new_session=True)
done.wait()
name = "pgid-%d" % done.pid
dead = mkset(name)
open(codex_db._lock_path(base, name), "w").close()

# The defect this ordering exists to close: the set used to be deleted IN
# PLACE, so for the length of the rmtree the name still answered while its
# files went. A window starting then landed in a half-removed set.
seen = {}
real = shutil.rmtree

def watch(path, **kw):
    seen["name_free_when_deleting_began"] = not os.path.exists(dead)
    seen["deleting"] = os.path.basename(path).startswith(codex_db.GOING_PREFIX)
    return real(path, **kw)

shutil.rmtree = watch
try:
    codex_db._take_set(base, name, own)
finally:
    shutil.rmtree = real
print(json.dumps(seen))
`, { HOME: dir, BROKER_REAL_HOME: dir });
  const got = JSON.parse(out);
  assert.equal(got.name_free_when_deleting_began, true,
    "the set is detached before a single file goes, so no window can land in it");
  assert.equal(got.deleting, true, "and what is deleted is the detached copy, not the live name");
});

test("the lock directory is never mistaken for a window's set", async (t) => {
  const dir = await temp(t);
  const out = engine(`
import json, os
from broker.providers import codex_db

base = os.path.join(${JSON.stringify(dir)}, "codex-db")
locks = os.path.join(base, codex_db.LOCK_DIR)
os.makedirs(locks)
open(os.path.join(locks, "pgid-1.lock"), "w").close()
going = os.path.join(base, "%spgid-2-99" % codex_db.GOING_PREFIX)
os.makedirs(going)

own = os.path.join(base, "pgid-%d" % os.getpgrp())
os.makedirs(own)

judged = {n: codex_db._may_take(base, n, own)[0]
          for n in (codex_db.LOCK_DIR, os.path.basename(going))}
codex_db._sweep_dead_windows(base, own)
print(json.dumps({
    "judged": judged,
    "locks_there": os.path.isdir(locks),
    "lock_file_there": os.path.isfile(os.path.join(locks, "pgid-1.lock")),
    "detached_there": os.path.isdir(going),
}))
`, { HOME: dir, BROKER_REAL_HOME: dir });
  const got = JSON.parse(out);
  assert.deepEqual(got.judged, { locks: false, ".going-pgid-2-99": false },
    "neither the agreement nor another sweep's work is a candidate");
  assert.equal(got.locks_there, true, "the lock directory survives a sweep");
  assert.equal(got.lock_file_there, true, "and so does the agreement inside it");
  assert.equal(got.detached_there, true, "a detached set belongs to whoever detached it");
});

test("taking a set never removes the lock that other windows agree on", async (t) => {
  const dir = await temp(t);
  const out = engine(`
import json, os, subprocess
from broker.providers import codex_db

base = os.path.join(${JSON.stringify(dir)}, "codex-db")
os.makedirs(os.path.join(base, codex_db.LOCK_DIR))

def mkset(name):
    path = os.path.join(base, name)
    os.makedirs(path)
    with open(os.path.join(path, "thread_history_1.sqlite"), "w") as fh:
        fh.write("x")
    return path

own = mkset("pgid-%d" % os.getpgrp())
done = subprocess.Popen(["true"], start_new_session=True)
done.wait()
name = "pgid-%d" % done.pid
mkset(name)
lock = codex_db._lock_path(base, name)
open(lock, "w").close()
before = os.stat(lock).st_ino

took = codex_db._take_set(base, name, own)

# The window that starts next takes the SAME file, not a new one at the same
# path. Removing the name was the last place this code still split a lock from
# the thing it stands for.
after = os.stat(lock).st_ino if os.path.exists(lock) else None
fresh = os.path.join(base, name)
os.makedirs(fresh)
held = codex_db.hold_own(fresh)
print(json.dumps({
    "took": took,
    "lock_survived": after is not None,
    "same_file": before == after,
    "next_window_held_it": held is not None,
    "locked_inode": os.stat(lock).st_ino == before,
}))
`, { HOME: dir, BROKER_REAL_HOME: dir });
  const got = JSON.parse(out);
  assert.equal(got.took, true, "the dead set still goes");
  assert.equal(got.lock_survived, true, "but the agreement about its name does not");
  assert.equal(got.same_file, true, "and it is the same file, not a new one at the same path");
  assert.equal(got.next_window_held_it, true, "so the next window locks what everyone else looks at");
  assert.equal(got.locked_inode, true, "on the inode the path still names");
});

test("the real start path hands the lock to the harness, and the kernel keeps it", async (t) => {
  const dir = await temp(t);
  // Not a stub of the sequence: harness_env itself claims the set, then the
  // process is handed over with execv exactly as the launcher does it. The
  // question is whether the lock is still held AFTER the handover, by a
  // program that knows nothing about it.
  const out = engine(`
import json, os, subprocess, sys, time
from broker.providers import codex_db

root = ${JSON.stringify(dir)}
base = os.path.join(root, "codex-db")
canonical = os.path.join(root, "canonical")
os.makedirs(base)
os.makedirs(canonical)
codex_db.SQLITE_BASE = base

child = subprocess.Popen([sys.executable, "-I", "-c", """
import os, sys
sys.path.insert(0, %r)
from broker.providers import codex_db
codex_db.SQLITE_BASE = %r
env = {}
codex_db.harness_env(env, %r, "CODEX_HOME")
print(env.get(codex_db.SQLITE_ENV, ""), flush=True)
# The second line comes from the EXEC'D program, not from this one. Checking
# after only the first line asked the question while python still held the
# descriptor in the ordinary way, so the test passed whether or not the
# handover kept it - which is a test that proves nothing.
# "exec" on purpose: without it sh forks sleep and stays, so terminating sh
# leaves the grandchild holding the descriptor - which is the design working,
# and a slow test. One holder makes the release observable.
os.execv("/bin/sh", ["/bin/sh", "-c", "echo handed; exec sleep 20"])
""" % (os.path.join(os.getcwd(), "lib", "wrappers"), base, canonical)],
    stdout=subprocess.PIPE, text=True)
own = child.stdout.readline().strip()
handed = child.stdout.readline().strip()

taken = None
if own:
    name = os.path.basename(own)
    # Somebody else asking the same question the sweep asks.
    empty, handle = codex_db._nobody_inside(own)
    taken = empty
    if handle is not None:
        os.close(handle)
child.terminate()
child.wait()
time.sleep(0.4)
after, handle2 = codex_db._nobody_inside(own) if own else (None, None)
if handle2 is not None:
    os.close(handle2)
print(json.dumps({"own": bool(own), "handed": handed == "handed",
                  "while_alive": taken, "after_exit": after}))
`, { HOME: dir, BROKER_REAL_HOME: dir, CODEX_HOME: dir });
  const got = JSON.parse(out.trim().split("\n").pop());
  assert.equal(got.own, true, "the start path gave the window a set of its own");
  assert.equal(got.handed, true, "and the question below is asked AFTER the handover");
  assert.equal(got.while_alive, false, "and nobody else may take it while the harness runs");
  assert.equal(got.after_exit, true, "the kernel frees it when the last holder is gone");
});
