"""Where things are, and how they are mounted.

Every path a box deals with passes through here: what "~" means when a harness
has been handed a profile, which paths are mounted at which, and the account
file a container needs to know who you are.
"""

import os
import re
import pwd
import shutil
import subprocess

from .. import config
from ..out import die

REAL_HOME_ENV = "BROKER_REAL_HOME"


def home_dir():
    """Your home — the one you had before a profile took over $HOME.

    A provider whose credentials live in a FILE gives the harness a profile
    directory as $HOME, so by the time a box is built "~" no longer means what
    it says. Expanding it then put ~/.gemini inside the profile itself: the real
    one was never mounted, every symlink the profile makes back into it dangled,
    and agy refused to start over a file that was there all along.

    $HOME still wins when nothing has been substituted — a container, a test or
    anything else that sets it means it.
    """
    return os.environ.get(REAL_HOME_ENV) or os.environ.get("HOME") or pwd.getpwuid(os.getuid()).pw_dir


def expand(path):
    """expanduser(), but against the real home rather than the current $HOME.

    `{window}` in a path becomes this window's own key — the same one the MCP
    bridges are keyed by. It exists for state a tool insists on writing to, and
    which two runs must not share: a box's name is the same in every window, so
    a directory named after the box is one directory for all of them. Measured
    here as thirteen boxes writing into a single runner state, where one run's
    teardown deleted another's job files mid-run.
    """
    path = str(path)
    if "{window}" in path:
        path = path.replace("{window}", window_key())
    if path == "~":
        return home_dir()
    if path.startswith("~" + os.sep):
        return os.path.join(home_dir(), path[2:])
    return os.path.expanduser(path)


# Where a runtime or a tool lives when PATH does not say. The broker is not
# always started from a login shell: the Herdr app runs a plain zsh with the
# PATH launchd gives an app, /usr/bin:/bin:/usr/sbin:/sbin, and a box there said
# "docker is not installed" while Docker Desktop's docker sat in /usr/local/bin.
# Homebrew's directories, then the per-user installs of Docker Desktop, OrbStack
# and Rancher Desktop.
USUAL_BINS = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin",
              "~/.docker/bin", "~/.orbstack/bin", "~/.rd/bin")


def which(name):
    """Where `name` runs from: PATH first, then the usual places.

    Found only in a usual place, its directory joins the end of PATH for
    everything started from here: docker runs its credential helper by name,
    and Docker Desktop puts that helper beside docker. At the end, so whatever
    PATH already chose still wins.
    """
    found = shutil.which(name)
    if found:
        return found
    found = shutil.which(name, path=os.pathsep.join(expand(d) for d in USUAL_BINS))
    if found:
        os.environ["PATH"] = os.pathsep.join(
            part for part in (os.environ.get("PATH"), os.path.dirname(found)) if part)
    return found

def history_key(workdir):
    """The directory name claude files a working directory's sessions under.

    Every character outside A-Z, a-z and 0-9 becomes a dash, not the separators
    alone: ~/.local is filed as -Users-me--local. Replacing only the slash named
    a directory the harness never opens for any path with a dot in it.
    """
    return re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(workdir))


def window_key():
    """What tells one window from another, for paths that must not be shared.

    The terminal pane when there is one — that is what a person means by "this
    window" — and otherwise the process group, so two runs in the same shell
    still differ. Never empty: a path with nothing in it would quietly become
    the shared one this exists to avoid.
    """
    from .. import mcpbridge

    key = mcpbridge.identity_key()
    if key:
        return re.sub(r"[^A-Za-z0-9_.-]", "-", key)
    return "pgid-%d" % os.getpgrp()


def terminal():
    """The managed terminal this launch was typed in, or "" outside one.

    A Herdr pane, or a herdr-core terminal — the Herdr Mac app runs its agents
    there, and those set HC_TERMINAL_ID instead of a pane. Either one is what
    agntbus wakes: the pane by name, the terminal by the process in front of it,
    which is this launcher. So the box's chat has to reach box/state in both.
    The window key is not this: herdr-core numbers terminals per server, so the
    process group still tells its windows apart.
    """
    return os.environ.get("HERDR_PANE_ID") or os.environ.get("HC_TERMINAL_ID") or ""


