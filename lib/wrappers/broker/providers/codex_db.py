"""A session on disk: the error it ended on, and the databases that index it.

One set of databases per window, because this harness cannot share them.

The canonical home is passed in rather than imported: the provider module
declares it, and the provider module imports this one.
"""

import os
import re
import sqlite3


def session_error(path):
    """The last failure this session recorded, or None if it ended cleanly."""
    import json

    try:
        with open(path, "rb") as handle:
            # The tail only: these run to tens of megabytes, and what is wanted
            # is the final turn.
            handle.seek(0, 2)
            handle.seek(max(0, handle.tell() - 262144))
            lines = handle.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            payload = (json.loads(line) or {}).get("payload") or {}
        except ValueError:
            continue
        if payload.get("type") != "task_complete":
            continue
        # A turn that ended normally carries no error at all, and once one has
        # been found there is no point reading further back: older turns are
        # not what the person is standing in front of.
        message = ((payload.get("error") or {}).get("message") or "").strip()
        return message or None
    return None


# Where the databases go: one set per WINDOW, rather than one set for the
# machine.
#
# They are SQLite, and this harness has no BUSY retry: the log writer flushes
# every two seconds holding the write lock, and a second process arriving in
# that moment either hangs or is told the database is locked. Worse, a start
# is REFUSED outright when anything holds a write lock on the log database —
# the telemetry file gates the boot. Eight windows open on this machine and a
# day of it ends the way this one did: "database disk image is malformed", a
# state file that is no longer a database at all, and every session in the
# picker gone.
#
# It is not ours to fix and it is known upstream (openai/codex #20213, #35555,
# #30105, #44772); what everyone is told to do is give each instance its own.
# CODEX_HOME alone does not: the harness symlinks every database back into the
# canonical ~/.codex whatever that variable says — measured here, by putting
# real empty files there and watching one run replace them with links again.
# CODEX_SQLITE_HOME is the one it honours.
#
# What stays shared is what matters: the sessions themselves, the settings, the
# accounts. The databases are an index over those files — a fresh one filled
# itself from all 13,774 rollouts on first start, so nothing is lost by a
# window starting with none.
#
# In the home, on the same volume as the canonical databases. This used to be
# the big disk, to keep 600 MB per window out of the home — and that is what
# made every window pay for it. A clone needs ONE filesystem: the canonical
# set is on the internal volume, the big disk is another one, so clonefile
# could not be used and _seed_databases fell back to copying 600 MB across
# volumes, once per window. Measured here: cloning the 604 MB state database
# within the internal volume takes 0.02 s and no space, while the cross-volume
# copy ran at about 8 MB a minute against a machine busy with sixteen
# containers — a window sat on "Waiting for startup" for ten minutes and was
# not a sixth of the way through. The same mistake filled the big disk with 39
# GB in 52 directories, because over there every copy is a real one.
SQLITE_ENV = "CODEX_SQLITE_HOME"
#
# Under broker-box rather than broker: `broker remove` deletes ~/.cache/broker
# whole, and taking the indexes with it would buy back every slow start we just
# paid off. The slot files already live beside this, for the same reason.
SQLITE_BASE = os.path.expanduser("~/.cache/broker-box/codex-db")


def _db_key():
    """What tells one DATABASE SET from another.

    Not window_key(). That key also names listeners, shim records and http-mcp
    state, where a workspace-wide identity is RIGHT: one listener serves the
    whole workspace, and splitting it per process would raise a listener per
    agent. A database set is the opposite thing. This harness cannot share one,
    so the key has to separate every process that could open it.

    Measured on finik, 15 December: seven codex processes, each its own process
    group and not one of them with a pane, all resolved to the same
    workspace-level key and so to ONE set. Seven writers on a 26.9 GB SQLite
    file, which is the exact thing one set per window exists to prevent.

    The pane keeps its own key, hash and all: a person runs one codex in a pane,
    and the set has to be the same one when they start it again there. Without a
    pane the process group is the closest thing to a window, and it has a second
    property this needs - a "pgid-" set is reaped when its group is gone, while
    a pane-keyed one is kept.
    """
    from ..box.paths import window_key

    # REVERTED 16 December, 09:00, after measuring what it cost.
    #
    # The separation below was right about the hazard and wrong about the
    # price. Giving every paneless process its own set meant cloning the
    # window's databases per process, and one of those databases is 27 GB. A
    # clone is free only until something writes: codex opens them, SQLite
    # rewrites pages, and the sharing breaks block by block. Measured on finik
    # between 08:31 and 08:50, with the change live: 33 sets to 53, and the data
    # volume from 667 GiB used to 701, about 2.6 GiB for every set created. At
    # that rate the remaining 199 GiB were gone in under two hours, and a full
    # disk corrupts every live set at once - which is worse than the thing the
    # separation was protecting against, and certain rather than latent.
    #
    # So the workspace key is back for every case. The hazard it leaves is real
    # and months old: several paneless codex processes share one set and write
    # it together. It is recorded in the test that still names it. The fix has
    # to be a set that is CHEAP to own - seeded by reference, or not holding a
    # 27 GB file at all - and not one copy of everything per process.
    return window_key()


