"""herdr-core, reachable from inside a box.

This is box/herdr.py one tool later. The fleet moved from the herdr CLI to
herdr-core, so the old stand-in points at a binary that is not there any more;
the reasoning did not change, only the name. hc is a Mach-O arm64 executable
and a Linux container has nothing to run it with, so the socket stays on the
host and only the COMMAND crosses.

What IS different is the unit the host end can refuse. herdr grouped its
commands by a noun: `herdr tab list`, `herdr agent read`. hc leads with a
verb: `hc run`, `hc ls`, `hc read`, `hc exec`. So the same first-word filter
cuts finer here, one command at a time, and a box can be given starting and
watching without being given typing.

Two commands are refused even when a box may use everything, because the
filter cannot see what they carry:

- `hc connect` is the whole API over stdin and stdout. One allowed word would
  then stand for every word, and the rule in boxes.json would say nothing.
- a bare `hc` opens the interactive picker, which inside a box has nothing to
  draw on and would hang.

Everything else is one word in the profile. `hc: true` is still everything,
and that is not a small thing: `exec` runs any program on the host, `file`
writes any file, `send` and `keys` type into any terminal — other agents'
sessions included — and `read` prints any screen. A box that needs to start
and watch its own work wants a list, not true.
"""

import subprocess
import sys

from ..out import warn
from . import bridge

KIND = "hc"
ALL = "*"

# Refused whatever the profile says — see the docstring.
NEVER = ("connect",)


def allowed(argv, groups):
    """Whether a box that may use `groups` is allowed to run this command."""
    for word in argv:
        if word.startswith("-"):
            continue  # a flag before the subcommand decides nothing
        if word in NEVER:
            return False
        return ALL in groups or word in groups
    # A bare `hc` draws a picker. Refused even where everything is allowed.
    return False


def _run(argv, binary, groups):
    """The answer to one command, with nothing of the socket in it."""
    if not allowed(argv, groups):
        word = " ".join(argv[:1]) or "a bare hc"
        if argv and argv[0] in NEVER:
            return {"out": "", "code": 1,
                    "err": "hc: %s is never bridged into a box, because the "
                           "rule in boxes.json could not then be read\n" % word}
        return {"out": "", "code": 1,
                "err": "hc: this box may run %s, not %s\n"
                       % (", ".join(sorted(groups)) or "nothing", word)}
    try:
        done = subprocess.run([binary] + argv, capture_output=True,
                              text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"out": "", "err": "hc: %s\n" % exc, "code": 1}
    return {"out": done.stdout, "err": done.stderr, "code": done.returncode}


def serve(name, binary, groups):
    """Listen for one box, answering with the real hc."""
    return bridge.serve(KIND, name, lambda argv: _run(argv, binary, groups),
                        {"groups": sorted(groups)})


def mount(provider, profile, name):
    """Give this box a stand-in for hc, if it was told it may have one.

    Returns docker arguments. A box that declares nothing gets nothing, which
    is the default: reaching the terminal manager is a privilege, not a part
    of being a box.
    """
    from .paths import USUAL_BINS, which

    want = (profile or {}).get("hc")
    if not want:
        return []
    groups = [ALL] if want is True else [str(g) for g in want]

    # Ask the system where it is, rather than writing a path down here. hc and
    # herdr-core are the same binary under two names; whichever is found is
    # the one the box gets, under the name it was found by.
    binary = which("hc") or which("herdr-core")
    if not binary:
        warn("this box asks for hc, which is neither on PATH nor in %s"
             % ", ".join(USUAL_BINS))
        return []

    return bridge.mount(KIND, name, "broker.box.hc", [binary] + groups,
                        {"groups": sorted(groups)}, "hc", [binary], "hc")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) >= 3 and argv[0] == "serve":
        return serve(argv[1], argv[2], argv[3:] or [ALL])
    sys.stderr.write("usage: hc serve <box> <binary> [command...]\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
