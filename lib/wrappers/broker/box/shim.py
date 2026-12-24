"""The stand-in a box runs in place of an MCP server that stayed on the host."""

import hashlib
import json
import os
import re
import socket

from .. import config
from ..out import warn
from .mcp import HOST_GATEWAY
from .paths import window_key


# The shim carries its own client, so the image has to know nothing about any of
# this — it only needs python3, which a harness image has anyway.
SHIM_TEMPLATE = "\n".join([
    "#!/usr/bin/env python3",
    "# Written by the broker: %(name)s runs on the host; this is the wire to it.",
    "import json, os, socket, sys, threading",
    "HOST, PORT, TOKEN = %(host)s, %(port)d, %(token)s",
    "",
    "",
    "def pump(src, dst, done=None):",
    "    try:",
    "        while True:",
    "            if hasattr(src, 'recv'):",
    "                chunk = src.recv(65536)",
    "            else:",
    "                # read1: read() would block for a full buffer and deadlock",
    "                chunk = src.read1(65536) if hasattr(src, 'read1') else src.read(65536)",
    "            if not chunk:",
    "                break",
    "            if hasattr(dst, 'sendall'):",
    "                dst.sendall(chunk)",
    "            else:",
    "                dst.write(chunk)",
    "                dst.flush()",
    "    except (OSError, ValueError):",
    "        pass",
    "    finally:",
    "        if done:",
    "            try:",
    "                done()",
    "            except OSError:",
    "                pass",
    "",
    "",
    "def handover(conn):",
    "    \"\"\"Tell a word from the bridge itself apart from the server's MCP.",
    "",
    "    The listener answers a refusal BEFORE any MCP flows - a start the",
    "    breaker held off, or a server that would not spawn - and that answer",
    "    carries no id, because no request has been read yet. Piping it to",
    "    stdout put a stranger among the answers, and a strict client said only",
    "    that the response was unknown. The reason reached nobody. Measured on",
    "    finik, 15 December: hours of 'a different MCP response' over a deleted",
    "    working directory that the listener named in its very first line.",
    "",
    "    So the first line is read here and nowhere else. A word from the bridge",
    "    goes to stderr, where a client shows diagnostics. Anything else belongs",
    "    to the server and is passed on untouched, byte for byte.",
    "    \"\"\"",
    "    head = b''",
    "    while b'\\n' not in head:",
    "        chunk = conn.recv(65536)",
    "        if not chunk:",
    "            # Not a word: the listener closed. The pump ends at once and",
    "            # the client sees the transport go, which is the truth here.",
    "            return False",
    "        head += chunk",
    "    line, rest = head.split(b'\\n', 1)",
    "    try:",
    "        message = json.loads(line)",
    "    except ValueError:",
    "        message = None",
    "    if isinstance(message, dict) and 'error' in message and 'jsonrpc' not in message:",
    "        sys.stderr.write('broker: %%s\\n' %% (message['error'],))",
    "        sys.stderr.flush()",
    "        return True",
    "    sys.stdout.buffer.write(line + b'\\n')",
    "    if rest:",
    "        sys.stdout.buffer.write(rest)",
    "    sys.stdout.buffer.flush()",
    "    return False",
    "",
    "",
    "# IPv4 explicitly. The host's name resolves to both families in here, the",
    "# v6 address has no route, and it is tried first — so a bridge that is",
    "# simply not running reported 'Network is unreachable' from the v6 attempt",
    "# instead of 'Connection refused' from the one that matters, and sent",
    "# whoever read it looking at the network.",
    "addresses = socket.getaddrinfo(HOST, PORT, socket.AF_INET, socket.SOCK_STREAM)",
    "family, kind, proto, _, address = addresses[0]",
    "with socket.socket(family, kind, proto) as conn:",
    "    conn.connect(address)",
    "    conn.sendall(TOKEN.encode() + b'\\n')",
    "    # The SERVER's end is what the main thread waits on, and stdin is the",
    "    # daemon. The other way round hangs: when the server dies, the thread",
    "    # carrying its output finishes quietly, while the main thread sits in",
    "    # sys.stdin.read1() for as long as the client keeps stdin open — and a",
    "    # client waiting for an answer keeps it open forever. The node shim",
    "    # below never had this, because it destroys stdin when the socket",
    "    # closes. This way both ends finish on their own.",
    "    # The request goes out BEFORE the first line is read. An MCP server",
    "    # says nothing until it is asked, so reading first left both ends",
    "    # waiting for each other until the client gave up at 30 seconds.",
    "    inp = threading.Thread(target=pump,",
    "                           args=(sys.stdin.buffer, conn,",
    "                                 lambda: conn.shutdown(socket.SHUT_WR)),",
    "                           daemon=True)",
    "    inp.start()",
    "    refused = handover(conn)",
    "    if not refused:",
    "        pump(conn, sys.stdout.buffer)",
    "# Not a plain return: the thread above may sit in a read of stdin, and the",
    "# interpreter aborts when it cannot take that lock back at shutdown. All",
    "# that was written is flushed already.",
    "os._exit(1 if refused else 0)",
    "",
])


