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

test("a spent plan with credits left is the last choice, not a dead account", () => {
  // Measured on sk, 1 December 2026: the seven_day window reported
  // `status: rejected` at utilization 1 while `overageStatus: allowed` said the
  // usage credits were still spendable, and the probe's own run came back
  // `subtype: success`. Reading only `status` marked that account blocked, so
  // the auto-pick treated a working account as dead.
  const program = `
import sys
sys.path.insert(0, 'lib/wrappers')
from broker import accounts, table
from broker.providers import claude

def row(name, **kw):
    r = accounts.stub(name)
    r.update(kw)
    return r

credits = row('sk', used=100, credits_spendable=True)
subscribed = row('otion', used=40)
dead = row('ar', used=100, blocked=True)

# An account serving on credits is usable, and it is not room: the sticky
# default must leave it rather than spend money while a plan sits unused.
assert not credits['blocked']
assert not accounts.has_room({}, credits)

# Subscription first. Credits only when no plan room is left anywhere.
rows = [credits, dead, subscribed]
rows.sort(key=accounts.rank)
assert [r['account'] for r in rows] == ['otion', 'sk', 'ar'], [r['account'] for r in rows]

cfg = {'accounts': {'claude': 'sk'}}
assert accounts.would_pick(cfg, claude, rows) == 'otion'

# With every plan spent, the pick is the account that can still work.
spent = [row('sk', used=100, credits_spendable=True), row('ar', used=100, blocked=True)]
spent.sort(key=accounts.rank)
assert accounts.would_pick(cfg, claude, spent) == 'sk', spent

# Two spent accounts, neither blocked: credits break the tie.
tie = [row('sk', used=100, credits_spendable=True), row('fsun', used=100)]
tie.sort(key=accounts.rank)
assert [r['account'] for r in tie] == ['sk', 'fsun'], [r['account'] for r in tie]

# The table says what it costs, and reports the state it cannot count.
assert table.status_of(credits) == 'on credits'
assert table.credits_label(credits) == 'yes'
assert table.credits_label(row('plain')) == '—'
print('ok')
`;
  assert.equal(python(program), "ok");
});

test("the probe reads the credits purse the limit event carries", () => {
  const program = `
import json, subprocess, sys
from unittest.mock import patch
sys.path.insert(0, 'lib/wrappers')
from broker import run
from broker.providers import claude_probe

auth = {'claudeAiOauth': {'accessToken': 'synthetic'}}

def stream(overage_status):
    event = {
        'type': 'rate_limit_event',
        'rate_limit_info': {
            'status': 'rejected',
            'rateLimitType': 'seven_day',
            'resetsAt': 4102444800,
            'overageStatus': overage_status,
            'overageResetsAt': 4102444800,
            'unifiedWindows': {
                'seven_day': {'utilization': 1, 'status': 'rejected',
                              'resetsAt': 4102444800},
            },
        },
    }
    result = {'type': 'result', 'subtype': 'success', 'is_error': False}
    return '\\n'.join([json.dumps(event), json.dumps(result)])

def measure(overage_status):
    done = subprocess.CompletedProcess(
        args=['claude'], returncode=0, stdout=stream(overage_status), stderr='')
    with patch.object(run, 'real_bin', lambda provider: '/bin/echo'), \\
         patch.object(subprocess, 'run', lambda *a, **k: done):
        return claude_probe._measure('acct', auth, None)

# Credits allowed: spent, measured, usable.
allowed = measure('allowed')
assert allowed['used'] == 100, allowed
assert allowed['credits_spendable'] is True, allowed
assert allowed['blocked'] is False, allowed
assert allowed['window'] == 7 * 86400, allowed
assert allowed['credits_resets_in'] is not None, allowed

# Credits off or exhausted: the account really cannot take work.
for state in ('rejected', 'disabled'):
    stopped = measure(state)
    assert stopped['credits_spendable'] is False, (state, stopped)
    assert stopped['blocked'] is True, (state, stopped)
print('ok')
`;
  assert.equal(python(program), "ok");
});
