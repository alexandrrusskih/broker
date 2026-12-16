"""Whether the launcher behind a box state record is still there.

A state record names the process that wrote it. Reading it back and asking only
"is that pid alive" is not a question about a session: a pid is a number the
kernel hands out again, so a record from 14 December matches as soon as an
unrelated process takes the number, and the wake for the real session goes
elsewhere or is dropped as ambiguous.

Three answers, never two. Everything here must tell these apart:

  dead     - the OS CONFIRMS there is no such process.
  unknown  - the OS could not be asked, or did not answer plainly.
  live     - it is there, and it is the same process the record names.

The reason that matters more than it looks: taking a live session out of
routing loses the very wake this code repairs, while leaving a dead record
behind costs one ambiguous route. The two mistakes are not the same size, so
anything unproven must land on "unknown" and be left alone.

Two rounds of this got the classification wrong, both found by agntbus/pm by
reproducing them, not by reading:

  A failure to look became a finding. _proc_started() returned None for "gone"
  and for "could not run ps" alike, and None became False.

  Then ANY non-zero exit with no output became "gone" - but ps exits non-zero
  for "Operation not permitted" and when a signal kills it, both on a LIVE pid.
  A parse failure in the group list became "the group is empty".

So existence is now asked of the kernel with a signal of 0, which answers
exactly and cannot be misread, and ps is used only for the start time of a
process already known to exist.
"""

import os
import subprocess
import time

ABSENT = "absent"
UNKNOWN = "unknown"


def _exists(pid):
    """True, False, or None when even this cannot be told.

    os.kill(pid, 0) sends nothing. It asks the kernel, and each answer is
    unambiguous:
      ProcessLookupError - there is no such process. The only proof of absence.
      PermissionError    - it EXISTS and belongs to somebody else.
      no error           - it exists.
    """
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, OverflowError, ValueError):
        return None


def proc_started(pid):
    """Start time in epoch seconds, ABSENT, or UNKNOWN."""
    here = _exists(pid)
    if here is False:
        return ABSENT
    if here is None:
        return UNKNOWN
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return UNKNOWN
    # The process exists, so a failure here is a failure to READ it. It says
    # nothing about whether it is there, and must not be read as absence.
    if out.returncode != 0:
        return UNKNOWN
    text = out.stdout.strip()
    if not text:
        return UNKNOWN
    try:
        return int(time.mktime(time.strptime(text)))
    except ValueError:
        return UNKNOWN


def is_live(entry):
    """True, False, or None for a record. None is NOT False."""
    pid = entry.get("pid")
    if not isinstance(pid, int):
        return None
    was = entry.get("pid_started")
    if not isinstance(was, int):
        return None
    now = proc_started(pid)
    if now == ABSENT:
        return False
    if now == UNKNOWN:
        return None
    return now == was


def group_gone(pgid):
    """True only when the OS lists every group and this one is not among them.

    None whenever the list cannot be trusted: ps failed, was signalled, or
    printed something that does not parse. An unreadable list is not an empty
    one - that confusion would have removed live records.
    """
    try:
        out = subprocess.run(["ps", "-axo", "pgid="],
                             capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    fields = out.stdout.split()
    if not fields:
        return None
    for field in fields:
        try:
            value = int(field)
        except ValueError:
            # One unreadable field means this is not the list it claims to be.
            return None
        if value == pgid:
            return False
    return True


def pgid_of(filename):
    """The process group a record's own name carries, or None.

    The name is the window key: the pane when there is one, the process group
    otherwise. Only the second form names a group.
    """
    stem = filename[:-len(".json")] if filename.endswith(".json") else filename
    if not stem.startswith("pgid-"):
        return None
    try:
        return int(stem[len("pgid-"):])
    except ValueError:
        return None


def is_dead(entry, filename):
    """True only for a launcher the OS confirms is gone. Never a guess.

    Two ways to be sure, and no third:
      - the record carries an identity and it no longer matches a live pid;
      - it carries none, and the pid AND the group its name holds are BOTH
        confirmed absent.

    The second exists because records written before pid_started cannot be
    judged by identity and would sit in routing for ever, returning as a
    duplicate at the next resume. agntbus/pm asked for it on the condition that
    it rest on confirmed absence and never on age.
    """
    verdict = is_live(entry)
    if verdict is False:
        return True
    if verdict is not None:
        return False
    pid = entry.get("pid")
    if not isinstance(pid, int) or proc_started(pid) != ABSENT:
        return False
    pgid = pgid_of(filename)
    if pgid is None:
        return False
    return group_gone(pgid) is True