def _device(path):
    """The volume `path` is on, looking up to the first parent that exists."""
    while True:
        try:
            return os.stat(path).st_dev
        except OSError:
            parent = os.path.dirname(path)
            if parent == path:
                return None
            path = parent


def _warn_if_other_volume(base, canonical):
    """Say so when the seed cannot be a clone, instead of starting slowly.

    clonefile(2) works within one filesystem. Put the window databases on a
    volume other than the canonical set and _seed_databases silently becomes a
    600 MB copy, once per window — which reads as the harness hanging on
    startup, with nothing to point at. Saying it costs one line and this cost
    three weeks of slow starts.
    """
    from ..out import warn

    here, there = _device(base), _device(canonical)
    if here is None or there is None or here == there:
        return
    warn("codex databases go to %s, which is not the volume %s is on — the "
         "600 MB seed cannot be cloned and is copied instead, once per window"
         % (base, canonical))


class _Provider:
    """Just enough of a provider for layout.isolated() to judge this run.

    harness_env is handed the variable name, not the provider, so this carries
    it across rather than changing a signature that four call sites share.
    """

    def __init__(self, home_env):
        self.HOME_ENV = home_env
        self.PROFILE_ENV = None


def harness_env(env, canonical, home_env):
    """Point this window's harness at its own databases."""
    # The stale links go whatever else happens here: they are what stops a box
    # from starting at all.
    _unlink_shared_databases(env.get(home_env), canonical)
    # A confined run with its OWN profile shares nothing and seeds nothing. The
    # layout skip alone does not cover this: the sharing and the seed below are
    # reached from here, not from layout.prepare, and both work AGAINST the
    # canonical home - which is exactly what the confinement closes.
    #
    # The unlink above still runs, and must: it takes out links into the
    # canonical home, which is what a confined run needs gone. It is the one
    # thing here that helps such a run instead of reaching out of it.
    from ..layout import isolated
    if isolated(_Provider(home_env)):
        return
    # Not forced: someone who set it meant it.
    if env.get(SQLITE_ENV):
        _share_threads(env[SQLITE_ENV], canonical)
        _repair_rollout_paths(env[SQLITE_ENV], canonical)
        return
    base = SQLITE_BASE
    _warn_if_other_volume(base, canonical)
    own = os.path.join(base, _db_key())
    # Nothing is swept on a volume whose locks cannot be trusted, and nothing
    # is swept on a pool another machine may hold. The check comes before both
    # sweeps because it governs both.
    if sweeps_allowed(base):
        _sweep_dead_windows(base, own)
        # After the dead and the idle, and before the seed: a clone made on a
        # full volume is the copy that fills it.
        _sweep_for_room(base, own)
    fresh = not os.path.isdir(own)
    try:
        os.makedirs(own, mode=0o700, exist_ok=True)
    except OSError:
        # No set of its own, so there is nothing for a sweep to take out from
        # under this window: it falls back to the shared databases, which is
        # worse than its own and better than no start.
        #
        # Said plainly because the README used to claim otherwise: a pool that
        # cannot even be CREATED does not end the run, it degrades. Only a set
        # that exists and cannot be LOCKED ends it. finik/verify1 found the
        # claim and the code disagreeing, 22 December.
        return
    # The claim comes before the seed and before the harness is told where to
    # write, so there is no moment in which this window is using databases that
    # a sweep still believes are nobody's.
    #
    # It ENDS THE RUN when it fails, and that is deliberate. The alternative is
    # a window writing into a set no sweep can see is in use, which is the harm
    # this whole change exists to prevent. finik/pm set that condition.
    #
    # The cost is stated rather than hidden: a machine where this lock cannot
    # be taken starts no codex window at all, and the message has to say why.
    if hold_own(own) is None:
        from ..out import die

        die("cannot hold %s, so this window will not use databases that a "
            "sweep would believe are nobody's"
            % _lock_path(os.path.dirname(own), os.path.basename(own)))
    if fresh:
        _seed_databases(own, canonical)
    env[SQLITE_ENV] = own
    _share_threads(own, canonical)
    _repair_rollout_paths(own, canonical)



# A ceiling on the size of this pool was tried in 0.9.30 and is gone again.
# It cannot be measured. A clone on APFS shares its blocks with the source, and
# neither du nor st_blocks separates the shared blocks from the private ones:
# both report the logical size, so every set reads as the whole database.
#
# Measured on finik, 11 December: a clone of a 23.5 GB database changed the free
# space by zero, and removing it freed zero, while du called it 23.5 GB either
# way. Seven sets read as 167 GB and did not hold that. A threshold in gigabytes
# therefore compared against a number that was never the occupied space, and it
# said so out loud on every start, which is noise a person cannot act on.
#
# What is left is honest: the floor below reads free space from the filesystem,
# which is a true measure, and the sweeps take the sets of windows that are gone.
# The real cost is a write to the file the windows clone FROM — every such write
# makes a shared page private in each clone at once.

