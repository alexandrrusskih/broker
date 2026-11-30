// agy outside a box runs in its account profile, a box runs in the real home.
// When the profile had its own conversations, neither side could open the
// other's: `agy --conversation <id>` outside a box said "not found" for a chat
// that lived in a box, and the other way round.
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { execFileSync } = require("node:child_process");

const root = path.join(__dirname, "..");

function run(program) {
  return execFileSync("python3", ["-B", "-c", program], { cwd: root, encoding: "utf8" }).trim();
}

const SETUP = `
import os, sys, tempfile
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, 'lib/wrappers')
from broker import layout, refresh
from broker.providers import agy

def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
`;

test("what agy made in its profile and the real home lacks moves to the real home", () => {
  const out = run(`${SETUP}
with tempfile.TemporaryDirectory() as directory:
    home, account = Path(directory) / 'home', Path(directory) / 'home' / '.agy-main'
    real, own = home / '.gemini' / 'antigravity-cli', account / '.gemini' / 'antigravity-cli'
    write(own / 'conversations' / 'a.db', 'outside')
    for side, text in [('', 'summaries'), ('-wal', 'log')]:
        write(own / ('conversation_summaries.db' + side), text)
    write(own / 'antigravity-oauth-token', 'token')
    write(own / 'settings.json', 'own')
    write(real / 'settings.json', 'real')
    write(account / '.stray' / 'file', 'left by a program')
    with patch.object(agy, 'CANONICAL_HOME', str(home)):
        layout.mirror(agy, str(account))
    assert (own / 'conversations').is_symlink()
    assert (real / 'conversations' / 'a.db').read_text() == 'outside'
    assert (own / 'conversations' / 'a.db').read_text() == 'outside'
    assert (real / 'conversation_summaries.db-wal').read_text() == 'log', 'moved with its database'
    assert (own / 'conversation_summaries.db').is_symlink()
    assert not (real / 'antigravity-oauth-token').exists(), 'the token stays private'
    assert (own / 'antigravity-oauth-token').read_text() == 'token'
    assert (own / 'settings.json').read_text() == 'own', 'both had one: not ours to choose'
    assert (real / 'settings.json').read_text() == 'real'
    assert not (home / '.stray').exists(), 'the home itself is left alone'
print('ok')
`);
  assert.equal(out, "ok");
});

test("refresh --share joins a profile's conversations to the shared ones", () => {
  const out = run(`${SETUP}
with tempfile.TemporaryDirectory() as directory:
    home, account = Path(directory) / 'home', Path(directory) / 'home' / '.agy-main'
    real, own = home / '.gemini' / 'antigravity-cli', account / '.gemini' / 'antigravity-cli'
    write(real / 'conversations' / 'box.db', 'box')
    write(real / 'conversations' / 'both.db', 'real')
    write(own / 'conversations' / 'outside.db', 'outside')
    write(own / 'conversations' / 'outside.db-wal', 'outside log')
    write(own / 'conversations' / 'both.db', 'own')
    write(real / 'brain' / 'box' / 'plan.md', 'box')
    write(own / 'brain' / 'outside' / 'plan.md', 'outside')
    write(real / 'installation_id', 'real')
    write(own / 'installation_id', 'own')
    with patch.object(agy, 'CANONICAL_HOME', str(home)):
        moved = refresh.adopt_shared(agy, str(account))
    assert sorted(moved) == [os.path.join('.gemini', 'antigravity-cli', n)
                             for n in ('brain', 'conversations', 'installation_id')], moved
    assert sorted(os.listdir(own / 'conversations')) == \\
        ['both.db', 'box.db', 'outside.db', 'outside.db-wal']
    assert (real / 'conversations' / 'both.db').read_text() == 'real'
    assert sorted(os.listdir(own / 'conversations.pre-share')) == ['both.db'], 'only the clash'
    assert (own / 'conversations.pre-share' / 'both.db').read_text() == 'own'
    assert sorted(os.listdir(own / 'brain')) == ['box', 'outside']
    assert not (own / 'brain.pre-share').exists(), 'nothing clashed, nothing set aside'
    assert (own / 'installation_id').read_text() == 'real'
    assert (own / 'installation_id.pre-share').read_text() == 'own'
print('ok')
`);
  assert.equal(out, "ok");
});
