"""Starting a box: the terminal here, the container there."""

import os
import shlex
import shutil
import subprocess
import sys
import time

from .. import config
from ..out import die, warn
from . import boxes, environ, report, state, watch
from .companions import companions
from .run import command
from .sync import _sync_back
from .sessions import (_exit_note, _pin_session, _session_from_argv,
                       _session_it_named, _session_path)
from .store import _remember, _resume_hint, _session_from_store
from .terminal import (_guard_terminal, _restore_terminal, _terminal_state,
                       _through_terminal)
from .paths import expand, which


def _daemon_is_up(binary):
    """Whether this runtime's daemon answers at all.

    `version` and not `info`: it is the one call that talks to the server and
    returns before anything is enumerated — 56ms here against a live daemon,
    and a non-zero exit the moment the socket is dead.
    """
    try:
        probe = subprocess.run([binary, "version", "--format", "{{.Server.Version}}"],
                               capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0 and bool(probe.stdout.strip())


DAEMON_POLL = 3
DAEMON_WAIT = 180
DAEMON_WAIT_ENV = "BROKER_DOCKER_WAIT"

# A box needs room before it needs anything else. It clones databases, mounts
# a report directory and writes a session, and every one of those is a write.
#
# Measured on finik, 8 December: the volume reached 100 per cent with 103 MB
# free and 96 per cent of its inodes used. Nothing crashed and nothing said
# so. sqlite could not make a write-ahead log, so bus mail was accepted and
# never stored; Docker Desktop's VM died and never came back, while the app
# itself stayed up and answered every call with an empty engine error. The
# machine looked alive from the outside and could not do one useful thing.
#
# So this refuses early and names the number. Inodes get their own floor
# because they ran out FIRST: 20950 transcript directories of scratch
# sessions took the inodes long before they took the space.
ROOM_FLOOR_GB = 5
ROOM_FLOOR_ENV = "BROKER_DISK_FLOOR_GB"
INODE_FLOOR = 200000


def _room(path):
    """(free GiB, free inodes) for the volume holding `path`, or (None, None)."""
    import shutil

    try:
        free = shutil.disk_usage(path).free / float(1 << 30)
    except OSError:
        return None, None
    try:
        inodes = os.statvfs(path).f_favail
    except (OSError, AttributeError, ValueError):
        inodes = None
    return free, inodes


def _room_floor():
    raw = os.environ.get(ROOM_FLOOR_ENV)
    if raw is None:
        return ROOM_FLOOR_GB
    try:
        return max(0, float(raw))
    except ValueError:
        warn("%s is not a number (%r) - the floor stays %g GB"
             % (ROOM_FLOOR_ENV, raw, ROOM_FLOOR_GB))
        return ROOM_FLOOR_GB


def _check_room(name, again):
    """Refuse the box while the volume it writes to is below the floor.

    Set BROKER_DISK_FLOOR_GB=0 to start anyway. The message names what is
    worth looking at first, because "no space left" on its own sends a person
    to the wrong place: the pools that grow here are per-window database
    copies and old transcripts, not anything a project put there.
    """
    floor = _room_floor()
    free, inodes = _room(os.path.expanduser("~"))
    if free is None:
        return
    short_space = floor > 0 and free < floor
    short_inodes = inodes is not None and inodes < INODE_FLOOR
    if not (short_space or short_inodes):
        return
    said = ["the '%s' box needs room to start and this volume has little left:" % name]
    if short_space:
        said.append("  %.1f GB free, under the %g GB floor" % (free, floor))
    if short_inodes:
        said.append("  %d inodes free, under the %d floor - files, not bytes, "
                    "run out first here" % (inodes, INODE_FLOOR))
    said.append("look at these two first, because both rebuild themselves:")
    said.append("  ~/.cache/broker-box/codex-db   one database set per window")
    said.append("  ~/.claude/projects             one directory per session")
    said.append("then start the box again with:")
    said.append("  %s" % again)
    said.append("or set %s=0 to start anyway." % ROOM_FLOOR_ENV)
    die("\n".join(said))


def _daemon_budget():
    """How many seconds to wait for the daemon before giving up.

    Docker Desktop answers about a minute after its own processes appear, and
    that minute is exactly when a reboot restarts the panes. Measured on 30
    November: the engine started at 12:21:32, the broker asked it at 12:22:04,
    and every box in every pane died on that one line, 32 seconds too early.
    """
    raw = os.environ.get(DAEMON_WAIT_ENV)
    if raw is None:
        return DAEMON_WAIT
    try:
        return max(0, int(raw))
    except ValueError:
        warn("%s is not a number (%r) - the box waits %d seconds instead"
             % (DAEMON_WAIT_ENV, raw, DAEMON_WAIT))
        return DAEMON_WAIT


def _again(provider, asked, argv):
    """The line that starts this box again, as the caller typed it.

    The wait says it before the wait starts, because the pane scrolls: a
    message that is only printed at the end is a message nobody reads.
    """
    parts = [getattr(provider, "BIN", "the harness")] + list(argv) + ["--box", asked]
    return " ".join(shlex.quote(str(part)) for part in parts)


def _wait_for_daemon(binary, runtime, again=None, budget=None):
    """Whether the daemon answers, after a wait if it does not answer now.

    It prints what to do at once and then waits quietly. A box started by hand
    needs the message, and a box that a reboot started needs the wait. Set
    BROKER_DOCKER_WAIT=0 to refuse to wait, or to a number of seconds.
    """
    if _daemon_is_up(binary):
        return True
    budget = _daemon_budget() if budget is None else budget
    if budget <= 0:
        return False
    warn("the %s daemon does not answer - start Docker Desktop. "
         "This box waits up to %d seconds for it." % (runtime, budget))
    if again:
        warn("if that wait runs out, start this box again with:\n  %s" % again)
    deadline = time.monotonic() + budget
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        time.sleep(min(DAEMON_POLL, left))
        if _daemon_is_up(binary):
            warn("the %s daemon answers now - the box starts" % runtime)
            return True


def _over_ssh(cmd, machine, name):
    """The same container command, run on another machine instead of this one.

    Only the terminal stays here. The image, the project and the harness are all
    over there, so the paths in the command are that machine's paths — a box
    describes what it may touch, and a machine says where those things live on
    it. Anything the machine does not redirect is passed through unchanged,
    which is right when both sides keep a project in the same place and wrong
    silently when they do not, so a machine that differs must say so.
    """
    swaps = sorted((machine.get("paths") or {}).items(), key=lambda kv: -len(kv[0]))

    def moved(value):
        for mine, theirs in swaps:
            mine = expand(mine)
            if value == mine or value.startswith(mine + os.sep):
                return expand(theirs) + value[len(mine):]
        return value

    # ONLY the source half of a bind mount is a path on the other machine.
    # Everything else that looks like a path — the target of a mount, the
    # working directory, a tmpfs, $HOME — is a path INSIDE the container, and
    # the whole point of a box is that those stay the same wherever it runs.
    # Rewriting them would move the box's own furniture and break --resume.
    out = []
    for part in cmd:
        if part.startswith("type=bind,source="):
            head, _, rest = part.partition("source=")
            source, sep, tail = rest.partition(",")
            out.append(head + "source=" + moved(source) + sep + tail)
        else:
            out.append(part)

    target = machine.get("ssh")
    if not target:
        die("machine '%s' has no \"ssh\" target in %s" % (name, boxes.PATH))
    # -t: a harness is a full-screen program and needs a terminal on the far
    # side. Without it the pane comes up in line mode and nothing redraws.
    ssh = ["ssh", "-t", "-o", "ServerAliveInterval=20", "-o", "ServerAliveCountMax=120", target]
    return ssh + ["--"] + [shlex.quote(part) for part in out]


def _proved(provider, session, workdir, env):
    """The id back, but only when a session of that name is on disk.

    For an id the broker GUESSED. A harness that files its sessions where we
    can see them makes this one glob, and it is the difference between a way
    back and a sentence that looks like one.
    """
    if not session or isinstance(session, (list, tuple)):
        return session
    if not getattr(provider, "SESSION_GLOB", None):
        return session  # nothing to check it against
    return session if _session_path(provider, session, workdir, env) else None


def exec_box(provider, asked, argv, env, account=None):
    """Run the container, then say how to come back to it."""
    # `asked` is what was typed, and what the way back will say; `name` is what
    # the box's state is kept under. They differ only for `--box .`.
    name, profile, asked = boxes.resolve(asked)
    if asked == boxes.HERE:
        warn("--box . writes to %s" % ", ".join(profile["rw"]))
    # A terminal manager watches the pane's foreground process to know what runs
    # in it. From here on that process is `docker`, which hides the harness
    # behind it — Herdr documents the way out: a wrapper says which agent it
    # stands for, and the manager reads its screen as it would any other.
    if os.environ.get("HERDR_PANE_ID") and not os.environ.get("HERDR_AGENT"):
        os.environ["HERDR_AGENT"] = provider.NAME

    remote, machine, argv = boxes.take_remote(argv)
    # Asked for before anything is built on the assumption it is there. Without
    # this, a stopped Docker produced three messages and no answer: the registry
    # cache warned (it is never allowed to be fatal), `docker run` printed the
    # daemon's own "Cannot connect" line, and then this function said "Resume it
    # in this box with: …" — the command that had just failed, offered as the way
    # back into a box that never came up.
    #
    # Only for a local run: a remote box's daemon is on the far machine, and the
    # one here may well be stopped and irrelevant.
    if not remote:
        runtime = profile.get("runtime") or "docker"
        binary = which(runtime)
        again = _again(provider, asked, argv)
        if binary and not _wait_for_daemon(binary, runtime, again):
            die("the %s daemon did not answer — start Docker Desktop, then run:"
                "\n  %s" % (runtime, again))
        # After the daemon and before anything is built: the clone, the report
        # directory and the session file are all writes, and a volume with
        # nothing left fails each of them in a different place.
        _check_room(name, again)
    # The other harnesses the box carries, with their accounts picked here.
    others = companions(provider, profile, env)
    pinned, argv = _pin_session(provider, argv)
    # Which pane this box belongs to, and the chat in it when we named it.
    state.claim(name, provider, pinned, env)
    # The box's own half of the same answer: it writes its session id into one
    # directory of ours, and this reads it while the container lives. Started
    # before `command`, because command mounts that directory.
    watcher = watch.Watcher(name, provider, pinned)
    cmd = command(provider, name, profile, argv, env, remote=remote, companions=others)
    shadow_root = os.path.join(config.CONFIG_DIR, "box", "profiles") + os.sep
    shadows = [part.partition("source=")[2].partition(",")[0]
               for part in cmd if part.startswith("type=bind,source=")
               and part.partition("source=")[2].startswith(shadow_root)]
    if remote:
        # Sessions, databases and MCP bridges all belong to the machine the box
        # runs on, and none of them reach across. Say so once, rather than let
        # it be discovered by something behaving oddly.
        warn("box '%s' runs on %s: its sessions and bridged MCP servers live there, not here"
             % (name, remote))
        cmd = _over_ssh(cmd, machine, remote)
    # A secret goes in docker's own environment, never on its command line,
    # which every account here reads through `ps` (see environ.by_name). Not
    # for a remote box: ssh carries no environment across.
    docker_env = None
    if not remote:
        image = cmd.index("broker-box-entry") - 1 if "broker-box-entry" in cmd else len(cmd)
        cmd, secrets = environ.by_name(cmd, image)
        if secrets:
            docker_env = {**os.environ, **secrets}
    workdir = cmd[cmd.index("-w") + 1] if "-w" in cmd else os.getcwd()
    started = time.time()

    # An id this process ALREADY knows goes at once: the hook inside fires only
    # on a bus call, and a relaunched pane needs its answer before that. Both
    # sources are facts — the id handed to the harness, or the one typed.
    watcher.start()
    watcher.announce(pinned or _session_from_argv(provider, argv))

    # Waited for rather than exec'd into, only so the box can add its own line
    # after the harness has printed its resume hint. Everything else about the
    # run is unchanged: stdio is inherited, so the terminal, the mouse and the
    # clipboard behave as if nothing sat in between, and `docker run -it`
    # forwards the signals itself.
    saved = _terminal_state()
    _guard_terminal(saved)
    status = 0
    printed = b""
    try:
        if sys.stdin.isatty() and sys.stdout.isatty():
            # Watched, so the id the harness names on its way out can be read
            # rather than guessed at afterwards.
            status, printed = _through_terminal(cmd, docker_env)
        else:
            status = subprocess.run(cmd, env=docker_env).returncode
    except KeyboardInterrupt:
        # Ctrl-C reaches this process as well as the container. The harness
        # inside still exits properly and its session file is complete, so the
        # rest of this — folding the session back, saying how to return — is
        # exactly as valuable as after an ordinary exit.
        status = 130
    except OSError as exc:
        die("cannot start the '%s' box: %s" % (name, exc))
    finally:
        # Whatever happened in there — a clean exit, a crash, `docker stop` from
        # another window — the pane is usable again from this line on.
        _restore_terminal(saved)
        for shadow in shadows:
            shutil.rmtree(shadow, ignore_errors=True)
        # The pane this box belonged to, and whatever it said about its chat.
        # Left behind, both would name a conversation that has ended.
        watcher.stop()
        # Asked BEFORE the directory is taken away, because a mount that failed
        # names this path and nothing afterwards can say whether it was there.
        # Measured: a start refused with "bind source path does not exist" on
        # the report directory, and the only evidence left by then was that the
        # path was absent — which this line removes either way.
        reported = report.directory(name)
        report_was_there = os.path.isdir(reported)
        report.release(name)
        state.release(name)

    # 125 is the one exit code docker keeps for itself: the CLI could not run the
    # container at all. Nothing ran in there, so there is no session to fold back
    # and nothing to resume — and everything below this line is about a box that
    # held a conversation. Said as a failure instead, which is what it is.
    # Whether docker explained itself or not. This used to ask for silence as
    # well, and docker is never silent about a mount it cannot make: a refused
    # bind printed its own reason, so this line was skipped, and the run went on
    # to offer `--resume` into a box that never came up — the very thing the
    # comment at _daemon_is_up above was written to prevent. Measured on `claude
    # --box m`: the daemon's "bind source path does not exist" and a resume hint
    # under it, in one screen.
    if status == 125:
        _remember(provider, asked, workdir, None, account, status)
        said = "the '%s' box did not start — the reason is above" % name
        if not report_was_there:
            # A mount failure names this path, so say what it held. The box is
            # still wakeable without the directory; it is the only part of a
            # refused mount that this process can speak to.
            said += "\n  its report directory was already gone: %s" % reported
        die(said, status)

    # What the harness itself recorded, where it could not be confused with
    # another window's — better than any guess made from file times.
    # What the harness said, in its own words, beats anything worked out from
    # file times in a directory every window writes into.
    # Only what the harness itself named. There used to be a fallback that
    # worked the id out from file times, and it was worse than nothing: every
    # window on this machine writes its sessions into one directory, so the
    # "newest file" belongs to whoever typed last. Two boxes started together
    # were handed the same id, and it belonged to neither. A printed id has to
    # mean something; when there is none, say so.
    # Two sources, both of them plain fact: what the harness printed about
    # itself, and what was typed to start it. A third was tried — digging the
    # thread id out of the harness's own log — and it came back with the middle
    # of a sentence. Anything that has to be checked for being nonsense before
    # it can be printed is not a source, it is a guess with paperwork.
    # The id the watcher last recorded comes first: after a /clear the pinned id
    # names a chat the person has left, and the way back must name the new one.
    # A GUESS IS OFFERED ONLY WHEN ITS FILE IS THERE. The two sources below read
    # a screen and a command line, and neither one proves that the conversation
    # exists. agy prints `warning: conversation "<id>" not found` as it starts,
    # _session_it_named takes the LAST id in the tail whatever the line around it
    # says, and so the broker read the id out of the very message that said it
    # was absent, wrote it down, and offered it back as the way in. The person
    # pasted it, agy ignored the flag again, and the broker handed over the same
    # id once more. Measured: three runs of `agy --box m` in three minutes,
    # three ids in sessions.log, and no database for any of the three.
    #
    # What the box itself reported, and the id this process chose before the
    # start, are not checked. Those are facts rather than guesses, and a chat
    # that has only just begun has nothing on disk yet.
    session = watcher.sent or pinned
    if session is None:
        for guess in (_session_it_named(printed, getattr(provider, "SESSION_PRINTED", None), provider),
                      _session_from_argv(provider, argv)):
            session = _proved(provider, guess, workdir, env)
            if session:
                break
    _remember(provider, asked, workdir, session, account, status)
    if session is None:
        # The same rule for the store. The ids written there before this check
        # existed name conversations that were never on this machine.
        session = _proved(provider, _session_from_store(provider, name, started), workdir, env)
    # Said whatever happened, including when there is no id to say: a box that
    # goes quiet leaves someone staring at a prompt wondering what became of an
    # hour's conversation. Without an id the line points at the harness's own
    # picker, which is a poorer answer than the id and a far better one than
    # silence. This used to sit behind "if we know the session", so the very
    # case that needed saying out loud was the one that said nothing.
    #
    # Printed BEFORE the session is folded back: folding asks the harness to
    # re-read its own session, and it looks through every session it has to
    # find the one named — thirteen thousand of them here, which is seconds of
    # silence. The line is what the person is waiting for; the bookkeeping can
    # happen behind it.
    #
    # Registered as well as printed: whatever finishes this process — a signal
    # that got through, an error on the way out — the line still goes. It is
    # the only place the id exists once the screen has been restored.
    import atexit

    printed_once = []

    def say(text):
        if text and text not in printed_once:
            printed_once.append(text)
            try:
                # stderr, like every other message to the operator — out.py says
                # why in its first line: stdout belongs to the harness. This one
                # line broke that rule, and it is the line that shows it. The pty
                # loop above writes the harness's bytes straight to fd 1 with
                # os.write, unbuffered, while this wrote through the buffered
                # sys.stdout layer on the SAME descriptor; the two arrived spliced
                # mid-word, the harness's own resume line tangled into ours.
                # fd 1 is flushed first so what the harness said still lands
                # before what we say about it.
                #
                # That was not enough. A harness can leave the cursor PART WAY
                # along a line — codex ends with "To continue this session,
                # run:" and no newline — and our text then lands welded to it.
                # Measured, from the owner's screen:
                #
                #   Resume it in this box with:un:
                #
                # our first line with the tail of codex's "run:" hanging off it.
                # So erase the line the cursor is sitting on before writing.
                # Only on a terminal: these are escape codes, and in a file or a
                # pipe they would be noise in the one record of the session id.
                sys.stdout.flush()
                try:
                    clear = "\r\033[2K" if sys.stderr.isatty() else ""
                except (AttributeError, ValueError):
                    clear = ""
                sys.stderr.write(clear + text)
                sys.stderr.flush()
            except (OSError, ValueError):
                pass

    note = _exit_note(provider, session, workdir, env)
    if note:
        warn("the harness stopped with: %s" % " ".join(note.split()))
    hint = _resume_hint(provider, asked, workdir, env, started, account, session)
    atexit.register(say, hint)
    say(hint)
    if session:
        _sync_back(provider, session, env, name)
    sys.exit(status)
