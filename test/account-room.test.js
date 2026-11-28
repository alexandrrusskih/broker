const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { execFileSync } = require("node:child_process");

const root = path.join(__dirname, "..");

function python(program) {
  return execFileSync("python3", ["-B", "-c", program], { cwd: root, encoding: "utf8" }).trim();
}

test("an account nobody could measure is not an account with room", () => {
  const program = `
import sys
sys.path.insert(0, 'lib/wrappers')
from broker import accounts

blank = accounts.stub('blank')
assert blank['used'] is None
assert not accounts.measured(blank)
assert not accounts.has_room({}, blank)

# A number is a measurement.
counted = accounts.stub('counted'); counted['used'] = 10
assert accounts.measured(counted) and accounts.has_room({}, counted)

# So is "the harness answered and named no limit".
quiet = accounts.stub('quiet'); quiet['below_threshold'] = True
assert accounts.measured(quiet) and accounts.has_room({}, quiet)

# Measured and genuinely low still has no room.
low = accounts.stub('low'); low['used'] = 81
assert accounts.measured(low) and not accounts.has_room({}, low)
print('ok')
`;
  assert.equal(python(program), "ok");
});

test("the pick prefers a measured account over one that did not answer", () => {
  // The finik failure of 28 November: `ar` sat at the seven-day limit, its probe
  // came back blank, and `used or 0` made it the freest of six. The planner lost
  // 83 attempts to it while `otion`, measured at 75%, had room.
  const program = `
import sys
sys.path.insert(0, 'lib/wrappers')
from broker import accounts
from broker.providers import claude

def row(name, **kw):
    r = accounts.stub(name)
    r.update(kw)
    return r

rows = [row('ar'), row('otion', used=75), row('sk', used=81)]
rows.sort(key=accounts.rank)
assert [r['account'] for r in rows] == ['otion', 'sk', 'ar'], [r['account'] for r in rows]

cfg = {'accounts': {'claude': 'sk'}}
assert accounts.would_pick(cfg, claude, rows) == 'otion'

# An unmeasured account is still usable when nothing else answered at all.
blank_only = [row('ar'), row('fsun')]
blank_only.sort(key=accounts.rank)
assert accounts.would_pick(cfg, claude, blank_only) == 'ar'

# A blocked account never outranks an unmeasured one.
with_blocked = [row('ar'), row('fsun', blocked=True, used=100)]
with_blocked.sort(key=accounts.rank)
assert [r['account'] for r in with_blocked] == ['ar', 'fsun']
print('ok')
`;
  assert.equal(python(program), "ok");
});

test("the table does not call an unmeasured account ok", () => {
  const program = `
import sys
sys.path.insert(0, 'lib/wrappers')
from broker import accounts, table

blank = accounts.stub('blank')
assert table.status_of(blank) == 'not measured'
assert table.used_label(blank) == '—'

quiet = accounts.stub('quiet'); quiet['below_threshold'] = True
assert table.status_of(quiet) == 'ok'
assert table.used_label(quiet) == '<75%'

counted = accounts.stub('counted'); counted['used'] = 75
assert table.status_of(counted) == 'ok'

blocked = accounts.stub('blocked'); blocked['blocked'] = True; blocked['used'] = 100
assert table.status_of(blocked) == 'limit reached'
print('ok')
`;
  assert.equal(python(program), "ok");
});

test("a probe tells a busy machine apart from a broken install", () => {
  const program = `
import subprocess, sys
from unittest.mock import patch
sys.path.insert(0, 'lib/wrappers')
from broker import run
from broker.providers import claude_probe

auth = {'claudeAiOauth': {'accessToken': 'synthetic'}}

# No binary at all: every account carrying this answer is unusable, and an
# error keeps it out of the pick instead of queueing it behind the measured.
with patch.object(run, 'real_bin', lambda provider: None):
    row = claude_probe._measure('acct', auth, None)
assert row['error'] and 'cannot find' in row['error'], row

# A probe that ran out of time leaves the row unmeasured, not failed: if every
# probe on a loaded host timed out, an error would stop all work.
def slow(*args, **kwargs):
    raise subprocess.TimeoutExpired(cmd='claude', timeout=60)

with patch.object(run, 'real_bin', lambda provider: '/bin/echo'), \\
     patch.object(subprocess, 'run', slow):
    row = claude_probe._measure('acct', auth, None)
assert row.get('error') is None, row
assert row['used'] is None and not row.get('below_threshold'), row

# A probe that could not be launched at all is an error.
def broken(*args, **kwargs):
    raise OSError('exec format error')

with patch.object(run, 'real_bin', lambda provider: '/bin/echo'), \\
     patch.object(subprocess, 'run', broken):
    row = claude_probe._measure('acct', auth, None)
assert row['error'] and 'could not run' in row['error'], row
print('ok')
`;
  assert.equal(python(program), "ok");
});
