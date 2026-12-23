"""The container command line: every flag that makes a box a box."""

import errno
import os
import re
import socket
import sys

from ..out import die, warn
# Imported as modules, not as names: a test that replaces one of these replaces
# it where it lives, and a bound name here would keep pointing at the original.
from . import (browser, clones, environ, extras, harness, hc, herdr, http_mcp, mcp,
               nested,
               report, shim)
from .mcp import HOST_GATEWAY
from .paths import (USUAL_BINS, _bind, _empty_dir, _mount, _paths, expand, history_key,
                    home_dir, which)


def _must_exist(name, host):
    """Refuse a listed path that is not there, and say which it is.

    Directories are the ordinary case, but not the only one a box has a use
    for: a single file, and a unix socket — the terminal manager's, for a box
    that is meant to reach it. The check was os.path.isdir, so both were
    refused with "does not exist" about a path that plainly did, which sends
    whoever reads it looking for the wrong thing.

    A file bound in this way carries the warning the harness home already
    carries: a bind mount holds the inode it was given, so a file rewritten
    atomically out here goes stale inside. For a socket that means a box
    started before the server restarted is talking to nothing.
    """
    if os.path.exists(host):
        return
    die("the '%s' box lists %s, which does not exist" % (name, host))


def _in_use(address, port):
    """Whether this host port is already answered by something else.

    Docker takes a published port when it CREATES a container, and refuses the
    whole container when the port is gone: `docker run` exits 125 before the
    harness starts a single line. Measured, and it cost an hour: the aic
    profile publishes one port for the dev server, the box holding that server
    had it, and every later box in the same profile died at creation. The
    screen showed the broker's banner, then the resume line the exit path
    prints, and no error at all — the box looked like a harness that starts and
    stops for no reason.

    One profile serves many boxes, and only one of them can hold a port. So a
    taken port is not a reason to refuse the box: the second box wants the
    project and the harness, not the port the first one is already serving on.

    The probe deliberately does NOT set SO_REUSEADDR. The question here is the
    one docker will ask — may this address and port be bound right now — and
    that flag answers a different question, about a socket that closed.

    Only EADDRINUSE counts. An address that this machine does not have
    (Tailscale down, so the address in the profile resolves to nothing) fails
    with EADDRNOTAVAIL, which is not a port conflict: leave the flag in place
    and let docker say what is wrong in its own words.
    """
    try:
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        probe = socket.socket(family, socket.SOCK_STREAM)
    except OSError:
        return False  # cannot ask; let docker answer
    try:
        probe.bind((address, int(port)))
    except OSError as exc:
        return exc.errno == errno.EADDRINUSE
    finally:
        probe.close()
    return False


def _ports(name, profile):
    """Host ports this box answers on — the only way IN to a container.

    Out is already open: host.docker.internal resolves inside a box and Docker
    Desktop carries it to the host's own loopback. In is not, and a published
    port is the one thing in a profile that can be reached from OTHER machines.
    So the address is part of the setting rather than a default:

        "ports": [5173]                     127.0.0.1:5173 -> 5173
        "ports": ["5173:5173"]              127.0.0.1:5173 -> 5173
        "ports": ["100.64.0.2:5173:5173"]   that address alone
        "ports": ["0.0.0.0:5173:5173"]      every network this machine is on

    A bare number binds LOOPBACK, which is the opposite of what docker does
    with `-p 5173:5173` — docker publishes that to every interface. A dev
    server nobody meant to leave the machine should not reach the LAN because
    somebody wrote the short form. Reaching it from another machine is spelled
    out, and the address a person spells is usually the one Tailscale gave them.

    Docker takes a published port at creation and never after, so changing this
    takes effect the next time the box starts.
    """
    want = (profile or {}).get("ports")
    if not want:
        return []
    if not isinstance(want, (list, tuple)):
        want = [want]
    args = []
    for entry in want:
        if isinstance(entry, bool) or not isinstance(entry, (int, str)):
            die("the '%s' box asks to publish %r, which is not a port" % (name, entry))
        text = str(entry).strip()
        parts = text.split(":")
        if len(parts) == 1:
            address, host_port, box_port = "127.0.0.1", parts[0], parts[0]
        elif len(parts) == 2:
            address, host_port, box_port = "127.0.0.1", parts[0], parts[1]
        elif len(parts) == 3:
            address, host_port, box_port = parts
        else:
            die("the '%s' box asks to publish '%s': expected [address:]host:box"
                % (name, text))
        for number in (host_port, box_port):
            if not number.isdigit() or not 1 <= int(number) <= 65535:
                die("the '%s' box asks to publish '%s': '%s' is not a port number"
                    % (name, text, number))
        if _in_use(address, host_port):
            warn("the '%s' box does not publish %s:%s — that port is already "
                 "held, most likely by another box of this profile. This box "
                 "runs without it; the one holding the port keeps serving. "
                 "Find it with: docker ps --format '{{.ID}} {{.Ports}}'"
                 % (name, address, host_port))
            continue
        args += ["-p", "%s:%s:%s" % (address, host_port, box_port)]
    return args


