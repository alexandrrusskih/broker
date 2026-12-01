const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { execFileSync } = require("node:child_process");

const root = path.join(__dirname, "..");

function python(program) {
  return execFileSync("python3", ["-B", "-c", program], { cwd: root, encoding: "utf8" }).trim();
}

const preamble = `
import sys
sys.path.insert(0, 'lib/wrappers')
from broker.box import start

class Clock:
    """A clock the test owns, so a wait of minutes costs no time."""
    def __init__(self):
        self.now = 0.0
        self.slept = []
    def monotonic(self):
        return self.now
    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

def rig(answers_on=None, budget_env=None):
    """Replace the daemon probe, the clock and the printer."""
    said = []
    tries = []
    def probe(binary):
        tries.append(binary)
        return answers_on is not None and len(tries) >= answers_on
    start._daemon_is_up = probe
    clock = Clock()
    start.time = clock
    start.warn = lambda msg: said.append(msg)
    import os
    os.environ.pop(start.DAEMON_WAIT_ENV, None)
    if budget_env is not None:
        os.environ[start.DAEMON_WAIT_ENV] = budget_env
    return said, tries, clock
`;

test("a daemon that answers now is not waited for", () => {
  const out = python(`${preamble}
said, tries, clock = rig(answers_on=1)
assert start._wait_for_daemon('docker', 'docker') is True
assert len(tries) == 1, tries
assert clock.slept == [], clock.slept
assert said == [], said
print('ok')
`);
  assert.equal(out, "ok");
});

test("the box says what to do before it waits, and waits for the daemon it is told about", () => {
  const out = python(`${preamble}
# The daemon answers on the third probe: the first is the plain check, then two
# inside the wait.
said, tries, clock = rig(answers_on=3)
assert start._wait_for_daemon('docker', 'docker') is True
assert len(tries) == 3, tries
assert clock.slept == [start.DAEMON_POLL, start.DAEMON_POLL], clock.slept
assert len(said) == 2, said
assert 'start Docker Desktop' in said[0], said[0]
assert 'waits up to 180 seconds' in said[0], said[0]
assert 'answers now' in said[1], said[1]
print('ok')
`);
  assert.equal(out, "ok");
});

test("a daemon that never answers ends the wait, and the wait never runs past its budget", () => {
  const out = python(`${preamble}
said, tries, clock = rig(answers_on=None, budget_env='10')
assert start._wait_for_daemon('docker', 'docker') is False
# 10 seconds of budget: three sleeps of three seconds and one of one second.
assert clock.slept == [3, 3, 3, 1], clock.slept
assert clock.now == 10, clock.now
assert len(said) == 1 and 'waits up to 10 seconds' in said[0], said
print('ok')
`);
  assert.equal(out, "ok");
});

test("BROKER_DOCKER_WAIT=0 refuses the wait, and says nothing a caller would repeat", () => {
  const out = python(`${preamble}
said, tries, clock = rig(answers_on=None, budget_env='0')
assert start._wait_for_daemon('docker', 'docker') is False
assert len(tries) == 1, tries
assert clock.slept == [], clock.slept
assert said == [], said
print('ok')
`);
  assert.equal(out, "ok");
});

test("a budget that is not a number falls back to the default and says so", () => {
  const out = python(`${preamble}
said, tries, clock = rig(answers_on=None, budget_env='soon')
assert start._daemon_budget() == start.DAEMON_WAIT
assert len(said) == 1 and 'is not a number' in said[0], said
print('ok')
`);
  assert.equal(out, "ok");
});

test("the wait says the line that starts the box again, before it waits", () => {
  const out = python(`${preamble}
class Provider:
    BIN = 'claude'

# What the caller typed, with the box flag already taken off argv.
again = start._again(Provider, 'ft', ['--resume', 'f5e37a63'])
assert again == 'claude --resume f5e37a63 --box ft', again

said, tries, clock = rig(answers_on=None, budget_env='3')
assert start._wait_for_daemon('docker', 'docker', again) is False
assert len(said) == 2, said
assert 'start Docker Desktop' in said[0], said[0]
assert said[1] == 'if that wait runs out, start this box again with:\\n  claude --resume f5e37a63 --box ft', said[1]
print('ok')
`);
  assert.equal(out, "ok");
});

test("a box name or an argument with a space stays one word in that line", () => {
  const out = python(`${preamble}
class Provider:
    BIN = 'codex'

again = start._again(Provider, 'my box', ['resume', 'a b'])
assert again == "codex resume 'a b' --box 'my box'", again
print('ok')
`);
  assert.equal(out, "ok");
});
