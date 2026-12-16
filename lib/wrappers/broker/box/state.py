"""Which pane a running box belongs to, and which chat is in it.

A terminal manager wakes a chat by pane. For a box it cannot: the harness runs
inside a container, and nothing out here knows which conversation that is.

The launcher knows both halves for a pinned harness — the pane it was started
from, and the session id it gave the harness before the container began. So it
writes them down, on the host, in one small file per box and window, and removes
it when the box ends. Nothing is mounted and nothing in the box can write here:
a box that could name its own pane could be woken in another agent's place.

What is NOT here at start is the harness that only learns its own session id
once it starts talking — codex, agy, opencode. For those the id arrives later:
the box writes it into its report directory, box/watch.py judges it, and
set_session() writes it here. The same path carries a claude /clear.

This file is what agntbus reads to wake a box, because a stock terminal manager
keeps a session id only from its own official hooks, and those cannot reach it
from inside a container. So the pid is here too: a file left by a launcher that
was killed outright names a chat nobody is in, and the reader checks that the
launcher still lives before it believes the rest.
"""

import json
import os
import re
import time

from .. import config
from ..out import warn
from .paths import window_key


def root():
    """Where the state files live, asked EVERY time.

    Not a constant computed at import, for the reason box/report.py gives at
    its own root(): config.CONFIG_DIR is moved at run time, and a frozen value
    writes into the real home instead. The same mistake was here first.
    """
    return os.path.join(config.CONFIG_DIR, "box", "state")