# The same wire for a container that has node and no python. Written for Crew,
# which is removing python from its own image: a connector the box itself can
# run is no use to them if it needs an interpreter they no longer ship. Same
# protocol, same secret on the first line, so the listener cannot tell the two
# apart — which is the point. Streams rather than a hand-written pump: node
# does the backpressure the python version has to do by hand with read1.
SHIM_TEMPLATE_JS = "\n".join([
    "#!/usr/bin/env node",
    "// Written by the broker: %(name)s runs on the host; this is the wire to it.",
    '"use strict";',
    'const net = require("net");',
    "const HOST = %(host)s, PORT = %(port)d, TOKEN = %(token)s;",
    "",
    "// IPv4 explicitly, for the reason the python connector gives: the host's",
    "// name resolves to both families in here, the v6 address has no route and",
    "// is tried first, so a bridge that is simply not running reported an",
    "// unreachable network instead of the refused connection that matters.",
    "const conn = net.connect({host: HOST, port: PORT, family: 4});",
    "",
    'conn.on("connect", () => {',
    '  conn.write(TOKEN + "\\n");',
    "  // stdin's end half-closes the socket, which is the SHUT_WR the server",
    "  // waits for; stdout is not ours to close, so the other way does not end.",
    "  process.stdin.pipe(conn);",
    "  // The pipe to stdout is attached below, once the first line has been",
    "  // read: see the python shim for why it cannot simply be piped.",
    "});",
    "",
    "// A word from the bridge itself - a start the breaker held off, a server",
    "// that would not spawn - arrives before any MCP and carries no id. Piped",
    "// to stdout it became a stranger among the answers, and the client said",
    "// only that the response was unknown, so the reason reached nobody.",
    "let head = Buffer.alloc(0), decided = false;",
    'conn.on("data", (chunk) => {',
    "  if (decided) return;  // the pipe below carries everything after this",
    "  head = Buffer.concat([head, chunk]);",
    "  const at = head.indexOf(10);",
    "  if (at < 0) return;",
    "  decided = true;",
    "  const line = head.subarray(0, at), rest = head.subarray(at + 1);",
    "  let message = null;",
    '  try { message = JSON.parse(line.toString("utf8")); } catch (error) { message = null; }',
    '  if (message && typeof message === "object" && !Array.isArray(message)',
    '      && "error" in message && !("jsonrpc" in message)) {',
    '    process.stderr.write("broker: " + String(message.error) + "\\n");',
    "    process.exitCode = 1;",
    "    process.stdin.destroy();",
    "    conn.destroy();",
    "    return;",
    "  }",
    "  process.stdout.write(line);",
    '  process.stdout.write("\\n");',
    "  if (rest.length) process.stdout.write(rest);",
    "  conn.pipe(process.stdout, {end: false});",
    "});",
    "",
    "// Never process.exit here: it would drop whatever stdout has still to",
    "// flush. Releasing stdin lets the process end once the pipes are empty.",
    'conn.on("close", () => process.stdin.destroy());',
    'conn.on("error", (error) => {',
    "  process.exitCode = 1;",
    '  process.stderr.write("broker bridge: " + error.message + "\\n");',
    "  process.stdin.destroy();",
    "  conn.destroy();",
    "});",
    "",
])