def command(provider, name, profile, argv, env, remote=False, companions=()):
    """The full container command line for this run.

    `companions` are the other harnesses the box carries (box/companions.py),
    each with the environment its own account was installed into.
    """
    runtime = profile.get("runtime") or "docker"
    binary = which(runtime)
    if not binary:
        die("%s is not installed — the '%s' box asks for it (looked on PATH and in %s)"
            % (runtime, name, ", ".join(USUAL_BINS)))

    home = home_dir()
    # A box with its own Dockerfile runs its own image, built from the base.
    image = profile.get("image") or (
        "broker-box-%s" % re.sub(r"[^a-zA-Z0-9_.-]", "-", name).lower()
        if profile.get("dockerfile") else "broker-box")

    cmd = [binary, "run", "--rm", "--init"] + _limits(profile)
    if sys.stdin.isatty() and sys.stdout.isatty():
        cmd.append("-it")
    cmd += nested.flags(name, profile, binary)
    cmd += environ.carried(profile, env, home, name)
    # $HOME itself is a tmpfs owned by that uid. Without it the harness cannot
    # write to its own home: the container creates missing mount points as root,
    # and mounting the real home instead would hand the box everything in it.
    # The directories below land on top of this, so what is mounted survives and
    # what is not is discarded with the container.
    #
    # Executable, deliberately. Docker mounts a tmpfs noexec by default, and
    # that default cost a day here: a browser unpacked into ~/.cache refused to
    # start with EACCES while its permissions read as executable, and it looked
    # like something was wiping the environment. Nothing was. A box is already a
    # container with only the directories it was given — forbidding execution
    # inside its own home protects nothing that the box itself does not.
    cmd += ["--tmpfs", "%s:uid=%d,gid=%d,mode=0700,exec" % (home, os.getuid(), os.getgid())]
    # ...and the same for ~/.config, which tools expect to be able to write to.
    # Mounting anything below it makes the container create the directory
    # itself, owned by root — and then `glab` cannot make its config directory
    # and refuses to run at all. Read-only mounts land on top of this.
    cmd += ["--tmpfs", "%s:uid=%d,gid=%d,mode=0700,exec"
            % (os.path.join(home, ".config"), os.getuid(), os.getgid())]
    # Every other directory a mount point needs above it — ~/.bun for a bun
    # cache at ~/.bun/install/cache, ~/.cache for a session database below it —
    # is derived from the mounts themselves at the end of this function. See
    # _parents: named by hand, one of them is always the one nobody named yet.

    mounted = []
    cmd += extras.tools(binary, image, name, profile, home)
    cmd += extras.gitlab(profile, env, name, home)
    # The terminal manager, for a box that was told it may reach it. Its own
    # socket cannot cross into a container on this platform, so the command
    # crosses instead — see box/hc.py. Both names are offered because the
    # fleet moved from the herdr CLI to herdr-core, and a profile may still
    # name either. The browser bridge is the same shape: the window opens on
    # the host, only the URL crosses.
    bridged = (hc.mount(provider, profile, name)
               + herdr.mount(provider, profile, name)
               + browser.mount(profile, name))
    cmd += bridged

    writable = list(_paths(profile, "rw"))
    for host, target in writable:
        _must_exist(name, host)
        cmd += _mount(host, "rw", target)
    for host, target in _paths(profile, "ro"):
        _must_exist(name, host)
        cmd += _mount(host, "ro", target)

    # Where work happens: the paths as the box sees them.
    projects = [target for _, target in writable]

    # Last, so every path it covers is already mounted under it.
    cmd += _exclusions(profile, projects + [t for _, t in _paths(profile, "ro")], name)

    # Start where you started, when that is inside the box; otherwise in the
    # first writable project, so a bare `claude --box work` lands somewhere real.
    # The physical path, not the one you typed. Tools that key work off the
    # directory resolve symlinks first, and a run started from ~/Projects/foo —
    # a link to /Volumes/.../foo — is not recognised as the same project: here
    # that sent a build to the wrong repository identity and failed it on a
    # missing package, which looks nothing like a path problem.
    cwd = os.path.realpath(os.getcwd())
    inside = any(cwd == p or cwd.startswith(p + os.sep) for p in map(os.path.realpath, projects))
    workdir = cwd if inside else (os.path.realpath(projects[0]) if projects else home)
    cmd += ["-w", workdir]

    cmd += extras.own_copies(provider, profile, name)

    inherited, claimed = {}, {}
    cmd += _harness(provider, profile, env, name, remote, mounted, projects, claimed,
                    inherited, workdir)
    # The other harnesses this box carries, each set up exactly as it would be
    # as the box's own. Two of them may want the same thing at the same place —
    # the same MCP server, the same writable cache — and docker refuses a
    # container with a mount point named twice, so the second asking is dropped.
    for other, other_env in companions:
        cmd += environ.companion(env, other_env)
        cmd += _unclaimed(cmd, _harness(other, profile, other_env, name, remote, mounted,
                                        projects, claimed, inherited, workdir))

    # After every home is mounted, because it narrows one of them.
    cmd += _private_history(provider, projects, workdir)
    for other, _ in companions:
        cmd += _unclaimed(cmd, _private_history(other, projects, workdir))

    for variable, value in sorted(inherited.items()):
        cmd += ["-e", "%s=%s" % (variable, value)]
    if claimed or bridged:
        # Docker Desktop resolves this name already; Colima and plain Linux
        # need to be told, and saying it twice costs nothing. The bridges need
        # it as much as a claimed MCP server does: the stand-in they mount
        # dials this same name, and a box with a bridge and no MCP server used
        # to be given the shim and no way to resolve where to send it.
        cmd += ["--add-host", "%s:host-gateway" % HOST_GATEWAY]

    # The way in, for a box running something a browser has to reach. Nothing
    # is published unless the profile says so, and what it says includes the
    # address — see _ports.
    cmd += _ports(name, profile)

    # What a harness needs set only inside a box — opencode's permission model,
    # which has no flag — is a variable like any other, and the box says it:
    # environ.own below, from "env" in boxes.json. The engine adds nothing of
    # its own here.
    cmd += environ.own(profile)

    # The one place a box may say which chat is in it. See box/report.py: the
    # directory is its whole authority, and the pane is never in it.
    #
    # AFTER environ.own, which is the box's own settings and documented to win
    # over everything above it. Before it, a box could name
    # AGNTBUS_SESSION_REPORT_DIR in its own "env" and send its reports
    # somewhere else — or nowhere — and this is the one variable a box must not
    # be able to choose. Docker takes the LAST -e for a repeated name, so this
    # is the last word.
    cmd += report.flags(name)

    # ...and the directories the mounts above would otherwise have the container
    # create for itself. Last, so it sees every mount any part of this made.
    cmd += _parents(cmd, home)

    cmd.append(image)
    cmd.append("broker-box-entry")
    cmd.append(provider.BIN)
    if profile.get("mcp") is not False:
        cmd += http_mcp.codex_args(provider, env, profile)

    # Flags the box hands the harness, before what you typed — so a flag you
    # pass on the command line still wins. They come from the box's own "args"
    # and from nowhere else. The engine used to add a harness's danger flags by
    # itself, on the grounds that a box IS the externally sandboxed environment
    # those flags describe. The owner's answer: a box says what its harness may
    # do, in the file he edits. So "__defaults" in boxes.json carries what every
    # box passes, and a box tightens or widens it per harness:
    #
    #   "args": { "codex": ["--full-auto"], "claude": ["--permission-mode", "plan"] }
    #
    # A plain list applies to every harness in the box.
    extra = profile.get("args")
    if isinstance(extra, dict):
        extra = extra.get(provider.NAME) or []
    flags = [str(flag) for flag in extra or []]
    # What is already on the command line wins, and a flag that CARRIES A VALUE
    # has to be weighed as the pair it is. Weighing each word on its own was
    # right while every one of these was a lone switch like
    # --dangerously-skip-permissions. The first pair broke it: with
    # ["--model", "argon-high"] in the profile and `--model other` typed, the
    # flag was seen as present and skipped while its value was not, so the
    # value was appended on its own — and a bare word on a harness command line
    # is the PROMPT. The model's name would have gone silently into the
    # question.
    # ...and a flag this list ALREADY GAVE must not go a second time. The two
    # sources that feed it, "__defaults" and the box itself, name the same
    # switch often — and codex 0.166 refuses a repeat outright ("cannot be used
    # multiple times"), prints its usage and exits before the session starts.
    # Only what this loop appended counts: the docker command above carries
    # words of its own, and `-c` there is codex's MCP override, not a flag
    # anybody meant to pass twice.
    given = []

    def present(flag):
        return (flag in argv or flag in given
                or any(a.startswith(flag + "=") for a in argv + given))
    position = 0
    while position < len(flags):
        flag = flags[position]
        value = flags[position + 1] if position + 1 < len(flags) else None
        pair = (flag.startswith("-") and value is not None
                and not value.startswith("-"))
        position += 2 if pair else 1
        if present(flag):
            continue
        cmd.append(flag)
        given.append(flag)
        if pair:
            cmd.append(value)
            given.append(value)

    cmd += argv
    return cmd