SWEEP_AFTER_S = 600
# Five days, the same horizon the session archive uses: one rule to remember
# rather than two. Coming back to last week's window still finds its index;
# after that it is rebuilt, which costs a start and no data — the index is
# derived from the rollouts, and those are shared.
SWEEP_OLD_S = 5 * 24 * 3600
# It no longer decides a removal. Once a set goes only when its group is
# CONFIRMED gone, the ten minutes above already take it, and five days of quiet
# cannot be the reason to take one from a window that is still running. The
# horizon is kept because the session archive uses it and the tests read it.

# Free space under which a window's set is taken even though it is neither
# dead nor idle. Age alone does not bound this pool, because a clone is free
# only until something writes to it: every page a window writes stops being
# shared and becomes a real block, so a long-lived window drifts towards a
# full private copy of a database that is tens of gigabytes on its own.
#
# Measured on finik, 8 December: seven directories, not one of them older than
# 26 hours, 17 to 27 GB each, 147 GB in all, and the volume at 100 per cent
# with 103 MB left. Nothing was wrong with the sweep — those windows were
# alive and recent, so it was right to keep them. The rule that was missing is
# not about age at all. A machine with no room cannot run anything, and an
# index is derived from the rollouts: taking one costs a slower start and no
# data, which is always the cheaper loss.
ROOM_FLOOR_GB = 25
ROOM_FLOOR_ENV = "BROKER_CODEX_DB_FLOOR_GB"


def _free_gb(path):
    """Free space on the volume holding `path`, in GiB, or None."""
    import shutil

    try:
        return shutil.disk_usage(path).free / float(1 << 30)
    except OSError:
        return None


def _room_floor():
    raw = os.environ.get(ROOM_FLOOR_ENV)
    if raw is None:
        return ROOM_FLOOR_GB
    try:
        return max(0, float(raw))
    except ValueError:
        from ..out import warn

        warn("%s is not a number (%r) - the floor stays %d GB"
             % (ROOM_FLOOR_ENV, raw, ROOM_FLOOR_GB))
        return ROOM_FLOOR_GB


def _confirmed_gone(name):
    """The process group of a set, but only when this code can CONFIRM it left.

    None for everything else, and the cases are not the same thing:

    - a name that is not a group at all, such as the canonical digest,
    - a group number this code cannot parse, such as "pgid-abc",
    - a group that still exists,
    - a group whose existence cannot be tested, because it is not ours to
      signal.

    Unknown is not gone. A sweep that treats the two alike takes a set that
    somebody is writing, and the set is the only copy of that window's history.
    """
    if not name.startswith("pgid-"):
        return None
    digits = name[len("pgid-"):]
    # A canonical positive decimal, and nothing else. "pgid-007", "pgid-+5",
    # "pgid-5 " and "pgid-\u0665" all read as five to int() and are names this
    # code did not write. str(int(x)) == x rejects a sign and a leading zero in
    # one test, and the ASCII check keeps int() away from a digit it would
    # either read as a number nobody meant or refuse outright.
    if not digits.isascii() or not digits.isdigit():
        return None
    group = int(digits)
    if str(group) != digits or group <= 0:
        return None  # 0 is OUR OWN group, and a negative one is not a set
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return group
    except (OverflowError, OSError):
        # OverflowError is not an OSError: a number past pid_t never reaches
        # the kernel, so nothing was asked and nothing is confirmed. Letting it
        # out of here would take the whole start down with it.
        return None
    return None


# The locks live OUTSIDE every set, and that is the whole point of where they
# are. The first version of this put window.lock INSIDE the set it protects,
# which defeats itself: rmtree unlinks that file on its way through, the NAME
# then belongs to nobody, and a window starting in that moment creates a new
# file at the same path, locks it, and passes an inode check - because its
# descriptor and the path now agree on the new inode - while the sweep is still
# deleting the rest of the set underneath it. Reproduced on mini, 22 December.
# Found by finik/verify1.
#
# A descriptor holds an inode. It never holds a name. So the thing two
# processes agree on has to be somewhere neither of them is deleting.
LOCK_DIR = "locks"

# A set being taken is renamed out of the way before it is deleted, so the name
# it had is free at once and a new window gets a clean set instead of racing a
# half-removed one. Both sweeps skip these, and so does anything that lists the
# pool.
GOING_PREFIX = ".going-"


def _lock_path(base, name):
    """Where the agreement about one set lives: beside the pool, not in it."""
    return os.path.join(base, LOCK_DIR, "%s.lock" % name)


def _skip_name(name):
    """Names in the pool that are not a window's set and never get swept."""
    return name == LOCK_DIR or name.startswith(GOING_PREFIX) or name.startswith(".")

# The descriptors this process holds. A lock lives with the OPEN FILE, so the
# descriptor must stay open for the whole run: let it be collected and the lock
# goes with it, silently.
_HELD = []