# One command, several servers. mcp-remote is the case this exists for: every
# remote MCP server is reached by the same binary and differs only in the URL
# it is given, so a shim mounted at that binary's path has to serve them all.
# It picks by the arguments it is called with, which is exactly what the
# harness already passes.
SHIM_TEMPLATE_MANY = "\n".join([
    "#!/usr/bin/env python3",
    "# Written by the broker: these servers run on the host; this is the wire.",
    "import json, os, socket, sys, threading",
    "HOST = %(host)s",
    "# argv of the server, as the harness calls it -> the listener for it.",
    "ROUTES = json.loads(%(routes)s)",
    "",
    "",
    "def pump(src, dst, done=None):",
    "    try:",
    "        while True:",
    "            if hasattr(src, 'recv'):",
    "                chunk = src.recv(65536)",
    "            else:",
    "                chunk = src.read1(65536) if hasattr(src, 'read1') else src.read(65536)",
    "            if not chunk:",
    "                break",
    "            if hasattr(dst, 'sendall'):",
    "                dst.sendall(chunk)",
    "            else:",
    "                dst.write(chunk)",
    "                dst.flush()",
    "    except (OSError, ValueError):",
    "        pass",
    "    finally:",
    "        if done:",
    "            try:",
    "                done()",
    "            except OSError:",
    "                pass",
    "",
    "",
    "want = json.dumps(sys.argv[1:])",
    "route = ROUTES.get(want)",
    "if route is None and len(ROUTES) == 1:",
    "    # Called with arguments nobody declared, and only one server lives",
    "    # here: that is who was meant, and guessing beats refusing.",
    "    route = list(ROUTES.values())[0]",
    "",
    "",
    "def handover(conn):",
    "    \"\"\"As in the single-server shim: a bridge word to stderr, MCP on.\"\"\"",
    "    head = b''",
    "    while b'\\n' not in head:",
    "        chunk = conn.recv(65536)",
    "        if not chunk:",
    "            # Not a word: the listener closed. The pump ends at once and",
    "            # the client sees the transport go, which is the truth here.",
    "            return False",
    "        head += chunk",
    "    line, rest = head.split(b'\\n', 1)",
    "    try:",
    "        message = json.loads(line)",
    "    except ValueError:",
    "        message = None",
    "    if isinstance(message, dict) and 'error' in message and 'jsonrpc' not in message:",
    "        sys.stderr.write('broker: %%s\\n' %% (message['error'],))",
    "        sys.stderr.flush()",
    "        return True",
    "    sys.stdout.buffer.write(line + b'\\n')",
    "    if rest:",
    "        sys.stdout.buffer.write(rest)",
    "    sys.stdout.buffer.flush()",
    "    return False",
    "",
    "",
    "if route is None:",
    "    sys.stderr.write('broker bridge: no server declared for %%s\\n' %% want)",
    "    raise SystemExit(1)",
    "",
    "addresses = socket.getaddrinfo(HOST, route['port'], socket.AF_INET, socket.SOCK_STREAM)",
    "family, kind, proto, _, address = addresses[0]",
    "with socket.socket(family, kind, proto) as conn:",
    "    conn.connect(address)",
    "    conn.sendall(route['token'].encode() + b'\\n')",
    "    # The request goes out BEFORE the first line is read. An MCP server",
    "    # says nothing until it is asked, so reading first left both ends",
    "    # waiting for each other until the client gave up at 30 seconds.",
    "    inp = threading.Thread(target=pump,",
    "                           args=(sys.stdin.buffer, conn,",
    "                                 lambda: conn.shutdown(socket.SHUT_WR)),",
    "                           daemon=True)",
    "    inp.start()",
    "    refused = handover(conn)",
    "    if not refused:",
    "        pump(conn, sys.stdout.buffer)",
    "# Not a plain return: the thread above may sit in a read of stdin, and the",
    "# interpreter aborts when it cannot take that lock back at shutdown. All",
    "# that was written is flushed already.",
    "os._exit(1 if refused else 0)",
    "",
])

SHIM_TEMPLATES = {"py": SHIM_TEMPLATE, "js": SHIM_TEMPLATE_JS}


def _write_shim(provider, name, live):
    """A stand-in for the server's command, to be mounted at its own path.

    One file per window, not one per server. A bind mount holds the INODE it
    was given, and writing this file replaces the inode — so a box starting up
    used to pull the shim out from under every box already running the same
    harness. Inside those, the mount went stale: `ls` showed the entry as
    `-?????????`, the harness could no longer start its server, and the only
    clue was that it had been fine until somebody opened another box. Which is
    exactly what it looks like when a bridge "randomly" drops.
    """

    directory = os.path.join(config.CONFIG_DIR, "box", "shims", provider.NAME)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    return _write(os.path.join(directory, "%s-%s" % (name.replace("/", "_"), window_key())),
                  name, live)


