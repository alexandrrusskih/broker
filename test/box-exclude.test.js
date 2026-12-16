// Docker keeps one host handle per file a container touches inside a bind
// mount and does not release it while the container lives. On 15 December that
// filled finik's system file table and panicked the kernel: 126560 of the
// virtual machine's handles stood under one subtree, .medulla/tester/jobs,
// across 398 job directories, held by agents that never run the tester.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { spawnSync } = require("node:child_process");
const { temp, engine, root } = require("./helpers");

// The command line and the warnings, for a box whose profile is `profile`.
function command(dir, profile) {
  const out = engine(`
import json
from broker import box
from broker.box import boxes, mcp, run, sync
from broker.providers import claude
from broker import config
config.CONFIG_DIR = ${JSON.stringify(path.join(dir, "cfg"))}
print(json.dumps(box.command(claude, "demo", json.loads(${JSON.stringify(JSON.stringify(profile))}),
                             ["-p", "hi"], {"CLAUDE_CODE_OAUTH_TOKEN": "t"})))
`, { HOME: dir, BROKER_REAL_HOME: dir });
  return JSON.parse(out.slice(out.indexOf("[")));
}

// Is this docker argument a mount whose target is exactly `target`? The paths
// nest, so a prefix match would call the cover the project and pass on a line
// that mounts neither.
function mountsAt(part, target) {
  const at = part.indexOf(`target=${target}`);
  if (at === -1) return false;
  const after = part[at + `target=${target}`.length];
  return after === undefined || after === ",";
}

// What is mounted at `target`, and whether it is read-only.
function at(cmd, target) {
  const found = cmd.filter((part, i) => cmd[i - 1] === "--mount" && mountsAt(part, target));
  return found.length ? found[found.length - 1] : undefined;
}

// Where on the line that mount is named.
function indexAt(cmd, target) {
  return cmd.findIndex((part, i) => cmd[i - 1] === "--mount" && mountsAt(part, target));
}

test("an excluded subtree is covered by an empty directory, so the box cannot walk it", async (t) => {
  const dir = await temp(t);
  const project = path.join(dir, "project");
  const jobs = path.join(project, "tester", "jobs");
  await fs.mkdir(jobs, { recursive: true });

  const cmd = command(dir, { rw: [project], exclude: [jobs] });
  const whole = at(cmd, project);
  assert.ok(whole, "the project itself is still mounted");
  assert.ok(!whole.includes("box-empty-dir"), "and mounted as itself, not covered");

  const cover = at(cmd, jobs);
  assert.ok(cover, "the subtree is covered");
  assert.match(cover, /box-empty-dir/, "covered by the blank directory, not by its own contents");
  assert.match(cover, /readonly/,
               "read-only: a write under it fails loudly instead of vanishing with the container");
});

test("the cover lands after the project, so it is not buried under it", async (t) => {
  const dir = await temp(t);
  const project = path.join(dir, "project");
  const jobs = path.join(project, "tester", "jobs");
  await fs.mkdir(jobs, { recursive: true });

  const cmd = command(dir, { rw: [project], exclude: [jobs] });
  const parent = indexAt(cmd, project);
  const cover = indexAt(cmd, jobs);
  assert.ok(parent !== -1, "the project is mounted");
  assert.ok(cover !== -1, "the cover is mounted");
  assert.ok(cover > parent, "the deeper mount is named second");
});

test("excluding a path the box does not mount says so, instead of covering nothing", async (t) => {
  const dir = await temp(t);
  const project = path.join(dir, "project");
  const elsewhere = path.join(dir, "elsewhere", "jobs");
  await fs.mkdir(project, { recursive: true });
  await fs.mkdir(elsewhere, { recursive: true });

  // The warning goes to stderr, which the shared helper lets through to the
  // console instead of returning. This one test needs to READ it, so it runs
  // the engine itself and takes both streams from the same run.
  const both = spawnSync("python3", ["-c", `import sys; sys.path.insert(0, 'lib/wrappers')
import json
from broker import box
from broker.box import boxes, mcp, run, sync
from broker.providers import claude
from broker import config
config.CONFIG_DIR = ${JSON.stringify(path.join(dir, "cfg"))}
print(json.dumps(box.command(claude, "demo",
                             {"rw": [${JSON.stringify(project)}],
                              "exclude": [${JSON.stringify(elsewhere)}]},
                             ["-p", "hi"], {"CLAUDE_CODE_OAUTH_TOKEN": "t"})))
`], {
    cwd: root, encoding: "utf8",
    env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1", HOME: dir, BROKER_REAL_HOME: dir },
  });
  assert.equal(both.status, 0, both.stderr);
  assert.match(both.stderr, /does not mount: nothing is covered/,
               "silence here would let the owner believe a subtree is closed when it is open");
  const cmd = JSON.parse(both.stdout.slice(both.stdout.indexOf("[")));
  assert.equal(at(cmd, elsewhere), undefined, "and nothing is mounted there");
});

test("a box with no exclude list is unchanged", async (t) => {
  const dir = await temp(t);
  const project = path.join(dir, "project");
  await fs.mkdir(project, { recursive: true });
  const cmd = command(dir, { rw: [project] });
  assert.ok(!cmd.some((p) => typeof p === "string" && p.includes("box-empty-dir")),
            "nothing is covered when nothing is asked");
});