# What one box may take of the machine. Keyed by the docker flag so a profile
# reads the way the runtime does, and so a value the owner writes by hand needs
# no translation here.
#
# Only "pids" has a default. On 15 December finik died of ENFILE: the system
# file table filled, page-ins began to fail, three processes took SIGBUS on
# their own memory and the third was launchd, so the kernel panicked. Measured
# the morning after: fourteen box containers, every one of them with
# nanocpus=0, mem=0 and no pid limit, holding 600 processes between them with
# nothing above. The broker set no limit anywhere - a grep for --cpus,
# --memory, --pids-limit and --ulimit over the whole box path matched nothing.
#
# 512 is five times the busiest box measured that morning (100 processes), so
# it cannot bite work that behaves, and it turns "the machine dies" into "one
# box stops". Agreed with finik/pm, 16 December.
#
# cpus and memory stay OFF unless a profile asks. A pid ceiling stops a fork
# storm; a memory ceiling does something different - it turns a box that needs
# more into a box that is killed, and a build that would have finished slowly
# does not finish at all. That is the owner's call per box, not a default.
def _private_history(provider, projects, workdir):
    """Give the box its OWN session history and none of anybody else's.

    A harness may name part of its home that must not travel whole. The whole
    of it is already mounted by now, so this covers the named subtree with a
    tmpfs - empty, writable, the container's own - and then mounts the box's own
    projects back on top of it. Docker orders mounts by the depth of their
    target, so the deeper ones win wherever they overlap.

    Its own is what it mounts AND where it starts. A box given a parent
    directory starts in one project under it, and the harness files that
    session under the project, not under the parent. With the parent's history
    alone, --resume found nothing, and a new session was written to the tmpfs
    and lost with the container. Measured on mini, 23 December: a box over
    /Volumes/hdd/Projects, a session in Projects/anki, "No conversation found".

    Writable, not read-only, and that is the opposite of what 'exclude' does.
    The reason is what happens on a miss: a box that starts a session in some
    directory it was not given writes a new project folder here, and under a
    read-only cover that write FAILS and takes the session with it. Under the
    tmpfs it succeeds and is forgotten when the container ends, while every
    project the box was actually given keeps its history on the host.

    Nothing is deleted and nothing moves. The host's tree is untouched; only
    what the box can see of it changes.
    """
    args = []
    for entry in getattr(provider, "BOX_HOME_PRIVATE", ()):
        host = expand(entry)
        if not os.path.isdir(host):
            continue
        args += ["--tmpfs", "%s:uid=%d,gid=%d,mode=0700,exec"
                 % (host, os.getuid(), os.getgid())]
        # By key, not by path: two paths can share one, and docker refuses a
        # container that names a mount point twice.
        for key in dict.fromkeys(history_key(p) for p in projects + [workdir]):
            own = os.path.join(host, key)
            # Made now when it is missing, so the first session in a new
            # project is kept instead of living on the tmpfs and vanishing.
            try:
                os.makedirs(own, mode=0o700, exist_ok=True)
            except OSError:
                continue
            args += _bind(own, own, "rw")
    return args


