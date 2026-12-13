"""Reaching the machine's own MCP servers from inside a box.

Half of them cannot come along: they are native macOS binaries, and a Linux
container has nothing to run them with. Copying them into the image
is not an option either — they are private tools with their own dependencies,
and an image that bundles them goes stale the moment they change.

So the server stays on the host and only its stdio is carried across. On the
host a listener accepts one connection per client and hands it a freshly spawned
server; inside the box a tiny client connects and becomes a pipe. The harness
sees exactly what it saw before: a command that speaks MCP on stdin and stdout.

Why TCP and not a unix socket: not because a socket cannot cross. It can, and
that was measured after this file first claimed otherwise. It is that there is
no socket to share in the first place — a stdio server is spawned per client,
one process per connection, so the host end has to listen for connections
anyway. A loopback port does that, through host.docker.internal, and it is
reachable by every process on the machine. So the first line a client sends is
a secret handed to it in the environment, and a connection that does not match
is closed before a server is spawned.
"""

import hashlib
import json
import os
import signal
import socket
import sys
import threading

from .mcpserve import _pump, _state_file, serve

# A bridged server inherits the environment of whatever raised it, and then
# outlives that shell. agentbus is the clear case: it takes its bus identity
# from the Herdr pane it was started in, so a listener raised from one pane and
# reused from another would post to the bus as the wrong agent, in the wrong
# workspace. So a listener belongs to the identity that raised it, and a
# different identity gets its own.
IDENTITY_ENV = ("HERDR_PANE_ID", "HERDR_WORKSPACE_ID", "AGENTBUS_HOME")


def identity_key(env=None, extra=()):
    env = os.environ if env is None else env
    seen = [(name, env.get(name) or "") for name in tuple(IDENTITY_ENV) + tuple(extra)]
    if not any(value for _, value in seen):
        return ""
    digest = hashlib.sha1(repr(sorted(seen)).encode()).hexdigest()[:8]
    return digest


def running(name, key="", verify=True):
    """The live listener for this server AND this caller identity, or None.

    `verify` asks the system whether that pid is still the process that wrote
    the file, which costs a subprocess. Pass False where the answer is already
    known — waiting for a listener this very call has just spawned — so that
    a fifty-step poll does not become fifty extra processes per server.
    """
    try:
        with open(_state_file(name, key)) as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        return None
    try:
        os.kill(state["pid"], 0)
    except (OSError, KeyError, TypeError):
        return None
    # Alive is not the same as OURS. A state file outlives the listener it
    # describes, pids are handed out again, and a box wired to a recycled one
    # talks to a stranger's process or to a port nobody is answering — which
    # reads as a server that accepts the connection and never replies. The
    # start time recorded when the listener came up settles it: it matches for
    # the process that wrote the file and for no other.
    #
    # A record with no start time in it was written by an older listener. That
    # used to fall back to the pid alone, on the reasoning that such records
    # last only the few minutes it takes to replace them. They do not: a
    # listener removes a record only when it still names itself, so one left by
    # a process that was killed outright stays until something writes over it.
    # So a record that cannot be checked is not used. The cost is one listener
    # started that need not have been. The cost of the other answer is a
    # connector wired to a stranger's port, which reads as answers carrying an
    # id nobody asked about.
    from .mcpserve import started

    was = state.get("started")
    if verify and not was:
        return None
    if verify and started(state["pid"]) != was:
        return None
    return state


def connect(host, port, token):
    """The client end, run INSIDE the box: become a pipe to the host's server."""
    with socket.create_connection((host, int(port))) as conn:
        conn.sendall(token.encode() + b"\n")
        # The SERVER's end is what the main thread waits on, and stdin is the
        # daemon. The other way round hangs: when the server dies, the thread
        # carrying its output finishes quietly, while the main thread sits in
        # sys.stdin.read1() for as long as the client keeps stdin open — and a
        # client waiting for an answer keeps it open forever. So the pipe never
        # ended, stdout was never closed, and a server that had gone read as
        # one still thinking. This way both ends finish: the server's EOF ends
        # the main thread, and stdin's EOF shuts the write side down.
        inp = threading.Thread(
            target=_pump,
            args=(sys.stdin.buffer, conn, lambda: conn.shutdown(socket.SHUT_WR)),
            daemon=True)
        inp.start()
        _pump(conn, sys.stdout.buffer)
    return 0


def _bow_out(signum, frame):
    """Turn a termination signal into an ordinary exit, so finallys run."""
    raise SystemExit(0)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "serve":
        name = argv[1]
        command = argv[argv.index("--") + 1:]
        # The caller works out which listener this is and SAYS so, rather than
        # letting this process work it out again from its own environment. It
        # cannot: what the listener is started with is not what the caller was
        # holding — the bridge is given the server's own variables on top — so
        # the two arrived at different answers, the listener registered under
        # one name and the caller waited five seconds for the other. Every
        # bridged server then reported itself missing inside the box, while the
        # http ones, which need no bridge, connected fine.
        key = argv[argv.index("--key") + 1] if "--key" in argv[:argv.index("--")] else identity_key()
        # A plain `kill` must reach serve()'s finally, where the spawned
        # servers are taken down. Without this the default disposition ends
        # the process outright: the listener's state file stays on disk and
        # every server it had spawned is re-parented to launchd and kept.
        # Ctrl-C already arrives as KeyboardInterrupt and unwinds correctly;
        # SIGKILL cannot be caught by anything and is not claimed here.
        #
        # Installed at the entry point and not in serve(): the signal
        # disposition belongs to a process, and serve() is also importable.
        signal.signal(signal.SIGTERM, _bow_out)
        return serve(name, command, key)
    if argv and argv[0] == "connect":
        # Inside the box everything comes from the environment the shim sets.
        return connect(os.environ["BROKER_MCP_HOST"],
                       os.environ["BROKER_MCP_PORT"],
                       os.environ["BROKER_MCP_TOKEN"])
    sys.stderr.write("usage: mcpbridge serve <name> -- <command...> | mcpbridge connect\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
