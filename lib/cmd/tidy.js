// What the broker leaves behind, and how much room is left for it.
//
// Every pool here is the broker's own: containers it started, images it built,
// and the per-window docker stores it mounts. Nothing in a project directory is
// ever touched — those belong to whoever works in them, and a run directory
// that looks finished may be a lane the owner is still reading.
//
// Reporting is the default. Removing is `--remove`. A daemon that deletes on a
// schedule with nobody nearby has to be readable first: run it for a few days
// on the report and look at what it names before letting it act.
"use strict";

const { execFileSync } = require("child_process");
const os = require("os");
const path = require("path");

// Below this, say so loudly. Measured on finik, 8 December: the volume reached
// 100 per cent, and nothing anywhere said so until the machine stopped doing
// useful work — SQLite could not journal, and the container daemon's virtual
// machine died while the application kept answering.
const ROOM_WARN_GB = 50;
// Not age: use. A dangling image has no tag and no container, and a dangling
// volume has no container either — nothing can reach them, and waiting a week
// to say so parked 30 GB on a machine that had just run out of room twice in
// one day. docker refuses to remove anything still in use, so that refusal is
// the second guard and this rule is the first.
//
// The grace period exists for one case only: a build in flight leaves layers
// untagged for as long as it runs, and taking one then would break the build
// that is making them.
const GRACE_HOURS = 1;

function docker(runtime, args) {
  try {
    return execFileSync(runtime, args, { encoding: "utf8", timeout: 60000 }).trim();
  } catch (e) {
    return null;
  }
}

function lines(out) {
  return out ? out.split("\n").filter((l) => l.trim()) : [];
}

// Free space and free inodes on the volume that holds the broker's own pools.
// Both, because the inodes ran out first: 20950 transcript directories of
// single-use sessions took them long before they took the space.
function room(where) {
  const read = (flag) => {
    try {
      const out = execFileSync("df", [flag, where], { encoding: "utf8", timeout: 20000 });
      const row = out.trim().split("\n").pop().split(/\s+/);
      return row;
    } catch (e) {
      return null;
    }
  };
  const space = read("-k");
  const nodes = read("-i");
  return {
    freeGb: space ? Number(space[3]) / (1024 * 1024) : null,
    // `df -i` puts ifree after the percentage column; the position differs by
    // platform, so take the first plausible count rather than a fixed index.
    freeInodes: nodes ? Number(nodes[6] ?? nodes[5]) : null,
  };
}

// Where the engine keeps its own disk, and what that disk really costs.
//
// This is the number that matters on macOS and the one this command had wrong.
// Everything docker reports — images, volumes, build cache — is space INSIDE a
// virtual machine whose disk is one sparse file on the host. Freeing a layer in
// there returns nothing to the host until the image itself shrinks, and the
// image can sit on a different volume entirely.
//
// Measured on 12 December: on one machine the file is
// /Volumes/hdd/docker/DockerDesktop/Docker.raw, 460 GB logical and 47 GB on
// disk, on a volume with 424 GB free, while the broker's own cache is on the
// system volume with 85 GB free. Pruning 17 GB of build cache changed the free
// space of the volume this command was measuring by zero, because none of it
// was ever there.
const ENGINE_DISKS = [
  "Library/Containers/com.docker.docker/Data/vms/0/data/Docker.raw",
  "Library/Containers/com.docker.docker/Data/vms/0/Docker.raw",
  ".docker/desktop/vms/0/data/Docker.raw",
  ".colima/_lima/colima/diffdisk",
  ".orbstack/data.img",
];

function engineDisk() {
  const fs = require("fs");
  for (const rel of ENGINE_DISKS) {
    const path_ = path.join(os.homedir(), rel);
    if (fs.existsSync(path_)) return path_;
  }
  // Docker Desktop may be pointed at another volume. Its own setting says where.
  try {
    const store = path.join(os.homedir(), "Library", "Group Containers",
      "group.com.docker", "settings-store.json");
    const settings = JSON.parse(fs.readFileSync(store, "utf8"));
    const folder = settings.DataFolder || settings.dataFolder;
    if (folder) {
      for (const name of ["Docker.raw", "DockerDesktop/Docker.raw"]) {
        const candidate = path.join(folder, name);
        if (fs.existsSync(candidate)) return candidate;
      }
    }
  } catch (e) {
    // no settings to read, or not Docker Desktop
  }
  return null;
}