def _put(path, body):
    """Write the connector at a path that spells out what is in it.

    The name carries a digest of the body, so a connector that changed is a NEW
    file and the old one is left alone. Two things want that. A box already
    running has the old file bind-mounted: replacing it would leave that mount
    pointing at an inode nothing links to, and the box inside sees the shim
    vanish. And Docker Desktop resolves a bind source through its own cache of
    the host filesystem — a path it once found missing comes back "bind source
    path does not exist" for minutes afterwards, with the file sitting right
    there. Measured on this machine: four runs in a row, cured by writing the
    next connector under a name Docker had never looked for.

    Replacing a file that already says the same thing costs an inode, and the
    cost is not abstract: Docker Desktop resolves a bind source through its own
    cache of the host filesystem, and a source replaced microseconds before
    `docker run` comes back as "bind source path does not exist" — with the
    file sitting right there. Measured on this machine, three runs in a row,
    while the shim's content had not changed at all.
    """
    path = "%s-%s" % (path, hashlib.sha256(body.encode("utf-8")).hexdigest()[:8])
    try:
        if open(path).read() == body:
            return path
    except OSError:
        pass
    tmp = path + ".new"
    with open(tmp, "w") as fh:
        fh.write(body)
    os.chmod(tmp, 0o700)  # it carries the connection secret
    os.replace(tmp, path)
    return path


def _beside(out):
    """The connector file names that already sit beside this --out path."""
    directory = os.path.dirname(out) or "."
    stem = os.path.basename(out) + "-"
    try:
        return [e for e in os.listdir(directory)
                if e.startswith(stem) and len(e) == len(stem) + 8]
    except OSError:
        return []


def _connector_port(body):
    """The port a connector dials, or None when the text does not say.

    Both templates put it in one assignment, and the name is the same in
    either language: `HOST, PORT, TOKEN = ...` in python, `const HOST = ...,
    PORT = ...` in node.
    """
    found = re.search(r"PORT\s*=\s*(\d+)|PORT,\s*TOKEN\s*=\s*[^,]+,\s*(\d+)", body)
    if not found:
        return None
    return int(found.group(1) or found.group(2))


def _answers(port):
    """Whether anything is listening where a connector points."""
    from .. import mcpserve

    try:
        with socket.create_connection((mcpserve.bind_address(), port), timeout=0.5):
            return True
    except OSError:
        return False


def _sweep_dead_connectors(out, keep):
    """Remove the connectors beside this one whose listener is gone.

    A connector's path carries a digest of its body, and the body carries the
    listener's port and secret. So a new listener means a new path, and _put
    leaves the old file alone on purpose: a container may still have it
    mounted and running.

    A connector whose port nobody answers is the other case. A listener never
    comes back on the port it had — the next one binds a fresh one — so that
    file can only mislead. Left in place it gives a caller that mounts a
    remembered name a file that exists, a mount that succeeds, and nothing at
    the far end. Measured on finik, 13 December: every bridged server in one
    container read as "mounted but no listener" at the same moment, because
    every listener had been replaced at the same moment. Removing the file
    turns that into "bind source path does not exist", which says where the
    fault is.
    """
    directory = os.path.dirname(out) or "."
    stem = os.path.basename(out) + "-"
    try:
        beside = os.listdir(directory)
    except OSError:
        return []
    gone = []
    for entry in beside:
        if not entry.startswith(stem) or len(entry) != len(stem) + 8:
            continue
        path = os.path.join(directory, entry)
        if os.path.realpath(path) == os.path.realpath(keep):
            continue
        try:
            with open(path) as fh:
                port = _connector_port(fh.read())
        except OSError:
            continue
        if port is None or _answers(port):
            continue  # unreadable or still answering: leave it alone
        try:
            os.unlink(path)
            gone.append(entry)
        except OSError:
            pass
    return gone


def _write(path, name, live, lang="py", target="container"):
    """The connector itself, written atomically and 0700.

    `target` decides which address it dials. A container reaches the host by
    the gateway NAME, which is the default and what every box uses. A caller on
    this machine cannot: host.docker.internal resolves only inside a container,
    and a host process asking for it gets "nodename nor servname provided".
    Measured on this machine, which is how Crew's host dispatchers found it.
    So a host connector dials exactly what the listener bound.
    """
    try:
        template = SHIM_TEMPLATES[lang]
    except KeyError:
        raise ValueError("unknown connector language %r — use 'py' or 'js'" % lang)
    if target not in ("host", "container"):
        raise ValueError("unknown connector target %r — use 'host' or 'container'" % target)
    if target == "host":
        from .. import mcpserve

        where = mcpserve.bind_address()
    else:
        where = HOST_GATEWAY
    # Quoting belongs to the language the file is in, so the template asks for
    # an already-quoted value. The name only reaches a comment, but a newline
    # in it would end that comment and leave the rest of the name as code —
    # and since the CLI took a name as an argument, that name is now input.
    quote = repr if lang == "py" else json.dumps
    body = template % {"name": name.replace("\n", " ").replace("\r", " "),
                       "host": quote(where),
                       "port": live["port"], "token": quote(live["token"])}
    return _put(path, body)