def _exclusions(profile, mounted, name):
    """Cover a subtree the box has no business reading, inside a path it mounts.

    Docker holds one host handle per file and directory a container touches
    inside a bind mount, and does not give them back while the container lives.
    On 15 December that filled the system file table on finik and panicked the
    kernel: 126560 of the virtual machine's handles stood under ONE subtree,
    .medulla/tester/jobs, spread over 398 job directories. The agents holding
    them never run the tester and had no use for a single one of those files.

    A bind of a parent does not open anything by itself - it maps a path. The
    handles appear when something inside reads a file through that map. So an
    empty directory over the subtree removes the only road to it.

    Covering a path the box does not mount does NOTHING, and silence there is
    the dangerous answer: the owner reads the profile, believes the subtree is
    closed, and it is open. So it is said out loud.
    """
    args = []
    inside = [os.path.realpath(target) for target in mounted]
    for entry in profile.get("exclude") or []:
        target = os.path.abspath(expand(entry))
        real = os.path.realpath(target)
        if not any(real == p or real.startswith(p + os.sep) for p in inside):
            warn("box %s excludes %s, which it does not mount: nothing is covered"
                 % (name, target))
            continue
        args += _bind(_empty_dir(), target, "ro")
    return args


LIMITS = (("pids", "--pids-limit", "512"),
          ("cpus", "--cpus", None),
          ("memory", "--memory", None))


