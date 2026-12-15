"""MCP servers a box would otherwise lose.

Half of them cannot come along: they are native macOS binaries, and a Linux
container has nothing to run them with. So the server stays on the host and only
its stdio is carried across — a listener here, a stand-in mounted at the
server's own command path there.
"""

import json
import os
import subprocess
import sys
import time

from .. import config
from ..out import warn
from .paths import expand

# Inside a container "localhost" is the container. This is the host.
HOST_GATEWAY = "host.docker.internal"

def declared(profile):
    """The servers a BOX declares, for itself alone.

    A machine's harness config is the whole fleet's: a server written there is
    in every agent's tool list and in every box. Some belong to one box — an
    analytics service one team works with, say. So a box may declare its own,
    in the same "mcp" block that configures the others, by giving a command:

      "mcp": { "bqmcp": { "command": ["mcp-remote", "https://..."] } }

    It is bridged like any other command server: the server runs on THIS
    machine and the box gets a stand-in at the command's own path. So its
    login is this machine's login, made once, and no credential of its own
    ever enters the box.
    """
    found = {}
    for name, entry in sorted((profile.get("mcp") or {}).items()):
        if not isinstance(entry, dict):
            continue
        command = entry.get("command")
        if not command:
            continue  # the usual case: settings for a server already declared
        argv = [str(part) for part in command] if isinstance(command, (list, tuple)) \
            else [str(command)] + [str(part) for part in entry.get("args") or []]
        # The stand-in is mounted AT the command's path, so the path is what
        # the box needs: a bare name has nowhere to be mounted, and docker
        # would refuse the whole box over it.
        if not argv or not argv[0].startswith("/"):
            warn("box MCP server %r needs the command's full path, not %r"
                 % (name, argv[0] if argv else ""))
            continue
        found[name] = {"command": argv,
                       "env": dict(entry.get("env") or {}),
                       "inherit": [v for v in (entry.get("env_vars") or [])
                                   if isinstance(v, str)]}
    return found


def mcp_servers(provider, env=None, profile=None):
    """The MCP servers this harness declares that a box would otherwise lose.

    Only the ones started as a COMMAND: a server reached over http needs nothing
    from us, it is already reachable from inside the box.

    Read from the profile this run actually uses, not from the canonical home.
    An account's profile carries its own copy of the config, and the two drift:
    here one spelled a server's path through ~/Projects and the other through
    /Volumes, so the box mounted the stand-in where the harness never looked and
    reported the server missing.
    """
    spec = getattr(provider, "MCP_CONFIG", None)
    if not spec:
        return {}
    path, kind, key = spec
    path = expand(path)

    home_env = getattr(provider, "HOME_ENV", None)
    canonical = getattr(provider, "CANONICAL_HOME", None)
    in_use = (env or {}).get(home_env) if home_env else None
    if in_use and canonical:
        in_use = os.path.abspath(expand(in_use))
        canonical = os.path.abspath(expand(canonical))
        if path.startswith(canonical + os.sep):
            path = os.path.join(in_use, os.path.relpath(path, canonical))
    try:
        if kind == "toml":
            import tomllib

            with open(path, "rb") as fh:
                data = tomllib.load(fh)
        elif kind == "jsonc":
            # JSON with comments. Written by hand, so it has them.
            from .boxes import _strip_comments

            with open(path) as fh:
                data = json.loads(_strip_comments(fh.read()))
        else:
            with open(path) as fh:
                data = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        warn("could not read %s for MCP servers: %s" % (path, exc))
        return {}
    found = {}
    for name, server in (data.get(key) or {}).items():
        command = server.get("command")
        if not command:
            continue  # http/sse: the box reaches it over the network
        # Some spell the command as a string plus arguments, others as one
        # list. Both mean the same thing.
        if isinstance(command, (list, tuple)):
            argv = [str(part) for part in command]
        else:
            argv = [command] + list(server.get("args") or [])
        found[name] = {
            "command": argv,
            # "environment" is what opencode calls it; "env" everywhere else.
            "env": dict(server.get("env") or server.get("environment") or {}),
            # codex declares which variables a server expects to inherit rather
            # than spelling out their values. Inside a box nothing is inherited,
            # so the server starts without them — and one that needs them to
            # know who it is answering for simply exposes no tools, which reads
            # as "server missing" and is nothing of the kind.
            "inherit": [v for v in (server.get("env_vars") or []) if isinstance(v, str)],
        }
    # What the box declares comes last: its own word about its own servers.
    found.update(declared(profile or {}))
    return found


