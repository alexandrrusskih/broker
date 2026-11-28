// A herdr-core terminal (the Herdr Mac app) is a managed terminal too: its box
// reports its chat the way a Herdr pane does, so agntbus can wake it.
const test = require("node:test");
const assert = require("node:assert/strict");
const { temp, engine } = require("./helpers");

const SESSION = "0199aaaa-bbbb-cccc-dddd-eeeeffff0000";
// Nothing of the runner's own Herdr pane may leak in: it would win, or name the window.
const hc = (dir) => ({ HOME: dir, HERDR_PANE_ID: "", HERDR_WORKSPACE_ID: "", AGENTBUS_HOME: "",
  HC_TERMINAL_ID: "t2" });

test("a box in a herdr-core terminal records its chat in the host state", async (t) => {
  const dir = await temp(t);
  const out = engine(`
import json
from broker.box import state, watch
from broker.providers import agy

state.claim("demo", agy, None)
watcher = watch.Watcher("demo", agy, None)
print("PANE", repr(watcher.pane))
watcher.announce("${SESSION}")
entry = json.load(open(state.path("demo")))
print("SESSION", entry["session"], entry["confirmed_by"])
print("WINDOW", entry["window"])
`, hc(dir));
  assert.match(out, /PANE 't2'/);
  // agy names its own chat only once it talks: without the watcher the entry
  // kept "session": null and the bus could not prove whose terminal it was.
  assert.match(out, new RegExp(`SESSION ${SESSION} report`));
  // The window is still the process group: herdr-core numbers terminals per
  // server, so "t2" alone would not tell two of its windows apart.
  assert.match(out, /WINDOW pgid-\d+/);
});

test("a Herdr pane still wins over a terminal it was started inside", async (t) => {
  const dir = await temp(t);
  const out = engine(`
from broker.box import paths
print("TERMINAL", repr(paths.terminal()))
`, { ...hc(dir), HERDR_PANE_ID: "wA:p1" });
  assert.match(out, /TERMINAL 'wA:p1'/);
});