def _same_file(handle, path):
    """Whether the descriptor and the path are still the same file.

    Measured, 22 December: a held flock does NOT protect a PATH. Remove the
    lock file and make it again, and the next process takes the lock on the new
    inode while the first one still believes it holds the set. So both sides
    compare what they locked with what the path names now, and a mismatch means
    the file was replaced under them.
    """
    try:
        here = os.fstat(handle)
        there = os.stat(path)
    except OSError:
        return False
    return (here.st_ino, here.st_dev) == (there.st_ino, there.st_dev)


def _uncloexec(handle):
    """Let the lock cross execv, which is the only reason this works.

    Python marks every descriptor close-on-exec. The broker takes the lock and
    then execv's the harness, so without this the lock dies at the handover and
    the sweep sees a free lock on a live window. Measured both ways on mini,
    22 December: with this line a taker is refused while the harness runs; with
    it removed the taker succeeds while the harness is still running.
    """
    import fcntl

    flags = fcntl.fcntl(handle, fcntl.F_GETFD)
    fcntl.fcntl(handle, fcntl.F_SETFD, flags & ~fcntl.FD_CLOEXEC)


def hold_own(path):
    """Take this window's own lock, or None when it cannot be held.

    Kept for the life of the run, and inherited: execv carries the descriptor,
    fork copies it, and the kernel frees the lock when the LAST holder is gone.
    Measured: a harness that forks a worker and exits leaves the set locked
    until the worker exits too, which is exactly "until the last user of these
    databases is finished".
    """
    import fcntl

    base, name = os.path.dirname(path), os.path.basename(path)
    target = _lock_path(base, name)
    try:
        os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
    except OSError:
        return None
    for _attempt in range(3):
        try:
            handle = os.open(target, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError:
            return None
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(handle)
            return None  # somebody is in our own set: never two in one
        if _same_file(handle, target):
            _uncloexec(handle)
            _HELD.append(handle)
            return handle
        os.close(handle)  # replaced between the open and the lock: ask again
    return None


def _nobody_inside(path):
    """Whether a set is empty of live windows, and a handle to keep it so.

    Three answers, and they are not the same thing:
      (True, handle)  nobody is inside, and this handle holds it that way until
                      the removal is finished. The caller must keep it.
      (False, None)   somebody is inside. The set stays.
      (None, None)    there is no lock file, so this set was made before locks
                      existed. The caller falls back to the process group.

    The handle matters as much as the answer. A lock released before the rmtree
    leaves the same gap the check was added to close.
    """
    import fcntl

    target = _lock_path(os.path.dirname(path), os.path.basename(path))
    if os.path.islink(target) or not os.path.isfile(target):
        return None, None  # an older window, or not a lock at all
    try:
        # Never O_CREAT here: this set is not ours, and making a file inside it
        # would be a write into somebody else's databases.
        handle = os.open(target, os.O_RDONLY)
    except OSError:
        return False, None  # cannot look, so cannot claim it is empty
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(handle)
        return False, None  # held: a window is in there
    if not _same_file(handle, target):
        os.close(handle)
        return False, None  # replaced under us; not ours to judge this round
    return True, handle


def _local_volume(base):
    """Whether the pool is on a volume whose locks mean what they say.

    flock is reliable on a local filesystem and is not on a network one, and
    `os.statvfs` does not say which this is - measured on macOS, it carries no
    f_fstypename at all. So the mount table is read, and the volume must say
    "local" in as many words. Anything this cannot identify counts as unknown,
    and an unknown volume is not swept.
    """
    import subprocess

    try:
        out = subprocess.run(["/bin/df", "-P", base], capture_output=True,
                             text=True, timeout=5)
        rows = out.stdout.strip().splitlines()
        if out.returncode != 0 or len(rows) < 2:
            return False
        device = rows[1].split()[0]
        table = subprocess.run(["/sbin/mount"], capture_output=True,
                               text=True, timeout=5)
        if table.returncode != 0:
            return False
    except (OSError, subprocess.SubprocessError):
        return False
    for line in table.stdout.splitlines():
        if line.split(" on ")[0] == device:
            return "local" in line.rsplit("(", 1)[-1].lower().split(", ")
    return False


def sweeps_allowed(base):
    """Whether either sweep may run here at all.

    A shared pool is one more host's windows than this code can ask about: a
    process group number means nothing across machines, and neither does a lock
    this kernel cannot see. The existing sharing already depends on the pool
    being local and unmounted anywhere else - it is not in BOX_SHARED, and the
    link to it is taken out of the profile at every start.
    """
    from ..out import warn

    if _local_volume(base):
        return True
    warn("%s is not on a volume this code can vouch for, so no window's "
         "databases are swept here: a lock means nothing across a share"
         % base)
    return False


def _may_take(base, name, own, keep=False):
    """Whether a set may be removed, asked at the moment of the removal.

    One question for both sweeps, and the only one either of them is allowed to
    remove on. Age is not in it: age says how long a set has been quiet, never
    whose it is.

    Returns (answer, handle). With keep=True the handle is the window lock,
    still held, and the caller MUST keep it until the removal is finished and
    then close it. Releasing it before the rmtree would leave exactly the gap
    this check exists to close. With keep=False the handle is None and nothing
    is held, which is what a first pass over a list wants.

    A set with a lock is decided by the lock, and a set without one by its
    process group. That second path is not a weaker check kept for neatness: it
    is every window that started before locks existed, and taking it away would
    remove today's protection from them instead of adding to it.
    """
    path = os.path.join(base, name)
    # The lock directory is not a window's set, and neither is one already
    # detached for removal. Judging either would mean deleting the agreement
    # itself, or racing another sweep's own work.
    if _skip_name(name):
        return False, None
    # A link is never followed: isdir says yes for a link to a directory, and
    # rmtree then refuses the link while ignore_errors hides the refusal.
    if path == own or os.path.islink(path) or not os.path.isdir(path):
        return False, None

    empty, handle = _nobody_inside(path)
    if empty is False:
        return False, None
    if empty is True:
        if not keep:
            os.close(handle)
            handle = None
        return True, handle

    # No lock file: an older window, judged the way it always was.
    if _confirmed_gone(name) is None:
        return False, None
    return True, None


def _take_set(base, name, own):
    """Remove one set, with nothing able to start in it halfway through.

    The order is what makes this safe, and it is not the obvious order:

      1. hold the lock, which lives OUTSIDE the set, so the removal cannot
         delete the very thing the two sides agree on
      2. ask again, with the lock held
      3. RENAME the set out of the way, which is atomic
      4. release the lock
      5. delete the renamed copy, now racing nobody

    Step 3 is why the lock can be released so early. Once the name is free a
    window that starts gets a clean set at the old name, and the thing being
    deleted is reachable under a name no sweep looks at. Deleting in place
    instead leaves a window of time in which the set still answers to its own
    name while half its files are gone.
    """
    import shutil

    path = os.path.join(base, name)
    allowed, held = _may_take(base, name, own, keep=True)
    if not allowed:
        return False
    going = os.path.join(base, "%s%s-%d" % (GOING_PREFIX, name, os.getpid()))
    try:
        os.rename(path, going)
    except OSError:
        return False  # somebody got there first, or it cannot be moved
    finally:
        if held is not None:
            os.close(held)
    shutil.rmtree(going, ignore_errors=True)
    # The lock file STAYS. It is 0 bytes, a stale one is free to take, and it
    # costs nothing to leave.
    #
    # Removing it was the same defect as putting it inside the set, in the one
    # place left that still removed a name. By the time the rmtree above is
    # done, a new window may already hold this very lock; unlinking the name
    # then leaves it holding an orphaned inode while the path is free for
    # somebody else to create and lock. Found by finik/verify1 in d16ae20, the
    # commit that fixed the first version of this mistake.
    return True


def _sweep_for_room(base, own):
    """Take other windows' databases while this volume is below the floor.

    Oldest first, and only a "pgid-" set whose process group is confirmed
    gone. Never this window's own set, never the canonical one, and never a
    name this code cannot check.

    It says every removal out loud: a slower start is a thing the person should
    be able to explain, and silence here would read as the index having been
    lost.
    """
    import shutil
    import time

    floor = _room_floor()
    if floor <= 0:
        return
    free = _free_gb(base)
    if free is None or free >= floor:
        return

    from ..out import warn

    def newest(path):
        try:
            return max([os.path.getmtime(path)] + [
                os.path.getmtime(os.path.join(path, f)) for f in os.listdir(path)])
        except OSError:
            return None

    candidates = []
    try:
        names = os.listdir(base)
    except OSError:
        return
    for name in names:
        path = os.path.join(base, name)
        # Only a window this code can CONFIRM is gone. Everything else stays.
        #
        # This used to check the process group for a "pgid-" name and let every
        # OTHER name fall through to the candidate list with no check at all.
        # The canonical set is such a name, and it is the file every window
        # clones FROM: taking it frees nothing in the clones and costs the next
        # start a rebuild from every rollout on disk. Measured on finik, 20
        # December: twelve sets, the canonical one the largest of them, and the
        # floor about to be crossed by short runs that nothing was collecting.
        #
        # An unparseable name was let through too, because ValueError shared a
        # branch with ProcessLookupError. "pgid-abc" is not a dead group, it is
        # a name this code does not understand, and the two must not end alike.
        if not _may_take(base, name, own)[0]:
            continue
        when = newest(path)
        if when is not None:
            candidates.append((when, path))

    candidates.sort()
    warn("only %.1f GB left on the volume holding %s - this start takes the "
         "databases of other windows, oldest first, to get back to %g GB"
         % (free, base, floor))
    for _when, path in candidates:
        # Asked again, here, with nothing between this and the removal. The
        # list was built before the sort and before every earlier removal, and
        # a group number freed back then can belong to a process that started
        # since. A set is taken on a check that is current, or it is not taken.
        if not _take_set(base, os.path.basename(path), own):
            continue
        warn("  took %s - that window rebuilds its index when it next starts"
             % os.path.basename(path))
        free = _free_gb(base)
        if free is None or free >= floor:
            return
    warn("still only %.1f GB left after taking every other window's set - "
         "nothing here can free more" % (free if free is not None else -1))


def _sweep_dead_windows(base, own):
    """Remove the databases of windows whose process group is gone.

    A window without a pane is keyed by its process group, and every run of the
    harness from a script is a new group — so each got its own seeded copy and
    nothing ever took one away. Measured on a Linux host running agent lanes:
    199 such directories in three days, 71 GB, all of dead groups.

    Only "pgid-" directories go, and only when no process is left in that group
    and nothing was written there for ten minutes: a pane-keyed one belongs to a
    window a person may come back to, and a group that still exists may still
    be writing. Anything that cannot be checked or removed is left alone.
    """
    import shutil
    import time

    try:
        names = os.listdir(base)
    except OSError:
        return
    now = time.time()

    def untouched(path):
        """Seconds since anything in here was written, or None if unreadable."""
        try:
            return now - max([os.path.getmtime(path)] + [
                os.path.getmtime(os.path.join(path, f)) for f in os.listdir(path)])
        except OSError:
            return None

    for name in names:
        path = os.path.join(base, name)
        # Old age takes a "pgid-" set and NOTHING else.
        #
        # It used to take anything, which meant a pane-keyed set went at five
        # days too. That is a window a person opened and may come back to, and
        # its databases are the only copy of that window's history. Measured on
        # finik, 16 December: the oldest pane-keyed set had not been written for
        # 106 hours against a threshold of 120, so it was about fourteen hours
        # from being removed while the pane it belongs to still existed.
        #
        # The reason the branch was written that way is still true: a pane-keyed
        # set is otherwise kept for ever, one per window, each hundreds of
        # megabytes. That is growth nobody bounds. But an unbounded directory is
        # a disk to watch, and a deleted history is a thing that cannot be got
        # back, so the two are not the same kind of problem.
        # Measured on finik, 22 December: this loop ran rmtree on the age
        # branch BEFORE the process group was ever checked. A window that is
        # running but has written nothing for five days lost its databases
        # underneath itself, and age was the only thing the code had asked
        # about. Age never says whose a set is.
        #
        # So the question comes first now, for every way out of this loop.
        if not _may_take(base, name, own)[0]:
            continue
        idle = untouched(path)
        if idle is None:
            continue  # unreadable, so not judged
        if idle < SWEEP_AFTER_S:
            continue  # gone, but perhaps mid-write: ten minutes of quiet first
        # Asked again, here, with nothing between this and the removal, which
        # is what the floor sweep does. The check above is separated from this
        # point by untouched(), and that reads the directory and stats every
        # file in it. A set holds hundreds of megabytes, so the walk takes real
        # time, and a group number freed before it can belong to a process that
        # started during it. A set is taken on a check that is current, or it
        # is not taken.
        _take_set(base, name, own)


def _repair_rollout_paths(directory, canonical):
    """Replace dead session paths in this window's index with shared files.

    An old database seed indexed the shared sessions while CODEX_HOME pointed
    at a temporary probe. The files survived in ~/.codex/sessions, but its
    rollout_path rows still name the deleted probe, so Codex cannot resume by
    ID. Repair only rows whose old path is gone and whose exact session file
    exists under the canonical shared directory.
    """
    import sqlite3
    from pathlib import Path

    database = Path(directory) / "state_5.sqlite"
    sessions = Path(canonical) / "sessions"
    if not database.is_file() or not sessions.is_dir():
        return
    try:
        with sqlite3.connect(database, timeout=2) as connection:
            fixes = []
            for session_id, old in connection.execute(
                "SELECT id, rollout_path FROM threads WHERE rollout_path IS NOT NULL"
            ):
                if not old or os.path.isfile(old):
                    continue
                parts = Path(old).parts
                if "sessions" not in parts:
                    continue
                suffix = parts[max(i for i, part in enumerate(parts)
                                   if part == "sessions") + 1:]
                if (len(suffix) != 4
                        or not re.fullmatch(r"\d{4}", suffix[0])
                        or not re.fullmatch(r"\d{2}", suffix[1])
                        or not re.fullmatch(r"\d{2}", suffix[2])):
                    continue
                if not re.fullmatch(
                    r"rollout-[^/]*-" + re.escape(session_id) + r"\.jsonl", suffix[3]
                ):
                    continue
                current = sessions.joinpath(*suffix)
                if current.is_file():
                    fixes.append((str(current), session_id, old))
            if fixes:
                connection.executemany(
                    "UPDATE threads SET rollout_path = ? WHERE id = ? AND rollout_path = ?",
                    fixes,
                )
    except (OSError, sqlite3.Error) as exc:
        from ..out import warn
        warn("could not repair Codex session paths (%s)" % exc)


def _unlink_shared_databases(home, canonical):
    """Take the links to the machine-wide databases out of this profile.

    The harness puts them there itself, every start: whatever CODEX_HOME says,
    each database in it becomes a link back into the canonical directory. With
    CODEX_SQLITE_HOME set the real files go elsewhere and the links are merely
    stale — except they are not merely anything. One of them is the telemetry
    database, and a start is REFUSED while another process holds a write lock
    on it. On a machine with seven of these open, a box would sit at "model:
    loading" until something let go, which is to say it would not start at all
    — while a plain run on the host, already holding the file, started fine.
    That reads as "the box is broken".

    Only links, and only inside a profile: a real database here is someone's
    data, and the canonical directory is not ours to prune.
    """
    import glob as globmodule

    if not home:
        return
    home = os.path.realpath(os.path.expanduser(home))
    if home == os.path.realpath(canonical):
        return
    for path in globmodule.glob(os.path.join(home, "*.sqlite*")):
        if os.path.islink(path):
            try:
                os.unlink(path)
            except OSError:
                pass


def _seed_databases(own, canonical):
    """Start a window's databases from the ones already built.

    Left to itself a new set is filled from every rollout on disk — fourteen
    thousand files here — and the window sits on "Waiting for startup" for
    minutes while it happens, once per window. So it starts from a copy
    instead, and only what is missing gets read.

    The canonical directory is the source: now that every window has its own,
    nothing writes there any more, which makes it the one copy that is never
    half-written. A clone on APFS costs no space and no time — 600 MB in five
    milliseconds, measured — and where the filesystem cannot clone, this is a
    plain copy, still cheaper than reading every session.

    Only the databases themselves: -wal and -shm belong to whoever had the file
    open, and a journal that does not match its database is exactly how a fresh
    start turns into "database disk image is malformed".
    """
    import glob as globmodule
    import shutil
    import subprocess

    for source in sorted(globmodule.glob(os.path.join(canonical, "*.sqlite"))):
        target = os.path.join(own, os.path.basename(source))
        if os.path.exists(target):
            continue
        try:
            if subprocess.run(["cp", "-c", source, target],
                              capture_output=True).returncode:
                shutil.copy2(source, target)
        except OSError:
            return  # an empty set still works, it is only slower


# The tables that hold a conversation, and the column that ties a row to one.
# state_5 holds the index a resume looks up. thread_history holds the body:
# this harness moved the turns of a conversation into SQLite and now writes
# almost none of them to the rollout file.
THREAD_TABLES = (
    ("state_5.sqlite", (("threads", "id"),)),
    ("thread_history_1.sqlite", (("thread_items", "thread_id"),
                                 ("thread_turns", "thread_id"))),
)

# One publisher at a time. Every one of them is a broker on this host, so a
# file lock is enough — which is the whole reason this works at all.
SHARE_LOCK = os.path.join(SQLITE_BASE, "share.lock")
SHARE_WAIT_S = 2


def _share_threads(own, canonical):
    """Make a conversation written in one window readable from every window.

    Each window gets its own databases because this harness cannot share one:
    a SQLite file written from a container and from the host at the same time
    tears, because the lock does not cross the boundary. Nothing, though, ever
    carried a window's conversations back out again, so a thread existed only
    for the window that created it.

    Measured here: the shared index knew 13,777 threads, the nine window copies
    knew between 13,780 and 13,807, and one thread the person asked for lived in
    three of the nine. Every other window answered "no rollout found for thread
    id", which reads as lost work and is a thread sitting in the window next to
    it.

    The shared set is the meeting point, and no container ever mounts it: these
    databases are not in BOX_SHARED, and a link to them is taken out of the
    profile at every start. So it has exactly one writer at a time, on this
    host, where the lock does work.

    Rows are only ever added. A thread the other side already holds is left
    exactly as that side holds it.
    """
    handle = _share_lock()
    if handle is None:
        return  # another window is at it. A start must not wait on this.
    try:
        for name, tables in THREAD_TABLES:
            mine = os.path.join(own, name)
            theirs = os.path.join(canonical, name)
            if not os.path.isfile(mine):
                continue
            try:
                if os.path.isfile(theirs):
                    _share_one(mine, theirs, tables)
                elif _version_of(mine) is not None:
                    # There is no meeting point yet. A machine set up after
                    # windows got their own databases never had one: measured
                    # on the second host here, nine window copies and not a
                    # single database in the shared home, so every window
                    # started from nothing and no thread was readable twice.
                    # The first window with something to share makes it.
                    _publish(mine, theirs)
            except (OSError, sqlite3.Error) as exc:
                from ..out import warn
                warn("could not share Codex threads through %s (%s)"
                     % (os.path.basename(theirs), exc))
    finally:
        handle.close()


def _share_lock():
    """The lock, or None when somebody else holds it.

    Never a blocking wait: this runs before every start, and a window that
    cannot share its threads this second still has to open.
    """
    import fcntl
    import time

    try:
        os.makedirs(os.path.dirname(SHARE_LOCK), mode=0o700, exist_ok=True)
        handle = open(SHARE_LOCK, "a")
    except OSError:
        return None
    for _ in range(int(SHARE_WAIT_S * 10)):
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except OSError:
            time.sleep(0.1)
    handle.close()
    return None


def _share_one(mine, theirs, tables):
    """Share one pair of databases, and say which way the rows may travel."""
    ours = shared = None
    connection = sqlite3.connect(mine, timeout=10)
    try:
        connection.execute("ATTACH DATABASE ? AS shared", (theirs,))
        ours = _schema_version(connection, "main")
        shared = _schema_version(connection, "shared")
        if ours is None or shared is None:
            return  # an empty file somebody left behind, not a database of ours
        # Down first, always: this copy is either on the same migration as the
        # shared one or on a later one, and a later schema has the columns of
        # the earlier one. So the rows fit.
        for table, key in tables:
            _copy_new_threads(connection, table, key, "shared", "main")
        # Up only on the same migration. Writing into an earlier schema would
        # mean dropping the columns it does not have yet, and the next window to
        # read the row would find the fields it needs missing.
        if ours == shared:
            for table, key in tables:
                _copy_new_threads(connection, table, key, "main", "shared")
        connection.commit()
    finally:
        connection.close()  # this detaches the other database too
    if ours is not None and shared is not None and ours > shared:
        _publish(mine, theirs)


def _publish(mine, theirs):
    """Put this window's copy where the shared one was, schema and all.

    The harness does not open the shared set any more, so nothing migrates it:
    measured here, the windows were on migration 59 of the index and 8 of the
    history while the shared copy sat on 55 and 6, four and two behind. A merge
    into it had nowhere to put the newer columns, so the shared copy could never
    learn a new thread again — which is the state this whole machine was in.

    The copy already holds every thread the shared one held: it was merged down
    first, inside the same lock. So handing the file over loses nothing and
    brings the schema forward in the one way that is certainly right, which is
    the harness's own migration of its own database.

    Copied through SQLite rather than cloned: a clone of a file another process
    is writing can tear, and this file is the one every later window starts
    from. 634 MB takes 1.1 s, measured, and this happens once per migration.
    """
    staging = theirs + ".sharing"
    try:
        os.makedirs(os.path.dirname(theirs), exist_ok=True)
        source = sqlite3.connect("file:%s?mode=ro" % mine, uri=True)
        try:
            target = sqlite3.connect(staging)
            try:
                source.backup(target)
            finally:
                target.close()
        finally:
            source.close()
        os.replace(staging, theirs)
    except (OSError, sqlite3.Error):
        for leftover in (staging, staging + "-wal", staging + "-shm"):
            try:
                os.unlink(leftover)
            except OSError:
                pass
        raise
    # The journals of the file that was here belong to a database that is gone.
    # Leaving one beside the new file is how a fresh start reads "database disk
    # image is malformed".
    for extra in ("-wal", "-shm"):
        try:
            os.unlink(theirs + extra)
        except OSError:
            pass


def _version_of(path):
    """The migration a database on its own applied, or None when it has none.

    Used before a file becomes the shared one: an empty leftover has no
    migration table, and handing that over as the meeting point would give
    every later window an empty start.
    """
    try:
        connection = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    except sqlite3.Error:
        return None
    try:
        return _schema_version(connection, "main")
    finally:
        connection.close()


def _schema_version(connection, schema):
    """The migration this database last applied, or None when it has none."""
    try:
        row = connection.execute(
            "SELECT max(version) FROM %s._sqlx_migrations" % schema).fetchone()
    except sqlite3.Error:
        return None
    return row[0] if row and row[0] is not None else None


def _shared_columns(connection, table):
    """The columns both copies of a table have, in the order the first holds them."""
    mine = [row[1] for row in connection.execute("PRAGMA main.table_info(%s)" % table)]
    theirs = {row[1] for row in connection.execute("PRAGMA shared.table_info(%s)" % table)}
    return [name for name in mine if name in theirs]


def _copy_new_threads(connection, table, key, source, target):
    """Copy the rows of the threads the target has never seen.

    By thread, not by row. Half a conversation is worse than none of it, and a
    row-level merge of a table the harness writes as well would have to decide
    which copy of a row is the current one. A thread the target does not have at
    all asks no such question.

    The missing THREADS are found first, and only then their rows. This used to
    be one statement — select every column, where the key is not in the target —
    and that asks SQLite for all ten columns of every row, so no index covers
    it and the whole table is read. On finik, measured 14 December: 2,596,345
    rows holding 26.4 GB of item_json, read at 274 MB a second, which is 143
    seconds for ONE direction. Rows travel both ways, over two tables, before
    every start: around five minutes of reading on each codex start.

    Comparing the key sets first costs two covering-index scans, and the rows
    that follow are reached by a point lookup per missing thread. Measured on
    the same pair: 5.81 seconds cold, with 1 thread missing one way and 24 the
    other. The plan is SEARCH ... USING INDEX (thread_id=?), not SCAN.
    """
    columns = _shared_columns(connection, table)
    if not columns:
        return  # one side does not have this table: an empty file, or an older set
    names = ", ".join('"%s"' % column for column in columns)
    connection.execute(
        'INSERT OR IGNORE INTO %s."%s" (%s) SELECT %s FROM %s."%s" '
        'WHERE "%s" IN (SELECT "%s" FROM %s."%s" '
        'EXCEPT SELECT "%s" FROM %s."%s")'
        % (target, table, names, names, source, table,
           key, key, source, table, key, target, table))
