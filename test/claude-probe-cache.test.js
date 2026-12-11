const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { execFileSync } = require("node:child_process");

const root = path.join(__dirname, "..");

function python(program) {
  return execFileSync("python3", ["-B", "-c", program], { cwd: root, encoding: "utf8" }).trim();
}

// Probing claude means STARTING claude: the account's limits are only visible in
// the harness's own event stream. Measured on finik, 11 December: 585 sessions in
// an hour behind about twenty real runs, because the cache was off.
test("a measured row is remembered, and says how old it is", () => {
  const program = `
import sys, tempfile, os
sys.path.insert(0, 'lib/wrappers')
from broker import config
from broker.providers import claude_probe as p

config.CACHE_DIR = tempfile.mkdtemp()

row = {'email': 'a@b', 'plan': 'max', 'used': 42, 'window': 'seven_day',
       'resets_in': 3600, 'blocked': False}
p._write_probe_cache('acct', row)
back = p._read_probe_cache('acct')
assert back is not None, 'a measured row must be remembered'
assert back['used'] == 42 and back['plan'] == 'max'
assert back['age'] == 0, back.get('age')
print('remembered ok')
`;
  assert.match(python(program), /remembered ok/);
});

// The two faults the cache was turned off over.
test("an empty measurement is never written, and a legacy one is ignored", () => {
  const program = `
import sys, json, os, tempfile, time
sys.path.insert(0, 'lib/wrappers')
from broker import config
from broker.providers import claude_probe as p

config.CACHE_DIR = tempfile.mkdtemp()

# Nothing measured, nothing to remember: a busy machine is not a fact about the
# account, and remembering it made a healthy account show dashes.
p._write_probe_cache('acct', {'used': None, 'plan': 'max'})
assert not os.path.exists(p._probe_cache('acct')), 'an empty row must not be written'
assert p._read_probe_cache('acct') is None

# An older broker did write them. One of those must not be believed either.
with open(p._probe_cache('acct'), 'w') as fh:
    json.dump({'at': time.time(), 'row': {'used': None, 'plan': 'max'}}, fh)
assert p._read_probe_cache('acct') is None, 'a legacy empty row must be ignored'
print('empty ok')
`;
  assert.match(python(program), /empty ok/);
});

test("a number older than the TTL is not served", () => {
  const program = `
import sys, json, tempfile, time
sys.path.insert(0, 'lib/wrappers')
from broker import config
from broker.providers import claude_probe as p

config.CACHE_DIR = tempfile.mkdtemp()

fresh = time.time() - (p.PROBE_TTL - 30)
with open(p._probe_cache('acct'), 'w') as fh:
    json.dump({'at': fresh, 'row': {'used': 10, 'plan': 'max'}}, fh)
served = p._read_probe_cache('acct')
assert served is not None and served['age'] >= p.PROBE_TTL - 31

stale = time.time() - (p.PROBE_TTL + 30)
with open(p._probe_cache('acct'), 'w') as fh:
    json.dump({'at': stale, 'row': {'used': 10, 'plan': 'max'}}, fh)
assert p._read_probe_cache('acct') is None
print('ttl ok')
`;
  assert.match(python(program), /ttl ok/);
});

// cheap_only is the path where the caller already named the account and is
// waiting to start: it may read a number, never pay for one.
test("cheap_only answers from the cache and never measures", () => {
  const program = `
import sys, tempfile
sys.path.insert(0, 'lib/wrappers')
from broker import config
from broker.providers import claude_probe as p

config.CACHE_DIR = tempfile.mkdtemp()

assert p.probe_row('acct', {}, cheap_only=True) is None  # nothing cached, say nothing
p._write_probe_cache('acct', {'used': 7, 'plan': 'max'})
got = p.probe_row('acct', {}, cheap_only=True)
assert got is not None and got['used'] == 7
# fresh ignores the cache, so it would have to measure: not called here.
print('cheap ok')
`;
  assert.match(python(program), /cheap ok/);
});
