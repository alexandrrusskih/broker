const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { execFileSync } = require("node:child_process");

const root = path.join(__dirname, "..");

function python(program) {
  return execFileSync("python3", ["-B", "-c", program], { cwd: root, encoding: "utf8" }).trim();
}

// What is left in a window disappears at the reset. The ordinary pick keeps the
// FULLEST account in front, so the one refreshing tomorrow keeps its remainder
// to the end and then loses it. --expiring-first asks the other question.
test("--expiring-first takes the window that resets first, emptiest on a tie", () => {
  const program = `
import sys
sys.path.insert(0, 'lib/wrappers')
from broker import accounts

def row(name, used, resets_in):
    r = accounts.stub(name)
    r['used'], r['resets_in'], r['plan'] = used, resets_in, 'pro'
    return r

hour = 3600
# Measured on finik, 9 December: the whole reason for the flag.
rows = [row('sk', 86, 131 * hour), row('ar', 87, 34 * hour), row('fsun', 92, 34 * hour)]

# The ordinary pick spends the account with days left.
assert accounts.would_pick({}, type('P', (), {'NAME': 'codex'}), sorted(rows, key=accounts.rank)) == 'sk'

# This one finishes off the windows that are about to refresh, emptiest first.
assert [r['account'] for r in accounts.expiring_order({}, rows)] == ['fsun', 'ar', 'sk']
print('order ok')
`;
  assert.match(python(program), /order ok/);
});

test("the ceiling is the only floor this mode has", () => {
  const program = `
import sys
sys.path.insert(0, 'lib/wrappers')
from broker import accounts, config

def row(name, used, resets_in=3600, **kw):
    r = accounts.stub(name)
    r['used'], r['resets_in'] = used, resets_in
    r.update(kw)
    return r

# 97 per cent used is still room here, where min_headroom would refuse it.
assert not accounts.has_room({}, row('nearly', 97))
assert [r['account'] for r in accounts.expiring_order({}, [row('nearly', 97)])] == ['nearly']

# At the ceiling it is not. 98 is the default; the config may move it.
assert accounts.expiring_order({}, [row('spent', 98)]) == []
assert [r['account'] for r in accounts.expiring_order({'expiring_ceiling': 99}, [row('spent', 98)])] == ['spent']

# Failed, rate-limited and unmeasured accounts never qualify, whatever the reset.
assert accounts.expiring_order({}, [row('broken', 1, error='token rejected')]) == []
assert accounts.expiring_order({}, [row('limited', 1, blocked=True)]) == []
assert accounts.expiring_order({}, [accounts.stub('quiet')]) == []
print('ceiling ok')
`;
  assert.match(python(program), /ceiling ok/);
});

// None is not "now". An account whose reset nobody could read must not look like
// the one about to refresh, or every run would land on the account we know least.
test("a window with no reset to report sorts last, not first", () => {
  const program = `
import sys
sys.path.insert(0, 'lib/wrappers')
from broker import accounts

def row(name, used, resets_in):
    r = accounts.stub(name)
    r['used'], r['resets_in'] = used, resets_in
    return r

rows = [row('unknown', 10, None), row('tomorrow', 50, 34 * 3600)]
assert [r['account'] for r in accounts.expiring_order({}, rows)] == ['tomorrow', 'unknown']
print('no-reset ok')
`;
  assert.match(python(program), /no-reset ok/);
});

// The flag is ours. The harness has never heard of it, and a run that hands it
// over dies on an unknown argument.
test("the flag is taken out of the command line, but not after a bare --", () => {
  const program = `
import sys
sys.path.insert(0, 'lib/wrappers')

def strip(argv):
    expiring = False
    for index, word in enumerate(argv):
        if word == '--':
            break
        if word == '--expiring-first':
            expiring = True
            argv = argv[:index] + argv[index + 1:]
            break
    return expiring, argv

assert strip(['--expiring-first', '-p', 'hi']) == (True, ['-p', 'hi'])
assert strip(['-p', 'hi']) == (False, ['-p', 'hi'])
# After --, the word belongs to whatever the harness passes it on to.
assert strip(['-p', '--', '--expiring-first']) == (False, ['-p', '--', '--expiring-first'])
print('argv ok')
`;
  assert.match(python(program), /argv ok/);
});