def _bridge_env(name, server, profile, projects):
    """The environment the host-side server runs with, for THIS box.

    A server that answers questions about code must answer about the code this
    box is for. So what the box says wins, and where it says nothing the box's
    own project is the default — a root still pointing at the whole machine
    would let one box ask about code it cannot even see.
    """
    env = dict(os.environ)
    env.update(profile.get("env") or {})
    env.update(server.get("env") or {})
    override = ((profile.get("mcp") or {}).get(name) or {}).get("env") or {}
    for key, value in override.items():
        value = expand(str(value))
        # A value that IS a path becomes the physical one. Writing
        # ~/Projects/foo where that is a symlink would otherwise key a
        # code-memory database under a second name and reindex from scratch —
        # a trap you would have to remember every time you edited the file.
        if value.startswith("/") and os.path.exists(value):
            value = os.path.realpath(value)
        env[key] = value
    # The physical path, not the one you typed: this server keys its per-project
    # database off the path it is given, so the symlinked spelling would start a
    # second database and reindex the whole project from scratch.
    if projects and "CBM_ALLOWED_ROOT" in env and "CBM_ALLOWED_ROOT" not in override:
        env["CBM_ALLOWED_ROOT"] = os.path.realpath(projects[0])
    return env


def _declared(name, server, profile):
    """The names this box or this harness SET for the server, not what it inherits.

    os.environ is most of a listener's environment and none of its declaration,
    so only what somebody wrote down is checked below.
    """
    names = list(server.get("env") or {})
    names += [v for v in (profile.get("env") or {}) if v not in names]
    names += [v for v in (((profile.get("mcp") or {}).get(name) or {}).get("env") or {})
              if v not in names]
    return names


def _complain(name, server, profile, bridge_env):
    """Say out loud what will make this server fail, instead of letting it die quiet.

    A server that cannot start leaves the harness showing one red entry and no
    reason. Measured: agy pointed codebase-memory at a snapshot directory that
    did not exist, the server exited with 'daemon session context was rejected'
    — which names a daemon, not a path — and it stayed broken for a month
    because nothing on the way said anything.

    A warning only. The server may well create the directory it was given, and
    a box that starts without one message is worth more than a box that refuses
    to start because we guessed wrong.
    """
    binary = (server.get("command") or [""])[0]
    if binary and os.sep in binary and not os.path.exists(binary):
        warn("%s: its command %s does not exist — the server cannot start" % (name, binary))
    for variable in _declared(name, server, profile):
        value = bridge_env.get(variable)
        if value and value.startswith(os.sep) and not os.path.exists(value):
            warn("%s: %s=%s does not exist — the server may refuse to start"
                 % (name, variable, value))



def _has_a_cwd(live):
    """Whether this listener can still spawn anything at all.

    A listener outlives the box that asked for it, and the directory it was
    started in can be deleted while it runs — an upgrade of the broker itself
    did exactly that. From then on every server it spawns dies at once with
    "ENOENT: process.cwd failed, uv_cwd", and the client is told only that the
    transport failed. Reusing such a listener hands a caller a dead end.

    An older listener recorded no cwd at all. That is not evidence of a
    deleted one, so it is treated as usable: a guess here would restart
    healthy listeners for nothing. Found with crew/pm on finik, 15 December.
    """
    where = live.get("cwd")
    if not where:
        return True
    return os.path.isdir(where)

