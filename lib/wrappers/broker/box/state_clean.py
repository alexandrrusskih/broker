"""Taking a dead box state record out of routing, and holding it still.

Split out of state.py so that file stays inside the 250 lines the owner asks
for, and because this is one job: decide, then change, with nothing able to
move underneath in between.
"""

import contextlib
import fcntl
import glob
import json
import os
import time

from .liveness import is_dead

class Unlocked(Exception):
    """The lock could not be taken, so nothing may be changed.

    An exception and not a False, because a caller cannot forget to look at it.
    The first version of this yielded a boolean, claim() used `with locked(...)`
    without reading it, and a DIRECTORY named .lock was enough to make every
    guarantee here silently untrue. agntbus/pm reproduced exactly that. A value
    you may ignore is a guarantee you may lose.
    """


@contextlib.contextmanager
def locked(own_path):
    """Hold this profile's state still while it is read and then changed.

    Without this there is a window nobody can close by being careful: sweep
    reads a record, decides it is dead, and before the rename lands another
    launcher's claim() has atomically replaced that very path with its own LIVE
    record. The rename then moves the new, live one out of routing, which is
    the exact fault this code exists to prevent.

    agntbus/pm reproduced that on the installed 0.9.61 and named the wrong
    assumption behind it: that a file checked is still the file renamed. keep=
    does not help, because it only knows the path of the sweep doing the
    looking, never a parallel launch's.

    flock is used, not a lock FILE that must be cleaned up: the kernel drops it
    when the descriptor closes, so a launcher killed outright cannot leave a
    lock standing. A stale lock here would stop every box on the machine.
    """
    folder = os.path.dirname(own_path)
    try:
        os.makedirs(folder, exist_ok=True)
        handle = os.open(os.path.join(folder, ".lock"), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as exc:
        raise Unlocked(str(exc))
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
    except OSError as exc:
        os.close(handle)
        raise Unlocked(str(exc))
    try:
        yield
    finally:
        os.close(handle)


def sweep(own_path, keep=None):
    """Public entry: take the lock, then do the work."""
    with locked(own_path):
        return sweep_locked(own_path, keep)


def sweep_locked(own_path, keep=None):
    """Take this box's confirmed-dead records out of routing. Returns the names.

    Reversible on purpose: a record is renamed, never deleted, so a wrong call
    is undone with mv. Called from claim(), which is the one moment a launcher
    knows its own line is the live one, so the sweep cannot remove what it just
    wrote.
    """
    moved = []
    own = os.path.realpath(keep) if keep else None
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    for found in sorted(glob.glob(os.path.join(os.path.dirname(own_path), "*.json"))):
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


