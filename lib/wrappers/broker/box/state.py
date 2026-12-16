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
from .liveness import is_dead, is_live, proc_started  # noqa: F401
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


def sweep(box, keep=None):
    """Take this box's confirmed-dead records out of routing. Returns the names.

    Reversible on purpose: a record is renamed, never deleted, so a wrong call
    is undone with mv. Called from claim(), which is the one moment a launcher
    knows its own line is the live one, so the sweep cannot remove what it just
    wrote.
    """
    import glob as globmodule

    moved = []
    own = os.path.realpath(keep) if keep else None
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    for found in sorted(globmodule.glob(os.path.join(os.path.dirname(path(box)), "*.json"))):
        if own and os.path.realpath(found) == own:
            continue
        try:
            with open(found, encoding="utf-8") as handle:
                entry = json.load(handle)
        except (OSError, ValueError):
            continue
        if not isinstance(entry, dict) or not is_dead(entry, os.path.basename(found)):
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
            "pid_started": proc_started(os.getpid()),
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
        mine = proc_started(os.getpid())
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