def _write_shim_many(provider, target, routes):
    """One shim for every server that shares a command, keyed by its argv.

    `routes` maps a server name to (argv-after-the-command, live listener).
    The file is named after the command rather than a server, because that is
    what it stands in for, and still carries the window key for the reason
    _write_shim gives.
    """

    directory = os.path.join(config.CONFIG_DIR, "box", "shims", provider.NAME)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    table = {json.dumps(list(argv)): {"port": live["port"], "token": live["token"]}
             for _, (argv, live) in sorted(routes.items())}
    body = SHIM_TEMPLATE_MANY % {"host": repr(HOST_GATEWAY),
                                 "routes": repr(json.dumps(table, sort_keys=True))}
    path = os.path.join(directory, "%s-%s"
                        % (os.path.basename(target).replace("/", "_"), window_key()))
    return _put(path, body)


def connect_mcp(name, command, out, env=None, roots=(), inherit=(), lang="py",
                identity=(), target="container"):
    """A connector for a host MCP server, for a container that is not a box.

    Written for Crew, which builds its own container and needs the same bridge:
    the server stays on this machine and only its stdio crosses. The listener's
    port, its secret and the text of the connector stay in here; the caller
    gets a file that speaks MCP on stdin and stdout.

      name     the server as the host's own config calls it
      command  its argv on the host, a list
      out      where to write the connector
      env      what the server needs in its environment
      roots    the paths it may be asked about; the first is the one a
               root-scoped server is pinned to, physical path, as for a box
      inherit  names of host variables the listener carries into the server
      lang     the language the connector is written in, "py" or "js". The
               wire is the same either way; pick the interpreter the
               container actually has.
      identity names of variables that decide whether a live listener may be
               reused, beyond those `env` already names. Pass the one that
               carries the allowed root when it arrives through `roots`:
               nothing else would tell two callers with different roots apart,
               and they would share one listener answering about one of them.
      target   who runs the connector: "container" (the default, and what a box
               needs) or "host". They differ only in the address dialled, and
               the wrong one fails at connect time rather than quietly — see
               _write. A dispatcher running on this machine needs "host".

    A live listener is reused only when its command AND its caller identity
    match — the identity folds in the pane, the workspace, the bus home, every
    variable named in `env`, and the effective allowed root. Two callers that
    differ in any of those get their own listener, which is the whole point:
    a server answering about code must answer about the caller's code.

    Returns the path written. Raises LookupError when no listener could be
    started.

    One path per concurrent container. A bind mount holds the inode it was
    given and this replaces the file, so sharing one path between two live
    containers pulls the connector out from under the first — which looks
    exactly like a bridge dropping at random.
    """
    from .mcp import _start_bridge

    server = {"command": list(command), "env": dict(env or {}), "inherit": list(inherit)}
    # identity_env says which values decide whether a listener may be reused,
    # and identity_key hashes the VALUES of the names it is given. So a root
    # that arrives through `roots` is in no environment yet and would not be
    # part of the identity at all: two callers differing only in their root
    # would share one listener, and it would answer about one of them.
    #
    # This used to be solved by naming ["CBM_ALLOWED_ROOT"] here — one MCP
    # server's variable, in the call every other server also goes through. It
    # held only while that server was the only caller. The root goes into the
    # environment under a name of OURS instead, which _start_bridge then folds
    # in like any other, so the property holds for every server and the caller
    # has no flag to remember. `identity` stays for anything else it wants
    # counted.
    bridge = dict(env or {})
    if roots:
        bridge.setdefault("BROKER_MCP_ROOT", os.path.realpath(str(roots[0])))
    profile = {"env": bridge,
               "mcp": {name: {"identity_env": [str(v) for v in identity]}}}
    live = _start_bridge(name, server, profile, [str(r) for r in roots])
    if not live:
        raise LookupError("no listener for the %r MCP server could be started" % name)
    before = set(_beside(out))
    path = _write(out, name, live, lang, target)
    # Say it out loud when the path moved. The caller has to mount THIS path,
    # and a pipeline that mounts a name of its own gets a file that exists and
    # a listener that does not. Silence here cost crew a conveyor for an hour.
    if before and os.path.basename(path) not in before:
        warn("the %s connector is at a new path, because its listener is new: %s "
             "— mount this one, not the name you had" % (name, path))
    for dead in _sweep_dead_connectors(out, path):
        warn("removed a stale %s connector beside it: %s — nothing answered its port"
             % (name, dead))
    return path
