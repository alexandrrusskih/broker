// ~/.claude/projects holds one directory per project ever opened and every
// session transcript in it. Measured on finik, 16 December: 3138 project
// directories, 244051 files and directories inside them, 40 GB - against a
// kern.maxfilesperproc of 245760. Docker holds one host handle per file a
// container touches inside a bind mount, so one walk of that tree very nearly
// exhausts what a single process may hold. It was caught doing exactly that
// twice in four minutes, and the night before it helped panic the kernel.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { temp, engine } = require("./helpers");

function command(dir, profile, cwd = dir) {
  const out = engine(`
import json, os
os.chdir(${JSON.stringify(cwd)})
from broker import box
from broker.box import boxes, mcp, run, sync
from broker.providers import claude
from broker import config
config.CONFIG_DIR = ${JSON.stringify(path.join(dir, "cfg"))}
print(json.dumps(box.command(claude, "demo", json.loads(${JSON.stringify(JSON.stringify(profile))}),
                             ["-p", "hi"], {"CLAUDE_CODE_OAUTH_TOKEN": "t"})))
`, { HOME: dir, BROKER_REAL_HOME: dir });
  return JSON.parse(out);
}

// Every tmpfs target on the line.
function tmpfs(cmd) {
  return cmd.filter((p, i) => cmd[i - 1] === "--tmpfs").map((p) => p.split(":")[0]);
}

// Every bind target on the line.
function binds(cmd) {
  return cmd.filter((p, i) => cmd[i - 1] === "--mount")
            .map((p) => p.match(/target=([^,]+)/)[1]);
}

test("a box gets its own session history and none of the other projects'", async (t) => {
  const dir = await temp(t);
  const project = path.join(dir, "project");
  const history = path.join(dir, ".claude", "projects");
  const mine = path.join(history, project.replace(/\//g, "-"));
  const somebodyElse = path.join(history, "-Users-finik-Projects-crew-runtime-456219e");
  await fs.mkdir(project, { recursive: true });
  await fs.mkdir(mine, { recursive: true });
  await fs.mkdir(somebodyElse, { recursive: true });
  await fs.writeFile(path.join(somebodyElse, "a.jsonl"), "{}\n");

  const cmd = command(dir, { rw: [project] });
  assert.ok(binds(cmd).includes(path.join(dir, ".claude")),
            "the home still travels, so settings and agents are unchanged");
  assert.ok(tmpfs(cmd).includes(history),
            "but the history tree is covered, so the 3137 others cannot be walked");
  assert.ok(binds(cmd).includes(mine),
            "and the box's own project history is mounted back on top of the cover");
  assert.ok(!binds(cmd).includes(somebodyElse),
            "another project's transcripts are not reachable inside the box");
});

test("the cover is writable, so a session outside the given projects does not fail", async (t) => {
  const dir = await temp(t);
  const project = path.join(dir, "project");
  await fs.mkdir(project, { recursive: true });
  await fs.mkdir(path.join(dir, ".claude", "projects"), { recursive: true });

  const cmd = command(dir, { rw: [project] });
  const cover = cmd.find((p, i) =>
    cmd[i - 1] === "--tmpfs" && p.startsWith(path.join(dir, ".claude", "projects") + ":"));
  assert.ok(cover, "the cover is there");
  // The OPTIONS, not the whole string: the temp path holds the word "broker",
  // and "ro" sits inside it. Matching that would have passed on any mount.
  const options = cover.slice(cover.indexOf(":") + 1).split(",");
  assert.ok(!options.includes("ro"),
            "read-only here would make claude fail to write a new project's history");
  assert.ok(options.includes("mode=0700"), "and it is the box's own to write");
});

test("a project with no history yet still gets a place to keep it", async (t) => {
  const dir = await temp(t);
  const project = path.join(dir, "fresh");
  await fs.mkdir(project, { recursive: true });
  await fs.mkdir(path.join(dir, ".claude", "projects"), { recursive: true });

  const cmd = command(dir, { rw: [project] });
  const mine = path.join(dir, ".claude", "projects", project.replace(/\//g, "-"));
  assert.ok(binds(cmd).includes(mine),
            "the directory is made on the host, so the first session is kept, not lost to the tmpfs");
  const made = await fs.stat(mine);
  assert.ok(made.isDirectory());
});

test("nothing is covered when the harness has no history to cover", async (t) => {
  const dir = await temp(t);
  const project = path.join(dir, "project");
  await fs.mkdir(project, { recursive: true });
  // No ~/.claude/projects on this host at all.
  const cmd = command(dir, { rw: [project] });
  assert.ok(!tmpfs(cmd).includes(path.join(dir, ".claude", "projects")),
            "a tree that does not exist is not covered");
});

test("a box over a parent directory keeps the history of the project it starts in", async (t) => {
  const dir = await temp(t);
  const parent = path.join(dir, "Projects");
  const project = path.join(parent, "anki");
  const history = path.join(dir, ".claude", "projects");
  const mine = path.join(history, project.replace(/[^A-Za-z0-9]/g, "-"));
  const sibling = path.join(history, path.join(parent, "other").replace(/[^A-Za-z0-9]/g, "-"));
  await fs.mkdir(project, { recursive: true });
  await fs.mkdir(mine, { recursive: true });
  await fs.mkdir(sibling, { recursive: true });

  const cmd = command(dir, { rw: [parent] }, project);
  assert.equal(cmd[cmd.indexOf("-w") + 1], project, "the box starts in the project");
  assert.ok(binds(cmd).includes(mine), "so --resume finds the session, and a new one is kept");
  assert.ok(!binds(cmd).includes(sibling), "and a sibling project is still not reachable");
});

test("a dot in the path becomes a dash, as the harness writes it", async (t) => {
  const dir = await temp(t);
  const project = path.join(dir, "repo", ".worktrees", "fix.one");
  await fs.mkdir(project, { recursive: true });
  await fs.mkdir(path.join(dir, ".claude", "projects"), { recursive: true });

  const own = binds(command(dir, { rw: [project] }, project))
    .filter((p) => p.startsWith(path.join(dir, ".claude", "projects") + path.sep));
  assert.equal(own.length, 1, "one mount, though the project is also the start directory");
  assert.ok(own[0].endsWith("-repo--worktrees-fix-one"), own[0]);
});