// Blocks actually allocated, not the length of a sparse file.
function onDisk(file) {
  try {
    const st = require("fs").statSync(file);
    return (st.blocks * 512) / (1024 * 1024 * 1024);
  } catch (e) {
    return null;
  }
}

function ageDays(iso) {
  const when = Date.parse(iso);
  if (!when) return null;
  return (Date.now() - when) / 86400000;
}

// A container the broker started and that has since stopped. Matched on the
// image, not on the name: docker invents the names, and a box's own name is not
// in them.
function deadBoxes(runtime) {
  const out = docker(runtime, [
    "ps", "-a", "--filter", "status=exited", "--filter", "status=created",
    "--format", "{{.ID}}\t{{.Image}}\t{{.CreatedAt}}\t{{.Names}}",
  ]);
  const found = [];
  for (const line of lines(out)) {
    const [id, image, created, name] = line.split("\t");
    if (!image || !image.startsWith("broker-box")) continue;
    found.push({ id, name, what: image, age: ageDays(created) });
  }
  return found;
}

// An image with no tag and no container. The build leaves one behind every time
// a layer changes, and nothing ever took them away.
function danglingImages(runtime) {
  const out = docker(runtime, [
    "images", "--filter", "dangling=true", "--format", "{{.ID}}\t{{.CreatedAt}}\t{{.Size}}",
  ]);
  const found = [];
  for (const line of lines(out)) {
    const [id, created, size] = line.split("\t");
    const age = ageDays(created);
    if (age === null || age * 24 < GRACE_HOURS) continue;
    found.push({ id, name: id, what: `dangling image, ${size}`, age });
  }
  return found;
}

// The per-window docker store a box with "docker": true mounts at
// /var/lib/docker. It is a NAMED volume, kept on purpose so a test suite does
// not pull Postgres again on every start — so `docker run --rm` never removes
// it, and one stays behind for every window that ever ran. Only the ones no
// container holds, and only once the window is long gone.
function deadBoxVolumes(runtime) {
  const out = docker(runtime, [
    "volume", "ls", "--filter", "dangling=true", "--format", "{{.Name}}",
  ]);
  const found = [];
  for (const name of lines(out)) {
    if (!name.startsWith("broker-box-docker-")) continue;
    const created = docker(runtime, ["volume", "inspect", "-f", "{{.CreatedAt}}", name]);
    const age = created ? ageDays(created) : null;
    if (age === null || age * 24 < GRACE_HOURS) continue;
    found.push({ id: name, name, what: "window docker store", age, kind: "volume" });
  }
  return found;
}

// The build cache: what a build keeps so the next one does not repeat a layer.
// It is not garbage, it is a trade — space for build time — and it is reported
// as its own line because taking it has a cost the other groups do not.
//
// Measured on finik, 12 December: 160 entries, 42.22 GB, of which docker called
// 15.75 GB reclaimable. Two image rebuilds in one evening added nine of those
// gigabytes.
//
// `until` is the same grace as above and it matters more here: a build in
// flight is writing into this cache, and pruning without the filter takes the
// layers it is in the middle of making.
function buildCache(runtime) {
  const out = docker(runtime, ["system", "df", "--format", "{{.Type}}\t{{.Size}}\t{{.Reclaimable}}"]);
  for (const line of lines(out)) {
    const [type, size, reclaimable] = line.split("\t");
    if (type && type.toLowerCase().startsWith("build cache")) return { size, reclaimable };
  }
  return null;
}


function remove(runtime, item) {
  if (item.kind === "volume") return docker(runtime, ["volume", "rm", item.id]) !== null;
  if (item.what.startsWith("dangling image")) {
    return docker(runtime, ["rmi", item.id]) !== null;
  }
  return docker(runtime, ["rm", item.id]) !== null;
}

