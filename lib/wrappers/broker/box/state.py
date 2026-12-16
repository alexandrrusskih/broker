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


def _proc_started(pid):
    """When the OS says this process began, or None if it cannot be read.

    A pid is a number the kernel hands out again. "Is pid 2227 alive" is
    therefore not a question about a session: on 16 December the state held a
    record from 14 December whose group was long gone, and a reused number
    would have made that record look alive.

    A window of tolerance does not fix this. agntbus/pm put it exactly: a five
    minute allowance does not protect against a number reused inside five
    minutes, and under load macOS recycles them far faster than that. So this
    is not a time comparison at all. It is an identity: the start time written
    when the record was made must be the SAME start time the OS reports now.
    One second of difference means a different process wearing the number.

    ps is used because the reader of a record checks other processes the same
    way, and one method for both sides cannot disagree with itself.
    """
    import subprocess
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    text = out.stdout.strip()
    if not text:
        return None
    try:
        return int(time.mktime(time.strptime(text)))
    except ValueError:
        return None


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
    if now is None:
        return False
    return now == was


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
    if isinstance(was, int) and was != _proc_started(os.getpid()):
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