# Inside a container "localhost" is the container. This is the host.
def _paths(profile, key):
    """Each path a box lists, as (what to mount, where it lands inside).

    Usually those are the same — a project keeps its own path, which is what
    makes session history and --resume work. They differ when a box needs its
    OWN copy of something the host also has: a directory a shared tool insists
    on writing to, where two boxes writing into one place would mix their state.
    Then the box names where it really is and where the tool expects it.
    """
    for entry in profile.get(key) or []:
        if isinstance(entry, dict):
            source = os.path.abspath(expand(entry.get("source") or ""))
            target = os.path.abspath(expand(entry.get("target") or source))
            if not entry.get("source"):
                die("a path in the box lists no source: %r" % (entry,))
            # Its own, so it has to exist before the box can start.
            if not os.path.exists(source):
                os.makedirs(source, mode=0o700, exist_ok=True)
            yield source, target
        else:
            path = os.path.abspath(expand(entry))
            yield path, path


def _passwd_file(runtime, image):
    """An /etc/passwd that knows who you are inside the box.

    The box runs as your own uid, which no image has an account for — and some
    tools refuse to start without one: ssh dies with "No user exists for uid
    501" before it reads a single option, which takes the Windows test offload
    with it. So the image's own passwd gets one line appended and is mounted
    back over itself. Built once and cached; the file it is built from changes
    about as often as the image is rebuilt.
    """
    cache = os.path.join(config.CONFIG_DIR, "box", "passwd-%s" % image.replace("/", "_").replace(":", "_"))
    if os.path.exists(cache):
        return cache
    try:
        base = subprocess.run([runtime, "run", "--rm", "--entrypoint", "cat", image, "/etc/passwd"],
                              capture_output=True, text=True, timeout=120)
        if base.returncode != 0:
            return None
    except (OSError, subprocess.SubprocessError):
        return None
    user = os.environ.get("USER") or "user"
    line = "%s:x:%d:%d::%s:/bin/bash\n" % (user, os.getuid(), os.getgid(), home_dir())
    try:
        os.makedirs(os.path.dirname(cache), mode=0o700, exist_ok=True)
        tmp = cache + ".new"
        with open(tmp, "w") as fh:
            fh.write(base.stdout if base.stdout.endswith("\n") else base.stdout + "\n")
            fh.write(line)
        os.chmod(tmp, 0o644)
        os.replace(tmp, cache)
    except OSError:
        return None
    return cache


def _bind(source, target, mode="rw"):
    """One bind mount, source and target given separately.

    _mount below is for a path kept at its own name, and it binds the physical
    path as well. Everything that lands somewhere ELSE — a stub, a shim, a blank
    file over a secret, a staged config — wants exactly one bind and said so by
    writing the docker argument out by hand, nineteen times. This is that line.
    """
    flag = ",readonly" if mode == "ro" else ""
    return ["--mount", "type=bind,source=%s,target=%s%s" % (source, target, flag)]


def _mount(host, mode="rw", target=None):
    """Mount a path at its own path — and at its physical one too, if they differ.

    ~/Projects/foo is often a symlink to /Volumes/.../foo. Inside the box only
    the name you gave would exist, and that breaks things that resolve symlinks
    on the host: a bridged MCP server answers with /Volumes/... paths, and the
    harness inside cannot open a single one of them. Mounting both costs one
    more bind of the same source.
    """
    flag = ",readonly" if mode == "ro" else ""
    target = target or host
    args = ["--mount", "type=bind,source=%s,target=%s%s" % (host, target, flag)]
    # Only when the path is kept as-is: a redirected mount is already somewhere
    # else on purpose, and its physical twin would land on top of the original.
    physical = os.path.realpath(host)
    if target == host and physical != host:
        args += ["--mount", "type=bind,source=%s,target=%s%s" % (physical, physical, flag)]
    return args


def _empty_dir():
    """A directory to cover a subtree with, so the box cannot walk into one.

    The twin of _empty_file, for a path that has to stay a directory. Read-only
    on purpose: a tool that writes under a covered path then fails loudly with
    EROFS and names the path, while a tmpfs would take the write, answer yes,
    and lose it when the container ends. A person reading an error finds the
    cause; a person reading nothing does not.
    """
    blank = os.path.join(config.CACHE_DIR, "box-empty-dir")
    os.makedirs(blank, mode=0o555, exist_ok=True)
    return blank


def _empty_file():
    """A file to cover a credentials path with, so the box cannot read one."""
    blank = os.path.join(config.CACHE_DIR, "box-empty")
    os.makedirs(os.path.dirname(blank), mode=0o700, exist_ok=True)
    if not os.path.exists(blank):
        with open(blank, "w"):
            pass
        os.chmod(blank, 0o600)
    return blank