def _limits(profile):
    """The resource flags for this box, from the profile and the defaults."""
    asked = profile.get("limits")
    if asked is None:
        asked = {}
    if not isinstance(asked, dict):
        warn("limits for this box is not a table, so none are set")
        return []
    args = []
    for key, flag, fallback in LIMITS:
        value = asked.get(key, fallback)
        # false turns a default off. A box the owner wants uncapped says so.
        if value is False or value is None or value == "":
            continue
        args += [flag, str(value)]
    return args


def _harness(provider, profile, env, name, remote, mounted, projects, claimed, inherited,
             workdir=None):
    """Everything one harness needs in the box: its home, its account, its MCP."""
    args = []
    # ...and anywhere else this harness insists on writing. Mounting a file
    # deep under $HOME makes the container create its parents as root, and the
    # harness — which runs as you — then cannot make a sibling directory next
    # to its own database: "EACCES: permission denied, mkdir". Naming the
    # directory here gets it owned by you before anything is mounted into it.
    for directory in getattr(provider, "BOX_WRITABLE", ()):
        args += ["--tmpfs", "%s:uid=%d,gid=%d,mode=0700,exec"
                 % (expand(directory), os.getuid(), os.getgid())]

    (own, http_config, http_config_mounted, http_mode,
     settings_mounted) = harness.own_home(provider, profile, env, name, mounted)
    args += own
    args += extras.databases(provider, env)
    args += clones.blank(provider, name, mounted)
    args += clones.readonly(provider, mounted)
    args += clones.private(provider, profile, env, name)

    canonical = expand(getattr(provider, "CANONICAL_HOME", "~"))
    args += harness.siblings(provider, canonical)

    args += harness.chosen_home(provider, env, name, remote, mounted, canonical)
    if http_config and not http_config_mounted:
        args += _bind(http_config[0], http_config[2], http_mode)

    args += harness.settings(provider, profile, env, name, canonical, http_config,
                             settings_mounted, workdir)
    args += environ.credentials(provider, env, remote)

    # MCP servers that exist only on this machine. Half of them cannot come
    # along at all — some are native macOS binaries — so the server
    # stays on the host and only its stdio is carried across. The shim is
    # mounted AT THE COMMAND'S OWN PATH, which means the harness's own config
    # needs no rewriting: it already points there. Servers reached over http are
    # left alone; the box can dial them itself.
    if profile.get("mcp") is False:
        return args
    # Several servers can share one command and differ only in its arguments —
    # every remote MCP server reached through mcp-remote does. A shim is
    # mounted at the command's path, so there is one shim for all of them, and
    # it tells them apart by the arguments it is handed.
    by_command = {}
    for server_name, server in sorted(mcp.mcp_servers(provider, env, profile).items()):
        by_command.setdefault(server["command"][0], []).append((server_name, server))

    for target, group in sorted(by_command.items()):
        if target in claimed:
            # The same server declared by another harness in this box is the
            # same server: its shim is already there.
            continue
        routes = {}
        for server_name, server in group:
            live = mcp._start_bridge(server_name, server, profile, projects)
            if not live:
                continue
            for variable in server.get("inherit") or []:
                if os.environ.get(variable) and variable not in inherited:
                    inherited[variable] = os.environ[variable]
            routes[server_name] = (tuple(server["command"][1:]), live)
        if not routes:
            continue
        claimed[target] = ", ".join(sorted(routes))
        if len(routes) == 1:
            only = list(routes)[0]
            written = shim._write_shim(provider, only, routes[only][1])
        else:
            written = shim._write_shim_many(provider, target, routes)
        args += _bind(written, target, "ro")
    return args