def _start_bridge(name, server, profile, projects):
    """Make sure a listener for this server is up, and say how to reach it."""
    from .. import mcpbridge
    from .. import mcpserve

    # Same server, same caller identity — anything else gets its own listener.
    # Which listener this is. Same server and same caller is the same listener
    # — but ALSO the same environment: a server started once keeps whatever it
    # was started with, and a variable the person sets on the command line to
    # change how it behaves would be ignored by a listener raised before they
    # typed it. That is not a small thing when the variable decides WHO the
    # server acts as: the work is done under the wrong name, and the store
    # refuses it as read-only, which reads as a permissions problem rather than
    # as a stale process.
    #
    # So the values of the variables this server actually receives from the
    # environment are part of its identity. Change one, get your own listener.
    bridge_env = _bridge_env(name, server, profile, projects)
    matters = list(((profile.get("mcp") or {}).get(name) or {}).get("identity_env") or ())
    matters += [v for v in (profile.get("env") or {}) if v not in matters]
    matters += [v for v in (server.get("inherit") or []) if v not in matters]
    matters += [v for v in (server.get("env") or {}) if v not in matters]
    matters += [v for v in (((profile.get("mcp") or {}).get(name) or {}).get("env") or {})
                if v not in matters]

    # What this box may ASK of the server, as opposed to what the server is
    # started with. codebase-memory is the case: its allowed root governs
    # indexing, not reading, so a box with a root of its own could still read
    # every project in the shared base. The rule travels in the environment
    # because the listener already inherits it, and its name joins `matters` —
    # two boxes with different rules must never share a listener, or the
    # second one would be answered under the first one's rule.
    rule = ((profile.get("mcp") or {}).get(name) or {}).get("policy")
    if rule:
        bridge_env[mcpserve.POLICY_ENV] = json.dumps(rule, sort_keys=True)
        matters.append(mcpserve.POLICY_ENV)

    _complain(name, server, profile, bridge_env)

    key = mcpbridge.identity_key(env=bridge_env, extra=tuple(matters))
    live = mcpbridge.running(name, key)
    if live and live.get("command") == server["command"] and _has_a_cwd(live):
        return live
    # Where the package is imported FROM — this file sits in broker/box/, so
    # three levels up. It was two before the engine was split into modules,
    # and the bridge silently stopped starting: "the bridge did not come up",
    # with every MCP server missing inside the box.
    engine = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    # It used to be the cwd, which made it the SERVER's working directory too,
    # because the server inherits it. codebase-memory then took the engine
    # directory for its workspace, could not watch a path outside its allowed
    # root, and logged daemon.workspace.skipped on every request — so file
    # watching was off in every bridged session, silently, and the symptom was
    # an index that never noticed an edit. The import keeps working through
    # PYTHONPATH, and the directory a server starts in is the one it is meant
    # to be looking at.
    bridge_env = dict(bridge_env)
    bridge_env["PYTHONPATH"] = os.pathsep.join(
        [engine] + ([bridge_env["PYTHONPATH"]] if bridge_env.get("PYTHONPATH") else []))
    # A box with no project of its own used to start its servers in `engine`,
    # the broker's OWN installed lib/wrappers. That directory does not survive
    # an upgrade: bun renames the package to .old-<hash> and then removes it.
    # A listener outlives the box that asked for it, so it kept a working
    # directory that had been unlinked, and every server it spawned afterwards
    # died at once with "ENOENT: process.cwd failed, uv_cwd".
    #
    # Measured on finik, 15 December: listener pid 55370, alive 1 d 18 h, cwd
    # .bun/install/global/node_modules/.old-8FAF7E088578E628/lib/wrappers,
    # gone from disk. Six deaths in under five seconds each tripped the
    # breaker, and the refusal reached Crew as "a different MCP response".
    # Found by crew/pm from the bridge log, which is the one place it showed.
    #
    # So the fallback is the broker's own state directory: the broker makes it,
    # an upgrade never replaces it, and nothing in it invites watching.
    stable = mcpserve.state_dir()
    try:
        os.makedirs(stable, exist_ok=True)
    except OSError:
        stable = os.path.expanduser("~")
    workspace = os.path.realpath(projects[0]) if projects else stable
    if not os.path.isdir(workspace):
        workspace = stable
    # stderr is a FILE, not DEVNULL. A session's server inherits whatever the
    # listener was given, so DEVNULL here discarded everything every bridged
    # server ever said about itself — including the line a server prints when
    # it needs a person: "Please authorize this client by visiting: <url>".
    # Measured on one machine, that line was printed fourteen hundred times
    # over ten hours and existed nowhere afterwards, so the one action that
    # would have fixed the failure could not be taken. See mcpserve.log_file.
    try:
        errors = mcpserve.open_log(name, key)
    except OSError as exc:
        warn("could not open the %s bridge log: %s" % (name, exc))
        errors = subprocess.DEVNULL
    try:
        child = subprocess.Popen(
            [sys.executable, "-m", "broker.mcpbridge", "serve", name, "--key", key, "--"]
            + server["command"],
            cwd=workspace,
            env=bridge_env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors,
            start_new_session=True,  # it outlives this process: the box is its client
        )
    except OSError as exc:
        warn("could not bridge the %s MCP server: %s" % (name, exc))
        return None
    finally:
        # The child holds a descriptor of its own now. Ours would otherwise
        # travel into every box this process goes on to start.
        if errors is not subprocess.DEVNULL:
            errors.close()
    for _ in range(50):
        # Wait for the record of the listener THIS call started, by its pid.
        #
        # Any other record is the wrong answer, and two kinds of wrong record
        # are on disk. A listener is named by a key made of the caller's
        # identity and not of the command, so a server whose command changes
        # keeps its key and its old listener stays up: the wait used to return
        # that one, and the box then reached a server started with the command
        # it had the day before. Measured on finik, 13 December, when the
        # sentry server moved off mcp-remote onto a token.
        #
        # The other kind is a record whose process is gone. This wait does not
        # verify a pid — the start time costs a subprocess, fifty times over —
        # so a record is accepted on `os.kill(pid, 0)` alone, and pids are
        # handed out again. Then the connector is written with a port and a
        # secret belonging to nothing, or to a stranger's listener, which
        # reads as answers carrying an id nobody asked about. The pid of the
        # child settles both: it is ours, and it is this minute's.
        #
        # Nothing is stopped here. Taking the old listener down was tried and
        # withdrawn the same day: a connector made by `broker box connect`
        # comes through this function too, so the signal reached a listener a
        # live container was talking to, and its stream died mid-answer. Two
        # listeners under one key are harmless once each caller is given the
        # one it started. The idle one goes by its own timeout.
        live = mcpbridge.running(name, key, verify=False)
        if live and live.get("pid") == child.pid:
            return live
        if child.poll() is not None:
            break  # it is gone; the log says why, and the wait would be empty
        time.sleep(0.1)
    warn("the %s MCP bridge did not come up — it will be missing inside the box. "
         "What it said on the way is in %s" % (name, mcpserve.log_file(name, key)))
    return None