def path(box):
    """One file per box and window."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "-", box)
    return os.path.join(root(), safe, window_key() + ".json")


ABSENT = "absent"    # the OS says there is no such process
UNKNOWN = "unknown"  # the OS could not be asked, or did not answer plainly


def _proc_started(pid):
    """When the OS says this process began: seconds, ABSENT, or UNKNOWN.

    A pid is a number the kernel hands out again. "Is pid 2227 alive" is
    therefore not a question about a session: a record from 14 December whose
    launcher is long gone matches by number as soon as something else takes it.

    A window of tolerance does not fix that. agntbus/pm put it exactly: five
    minutes of allowance does not protect against a number reused inside five
    minutes, and under load macOS recycles them far faster. So the check is an
    identity, not a time comparison.

    The three answers are not two. The first version of this returned None both
    when ps said the process was gone and when ps could not be run at all, and
    is_live() then called a LIVE process dead because of a timeout. agntbus/pm
    found that as a P1. A failure to look is not a finding.
    """
    import subprocess
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return UNKNOWN
    text = out.stdout.strip()
    if not text:
        # ps prints nothing and exits non-zero for a pid that is not there.
        # Nothing with an exit of zero is not an answer this understands.
        return ABSENT if out.returncode != 0 else UNKNOWN
    try:
        return int(time.mktime(time.strptime(text)))
    except ValueError:
        return UNKNOWN


def group_gone(pgid):
    """True only when the OS confirms the group is empty. None if it cannot say.

    Used for records written before pid_started existed: they carry nothing to
    identify a process with, so they can never be judged by identity. But a
    launcher whose pid AND whose process group are both confirmed absent is
    gone whatever the record says, and that is a finding, not a guess.
    """
    import subprocess
    try:
        out = subprocess.run(["ps", "-axo", "pgid="],
                             capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    for line in out.stdout.split():
        try:
            if int(line) == pgid:
                return False
        except ValueError:
            continue
    return True


def is_live(entry):
    """Whether the launcher behind this record is still the one that wrote it.

    Returns True, False, or None for "cannot tell". None is not False on
    purpose: a record this cannot judge must be left alone, because taking a
    live session out of routing loses the very wake that is being repaired.
    Records written before pid_started existed return None for ever, and that
    is correct - they carry nothing to identify the process with.
    """
    pid = entry.get("pid")
    if not isinstance(pid, int):
        return None
    was = entry.get("pid_started")
    if not isinstance(was, int):
        return None
    now = _proc_started(pid)
    if now == ABSENT:
        return False
    if now == UNKNOWN:
        return None
    return now == was


def _pgid_of(filename):
    """The process group a record's own name carries, or None.

    The name is the window key, which is the pane when there is one and the
    process group otherwise. Only the second form names a group.
    """
    stem = filename[:-len(".json")] if filename.endswith(".json") else filename
    if not stem.startswith("pgid-"):
        return None
    try:
        return int(stem[len("pgid-"):])
    except ValueError:
        return None


def _is_dead(entry, filename):
    """True only for a launcher the OS CONFIRMS is gone. Never a guess.

    Two ways to be sure, and no third:
      - the record carries an identity and it no longer matches a live pid;
      - the record carries no identity, and the pid AND the process group it
        names are both confirmed absent.

    The second case exists because records written before pid_started cannot be
    judged by identity and would otherwise sit in routing for ever, coming back
    as a duplicate at the next resume. agntbus/pm asked for exactly this, with
    the condition that it rest on confirmed absence and never on age.

    Anything the OS could not answer leaves this False. A failure to look is
    not a finding, and a live session taken out of routing loses the very wake
    this repairs.
    """
    verdict = is_live(entry)
    if verdict is False:
        return True
    if verdict is not None:
        return False
    pid = entry.get("pid")
    if not isinstance(pid, int) or _proc_started(pid) != ABSENT:
        return False
    pgid = _pgid_of(filename)
    if pgid is None:
        return False
    return group_gone(pgid) is True


def sweep(box, keep=None):
    """Take this box's confirmed-dead records out of routing. Returns the names.

    Reversible on purpose: a record is renamed, never deleted, so a wrong call
    is undone with mv. Called at claim(), which is the moment a launcher knows
    its own line is the live one, so the sweep has something to compare against
    and cannot remove the record it just wrote.
    """
    import glob as globmodule

    moved = []
    own = os.path.realpath(keep) if keep else None
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    folder = os.path.dirname(path(box))
    for found in sorted(globmodule.glob(os.path.join(folder, "*.json"))):
        if own and os.path.realpath(found) == own:
            continue
        try:
            with open(found, encoding="utf-8") as handle:
                entry = json.load(handle)
        except (OSError, ValueError):
            continue
        if not isinstance(entry, dict):
            continue
        if not _is_dead(entry, os.path.basename(found)):
            continue
        try:
            os.rename(found, "%s.stale-%s" % (found, stamp))
            moved.append(os.path.basename(found))
        except OSError:
            continue
    return moved


def claim(box, provider, session, env=None, workdir=None):
    """Write it down before the container starts.

    cwd and config_home are here for the harness that is NOT told its id: they
    are what resolve() needs to find the session file it makes for itself.
    """
    home_env = getattr(provider, "HOME_ENV", None)
    try:
        config.write_json(path(box), {
            "box": box,
            "window": window_key(),
            "harness": provider.NAME,
            "session": session or None,
            "pane": os.environ.get("HERDR_PANE_ID") or None,
            "workspace": os.environ.get("HERDR_WORKSPACE_ID") or None,
            "cwd": workdir or os.path.realpath(os.getcwd()),
            "config_home": (env or {}).get(home_env) if home_env and home_env != "HOME" else None,
            "started_ms": int(time.time() * 1000),
            "pid": os.getpid(),
            # The identity of that pid, not just its number. See
            # _proc_started(): without this a reused number makes a dead
            # record read as a live session.
            "pid_started": _proc_started(os.getpid()),
        }, prefix=".state-")
    except OSError as exc:
        warn("could not note which pane this box belongs to (%s)" % exc)
        return
    # Now, and not before: our own line exists, so it cannot be swept, and a
    # record left by a launcher that died without releasing is taken out of
    # routing before anything reads the pair and calls the chat ambiguous.
    try:
        sweep(box, keep=path(box))
    except OSError as exc:
        warn("could not clear state left by earlier boxes (%s)" % exc)


def live():
    """Every box this machine has running, as the launchers noted them.

    One file per running box: written before the container starts, removed when
    it ends. No container is asked anything.
    """
    import glob as globmodule

    out = []
    for found in sorted(globmodule.glob(os.path.join(root(), "*", "*.json"))):
        try:
            with open(found, encoding="utf-8") as handle:
                out.append(json.load(handle))
        except (OSError, ValueError):
            continue
    return out


def resolve(entry):
    """What is known about this box's chat, and how — or nothing.

    Only exact sources: the id the launcher handed the harness before it
    started, or the one typed on the command line to resume. There is no third.

    A fallback by file time was tried here and withdrawn the same day. Every
    window writes its sessions into one directory, so two boxes started in the
    same second each see the other's file as "created after I began", and both
    are handed an id belonging to neither. box/start.py already says this in
    plain words about the same mistake made once before; codex-misc-p5 caught
    me repeating it.

    So for a harness that names its own session — codex, agy, opencode on a
    fresh run — this returns nothing, and the honest word for that is
    unsupported.
    """
    if entry.get("session"):
        return entry, entry.get("confirmed_by") or "argv"
    return entry, "unsupported: this harness names its own session"


def _own(box):
    """This launch's entry, or None. Another launch's file is not ours to touch.

    The path is per window, not per launch, so a box started again in the same
    pane writes the same file while the old launcher is still in its finally.
    The pid tells the two apart.
    """
    try:
        with open(path(box), encoding="utf-8") as handle:
            entry = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(entry, dict) or entry.get("pid") != os.getpid():
        return None
    # The number alone is not us. A dead launch whose pid the kernel handed to
    # this process leaves a record that matches by number and belongs to
    # another box, and release() would then delete it as though it were ours.
    # So when the record carries an identity, it must be OUR identity.
    #
    # A record without one is still treated as ours, on purpose: these were
    # written before pid_started existed, and refusing them would stop a
    # running box from ever releasing its own line. A leaked record is a
    # smaller fault than a box that cannot clean up after itself.
    was = entry.get("pid_started")
    if isinstance(was, int):
        mine = _proc_started(os.getpid())
        # Only a readable, different identity disowns the record. If the OS
        # cannot be asked about THIS process, which is plainly running, that is
        # a glitch and not evidence: fall back to the number, so a live box can
        # still release its own line.
        if isinstance(mine, int) and was != mine:
            return None
    return entry


def set_session(box, session):
    """Record the chat that is in this box now. (True, "") or (False, why).

    Called only with an id box/watch.py has already accepted.
    """
    entry = _own(box)
    if entry is None:
        return False, "this launch has no state file"
    if entry.get("session") == session:
        return True, ""
    entry.update(session=session, confirmed_by="report")
    try:
        config.write_json(path(box), entry, prefix=".state-")
    except OSError as exc:
        return False, str(exc)
    return True, ""


def release(box):
    """It goes when the box does: a stale line names a chat that has ended."""
    if _own(box) is None:
        return
    try:
        os.unlink(path(box))
    except OSError:
        pass