def _parents(cmd, home):
    """Claim each directory a mount point's own parents would create as root.

    Docker makes a missing mount point and every parent above it itself, owned
    by root. Under a box's home that is a directory the box then cannot write
    to, and the failure names the child rather than the cause: "EACCES:
    permission denied, mkdir".

    Measured on one machine, where six boxes of twelve had ~/.cache owned by
    root:root — the codex session database is mounted at
    ~/.cache/broker-box/codex-db/<id>, so the container made ~/.cache on the
    way to it, and a gate that wanted ~/.cache/acme/pre-push-gates could not
    have it.

    This was being cured one path at a time: ~/.bun and ~/.bun/install above,
    ~/.config above that, and a provider's own BOX_WRITABLE list. Every new
    mount deep under home is then the same bug again, found by whoever it
    breaks. The parents are derivable from the mounts themselves, so derive
    them.

    Only under home, and only where nothing is mounted already: a directory
    inside a bind-mounted project is the HOST's, and a tmpfs over it would hide
    what is really there. Everything else below home sits on the home tmpfs and
    is empty regardless, so claiming it hides nothing.
    """
    binds, taken = set(), set()
    for flag, value in zip(cmd, cmd[1:]):
        target = _target(flag, value)
        if not target:
            continue
        taken.add(target)
        if flag == "--mount":
            binds.add(target)

    want = set()
    for target in taken:
        parent = os.path.dirname(target)
        while parent.startswith(home + os.sep):
            want.add(parent)
            parent = os.path.dirname(parent)

    args = []
    for directory in sorted(want - taken):
        if any(directory.startswith(bind + os.sep) for bind in binds):
            continue
        args += ["--tmpfs", "%s:uid=%d,gid=%d,mode=0700,exec"
                 % (directory, os.getuid(), os.getgid())]
    return args


def _target(flag, value):
    if flag == "--tmpfs":
        return value.split(":", 1)[0]
    if flag == "--mount":
        for part in value.split(","):
            if part.startswith("target="):
                return part[len("target="):]
    return None


def _unclaimed(cmd, args):
    """`args` without the mounts `cmd` already has at the same place."""
    taken = {_target(flag, value) for flag, value in zip(cmd, cmd[1:])} - {None}
    kept = []
    for flag, value in zip(args[::2], args[1::2]):
        target = _target(flag, value)
        if target in taken:
            continue
        if target:
            taken.add(target)
        kept += [flag, value]
    return kept