function say(items, title) {
  if (!items.length) {
    console.log(`  ${title}: nothing`);
    return;
  }
  console.log(`  ${title}: ${items.length}`);
  for (const item of items.slice(0, 10)) {
    const age = item.age === null ? "age unknown" : `${item.age.toFixed(0)}d old`;
    console.log(`    ${item.name}  ${item.what}  ${age}`);
  }
  if (items.length > 10) console.log(`    … and ${items.length - 10} more`);
}

module.exports = function tidy(flags) {
  const runtime = flags.runtime || "docker";
  const acting = Boolean(flags.remove);

  const pools = path.join(os.homedir(), ".cache");
  const left = room(pools);
  const disk = engineDisk();
  const before = disk ? onDisk(disk) : null;
  const stamp = new Date().toISOString().replace("T", " ").slice(0, 19);
  console.log(`broker tidy  ${stamp}  ${acting ? "removing" : "report only"}`);
  if (left.freeGb !== null) {
    console.log(`  free: ${left.freeGb.toFixed(1)} GB` +
      (left.freeInodes !== null ? `, ${left.freeInodes.toLocaleString("en-US")} inodes` : "") +
      `  (volume of ${pools})`);
  }
  if (disk) {
    const own = room(disk);
    console.log(`  engine disk: ${before === null ? "?" : before.toFixed(1) + " GB"} on disk` +
      (own.freeGb !== null ? `, ${own.freeGb.toFixed(1)} GB free on its volume` : "") +
      `\n    ${disk}`);
  } else {
    console.log("  engine disk: not found — the sizes below are inside the engine, not on this disk");
  }
  if (left.freeGb !== null) {
    if (left.freeGb < ROOM_WARN_GB) {
      // The whole reason this runs. Below the line a box still starts, and the
      // person has time to act; the floor that refuses a box is much lower.
      console.log(`  WARNING: under ${ROOM_WARN_GB} GB free. A box refuses to start below 5 GB.`);
    }
  }

  if (docker(runtime, ["version", "--format", "{{.Server.Version}}"]) === null) {
    console.log("  the container daemon does not answer — nothing to look at");
    return;
  }

  const cache = buildCache(runtime);
  if (cache) {
    console.log(`  build cache: ${cache.size}, ${cache.reclaimable} reclaimable`);
  }

  const groups = [
    ["stopped boxes", deadBoxes(runtime)],
    ["unused images", danglingImages(runtime)],
    ["window docker stores nothing holds", deadBoxVolumes(runtime)],
  ];

  let removed = 0;
  for (const [title, items] of groups) {
    say(items, title);
    if (!acting) continue;
    for (const item of items) {
      if (remove(runtime, item)) removed += 1;
      else console.log(`    could not remove ${item.name}`);
    }
  }

  if (!acting) {
    console.log("  nothing was removed. Run `broker tidy --remove` to act on this list.");
    return;
  }
  // After the objects, not before: a layer an unused image still referenced is
  // only free to go once that image has.
  if (cache) {
    const pruned = docker(runtime, ["builder", "prune", "-f", "--filter", `until=${GRACE_HOURS}h`]);
    const said = (pruned || "").split("\n").filter((l) => /Total/.test(l)).pop();
    console.log(`  build cache: ${said ? said.trim() : "nothing to prune"}`);
  }

  console.log(`  removed ${removed}`);
  // What came back on the HOST, which is the engine disk shrinking. The volume
  // the broker's own cache sits on may not be the volume that holds it.
  if (disk && before !== null) {
    const after = onDisk(disk);
    if (after !== null) {
      console.log(`  engine disk: ${after.toFixed(1)} GB on disk ` +
        `(${(before - after).toFixed(1)} GB back)`);
    }
  }
  const after = room(pools);
  if (after.freeGb !== null && left.freeGb !== null) {
    console.log(`  free now: ${after.freeGb.toFixed(1)} GB ` +
      `(${(after.freeGb - left.freeGb).toFixed(1)} GB back on that volume)`);
  }
};
