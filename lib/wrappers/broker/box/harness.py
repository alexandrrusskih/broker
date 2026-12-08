"""The harness's own files and directories, as the box sees them."""

import datetime
import hashlib
import json
import os
import re
import shutil
import stat
import uuid

from .. import config
from ..out import warn
from . import http_mcp
from .paths import _bind, _empty_file, _mount, _paths, expand


def _trust(path, profile):
    """Answer the folder-trust question in the box's own copy of the config.

    A box exists to work in the directories it was given, and the person gave
    them: they are in its entry in boxes.json. Asking inside the box whether to
    trust one of them stops the harness on its first screen, before it reads a
    prompt — and the answer cannot even persist, because the file it would be
    written to is a copy made for this box alone.

    So it is answered here, in that copy, for those paths and nothing else. The
    host's file is not touched, and a directory the box was not given is still
    asked about.

    Only when the box asks for it: "trust": true in its entry. The engine
    carries no setup of its own — what a box does to its harness is written in
    the file the owner edits, and a box that says nothing gets the first screen
    the harness would show anywhere else.
    """
    if not profile.get("trust"):
        return
    targets = [target for _, target in _paths(profile, "rw")]
    if not targets:
        return
    # ...and the directory the box STARTS in, when a granted root contains it.
    #
    # claude keys folder trust on the exact directory, the way codex does, and
    # inherits nothing from a parent. So a box whose rw list is one wide tree
    # had the tree trusted and the directory inside it not, and the question
    # came up on the first screen — where it cannot even be answered usefully,
    # because the file the answer goes to is a copy made for this box alone.
    #
    # Measured on finik, 8 December: rw holds ~/Projects/finik, the box starts
    # in ~/Projects/finik/crew, and two roles in a row stopped on that screen.
    # One of them exited there rather than wait.
    #
    # Only INSIDE a granted root. A cwd the owner never gave this box is still
    # asked about, which is the whole point of the question.
    # Compared as REAL paths on both sides. /var is a link to /private/var on
    # this platform, so a raw string compare says a directory is outside the
    # very tree that holds it, and the containment test silently never fires.
    here = os.path.realpath(os.getcwd())
    roots = [os.path.realpath(target) for target in targets]
    if here not in roots and any(
            here == root or here.startswith(root.rstrip(os.sep) + os.sep)
            for root in roots):
        targets.append(here)
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        projects = data.setdefault("projects", {})
        for target in targets:
            projects.setdefault(target, {})["hasTrustDialogAccepted"] = True
        config.write_json(path, data)
    except (OSError, ValueError, AttributeError) as exc:
        warn("could not pre-answer the trust prompt for this box (%s)" % exc)


def own_home(provider, profile, env, name, mounted):
    """Mount the harness home. Appends to `mounted` what it mounted whole."""
    args = []
    # The harness's own directory: settings, MCP servers, agents, history.
    #
    # Directories are mounted; single FILES are copied in fresh instead. A bind
    # mount of a file pins one inode, and these files are rewritten atomically —
    # written beside, then renamed over. After the first such write the mount
    # points at an inode nothing links to any more, and inside the box the file
    # has simply vanished: claude reported ~/.claude.json missing and started
    # offering to restore it from a backup, while the host's copy was fine.
    http_config = None if profile.get("mcp") is False or provider.NAME == "codex" else http_mcp.stage(provider, env, name, profile)
    http_config_mounted = False
    http_mode = "rw" if provider.NAME == "claude" else "ro"
    settings_mounted = set()
    for entry in getattr(provider, "BOX_HOME", ()):
        host = expand(entry)
        if not os.path.exists(host):
            continue
        if http_config and host == http_config[1]:
            if provider.NAME == "claude":
                _trust(http_config[0], profile)
            args += _bind(http_config[0], host, http_mode)
            http_config_mounted = True
            settings_mounted.add(host)
            continue
        if os.path.isdir(host):
            # A directory named in BOX_SETTINGS travels read-only, same as a
            # file does below. That is for a directory of CODE the host runs
            # too: opencode loads ~/.config/opencode/plugins by convention, so
            # a box able to write there could leave a line for the host's own
            # opencode to run at its next start.
            args += _mount(host, "ro" if entry in getattr(provider, "BOX_SETTINGS", ()) else "rw")
            mounted.append(host)
            continue
        copy = os.path.join(config.CONFIG_DIR, "box", "files", name.replace("/", "_"),
                            os.path.basename(host))
        try:
            os.makedirs(os.path.dirname(copy), mode=0o700, exist_ok=True)
            shutil.copy2(host, copy)
        except OSError as exc:
            warn("could not stage %s for the box (%s) — it will be missing inside" % (host, exc))
            continue
        if provider.NAME == "claude" and os.path.basename(host) == ".claude.json":
            _trust(copy, profile)
        mode = "ro" if entry in getattr(provider, "BOX_SETTINGS", ()) else "rw"
        args += _bind(copy, host, mode)
        settings_mounted.add(host)
    # ...minus its credentials file. The token comes from the broker below.
    blank = None
    for entry in getattr(provider, "BOX_SECRETS", ()):
        host = expand(entry)
        if any(host.startswith(m + os.sep) for m in mounted):
            blank = blank or _empty_file()
            args += _bind(blank, host, "ro")
    args += _account_credentials(provider, env, name, mounted)
    return (args, http_config, http_config_mounted, http_mode, settings_mounted)


def _expiry(path):
    """When the token in this auth file runs out, as the instant it names.

    Parsed, not compared as text. Two writers fill this field in two shapes:
    a refresh out here writes the local offset ("…+01:00") and the harness
    inside a box writes UTC ("…Z"). Read as strings they compare by digit, so
    18:31Z — an hour in the future — sorted BELOW 18:45+01:00, which is the
    same minute as 17:45Z. The comparison decided which credential survived,
    and on this machine it decided it backwards.

    Anything unreadable is None, which prefers nothing.
    """
    try:
        with open(path) as handle:
            loaded = json.load(handle)
    except (OSError, ValueError):
        return None
    token = loaded.get("token") if isinstance(loaded, dict) else None
    when = token.get("expiry") if isinstance(token, dict) else None
    if not isinstance(when, str):
        return None
    text = when.strip()
    if text[-1:] in ("Z", "z"):
        text = text[:-1] + "+00:00"
    # Go writes nanoseconds; fromisoformat takes microseconds.
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    try:
        parsed = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    # A bare instant is UTC here: both writers state a zone, and treating one
    # that does not as local time would move it by the machine's offset.
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


def _merged_credentials(copy, source):
    """The box's refreshed token inside the profile's own record.

    Not a file swap. The two harnesses do not write the same record: the agy
    in an image built last week writes auth_method, id_token_email and token,
    and the newer one on this machine writes auth_method, id_token and token.
    Copying the file whole therefore DELETED id_token from the profile — one
    box run left the host account a field short, and nothing said so.

    So keep every field the profile has, and let the box's own fields win on
    top of them. Returns None when either side is not a record to merge, and
    the caller then copies the file as it stands.
    """
    try:
        with open(copy) as handle:
            fresh = json.load(handle)
        with open(source) as handle:
            held = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(fresh, dict) or not isinstance(held, dict):
        return None
    merged = dict(held)
    merged.update(fresh)
    return merged


def _carry_credentials_back(copy, source):
    """Fold a token the box refreshed back into the account's profile.

    The box gets a COPY, because the file is rewritten atomically and a bind
    mount holds the inode it was given. The cost was the other direction: a
    harness inside refreshes its own token, writes it to its copy, and that
    copy is replaced at the box's next start — so the work was lost and the
    profile went on handing out the older one. It is the same shape as the MCP
    token store, and the same answer: carry it home before replacing it.

    Only when the box's copy expires LATER. A copy that was never written is
    byte for byte the profile's own, and one the broker has since refreshed
    must not be pushed backwards by a box holding yesterday's.
    """
    if not os.path.exists(copy):
        return
    fresh = _expiry(copy)
    if fresh is None:
        return
    held = _expiry(source)
    if held is not None and fresh <= held:
        return
    merged = _merged_credentials(copy, source)
    try:
        if merged is None:
            shutil.copy2(copy, source)
        else:
            # Beside and renamed over, like every other writer of this file:
            # a reader that opens it mid-write must not see half a record.
            temp = source + ".box-carry"
            with open(temp, "w") as handle:
                os.chmod(temp, 0o600)  # it is a credential
                json.dump(merged, handle)
            os.replace(temp, source)
        os.chmod(source, 0o600)  # it is a credential
    except OSError as exc:
        warn("could not carry the box's %s token back (%s)"
             % (os.path.basename(source), exc))
        return
    warn("carried a newer %s token back from the box" % os.path.basename(source))


def _account_credentials(provider, env, name, mounted):
    """The token the broker wrote, where a harness whose profile IS a home looks.

    Every account gets its own profile, and for a provider with a config-dir
    variable the box is handed that profile directly — codex gets its
    CODEX_HOME mounted, so the token the wrapper wrote is the token it reads.
    agy has no such variable: its profile is a whole HOME, and a box cannot be
    given a different one, so the box mounts the CANONICAL ~/.gemini instead.
    The wrapper writes the token into ~/.agy-<account>, nothing put it on the
    canonical path, and inside the box agy found no credentials at all and
    offered to sign in — on a machine whose account the broker was serving
    perfectly. Measured on a second machine, where the canonical file does not
    exist because nobody ever logged in there by hand.

    Copied in, not bound: the wrapper rewrites that file atomically, beside
    and then renamed over, and a bind mount holds the inode it was given. The
    box would be left pointing at an inode nothing links to any more — the
    reason the single-file branch above copies too. So the box gets the token
    as it stood when it started, which is the same freshness every other
    private copy has.
    """
    args = []
    if getattr(provider, "CREDENTIALS", "file") == "env":
        return args
    # Only when nothing else will mount the profile: a provider with its own
    # config-dir variable is already handled, by chosen_home.
    if getattr(provider, "HOME_ENV", None) != "HOME":
        return args
    # Not every harness keeps its credentials in a file of its own — opencode
    # has no AUTH_NAME at all, and a box may carry it as a companion.
    if not getattr(provider, "AUTH_NAME", None):
        return args
    from ..profile import profile_dir

    active = (env or {}).get("BROKER_ACTIVE") or ""
    account = active.split(":", 1)[1] if ":" in active else ""
    if not account:
        return args
    source = os.path.join(profile_dir(provider, account), provider.AUTH_NAME)
    host = os.path.join(expand("~"), provider.AUTH_NAME)
    if not os.path.exists(source) or os.path.realpath(source) == os.path.realpath(host):
        return args
    if not any(host.startswith(m + os.sep) for m in mounted):
        return args  # the home it lives in did not come into this box
    # One copy per box AND account. With one per box, a box that last ran on
    # main and next on second folded main's refreshed token into second's
    # profile, since it was the newer one, and agy in the box signed in as main
    # on main's spent quota. Measured on mini-1 on 3 December.
    copy = os.path.join(config.CONFIG_DIR, "box", "files", name.replace("/", "_"),
                        "auth-" + account + "-" + os.path.basename(source))
    try:
        os.makedirs(os.path.dirname(copy), mode=0o700, exist_ok=True)
        _carry_credentials_back(copy, source)
        shutil.copy2(source, copy)
        os.chmod(copy, 0o600)  # it is a credential
    except OSError as exc:
        warn("could not give the box its %s credentials (%s)" % (provider.NAME, exc))
        return args
    return _bind(copy, host)


def siblings(provider, canonical):
    """Every profile of this harness, not only the one this run uses."""
    args = []
    # Directories that every profile of this harness should reach, not only the
    # one this run uses: a harness can record a path through a profile it is no
    # longer using, and the file it names is shared anyway.
    shared = getattr(provider, "BOX_SHARED", ())
    if shared:
        import glob as globmodule

        for sibling in sorted(globmodule.glob(canonical + "-*")):
            for entry in shared:
                host = os.path.join(sibling, entry)
                if os.path.exists(host):
                    args += _bind(os.path.realpath(host), host)
    return args


def _uncopyable(directory, names):
    """What a profile copy must skip: sockets and FIFOs are live runtime
    plumbing, not files. Copying a socket fails outright (Errno 102) and
    copying a FIFO blocks on open — and a box has no use for the host
    daemon's socket anyway.
    """
    skip = []
    for entry in names:
        try:
            mode = os.lstat(os.path.join(directory, entry)).st_mode
        except OSError:
            skip.append(entry)
            continue
        if stat.S_ISSOCK(mode) or stat.S_ISFIFO(mode):
            skip.append(entry)
    return skip


def _profile_ignore(root, shared):
    """_uncopyable, plus the directories a bind mount covers anyway.

    siblings() binds every BOX_SHARED directory over this copy at its own path,
    and the bind's target is deeper, so whatever is copied here is shadowed the
    moment the container starts and the box never reads it. codex keeps its
    sessions in one pile per config directory: 24 GB on one of these machines, copied
    once per box and charged to the disk until that box exited. Five boxes took
    120 GB and the free space fell 143 GB in fifteen minutes, which is how that
    disk filled and took docker down with it.

    Only the top level, and only when the bind is really coming: `shared` is
    empty for a home that is not a sibling of the canonical one, because then
    siblings() never looks at it and the copy is all the box has.
    """
    def ignore(directory, names):
        skip = list(_uncopyable(directory, names))
        if shared and os.path.realpath(directory) == os.path.realpath(root):
            skip += [entry for entry in names if entry in shared]
        return skip

    return ignore


def chosen_home(provider, env, name, remote, mounted, canonical):
    """The config directory this run was pointed at, and the name for it."""
    args = []
    # The harness's config directory, wherever this run was pointed at: a
    # per-account profile for a file-credentials provider, and for claude
    # whatever CLAUDE_CONFIG_DIR says — a terminal manager gives each agent its
    # own, with the hooks it reports its state through. Not mounting it left the
    # harness running fine and the manager blind to it.
    home_env = getattr(provider, "HOME_ENV", None)
    if home_env and home_env != "HOME" and env.get(home_env):
        host = os.path.abspath(os.path.expanduser(env[home_env]))
        if os.path.isdir(host) and host not in mounted:
            source = host
            if provider.NAME == "codex" and host != canonical and not remote:
                root = os.path.join(config.CONFIG_DIR, "box", "profiles",
                                    name.replace("/", "_"))
                os.makedirs(root, mode=0o700, exist_ok=True)
                source = os.path.join(root, uuid.uuid4().hex)
                # What siblings() binds at its own path is left out of the copy:
                # the bind shadows it anyway. See _profile_ignore.
                shared = frozenset(getattr(provider, "BOX_SHARED", ())) \
                    if host.startswith(canonical + "-") else frozenset()
                shutil.copytree(host, source, symlinks=True,
                                ignore=_profile_ignore(host, shared))
                for entry in shared:
                    # The mount point, so the bind lands where the harness
                    # expects it even when docker is asked for it first.
                    os.makedirs(os.path.join(source, entry), mode=0o700,
                                exist_ok=True)
            args += _mount(source, target=host)
            args += ["-e", "%s=%s" % (home_env, host)]
    return args


# An absolute path named inside a settings file: quoted — so it may hold spaces
# — or bare. Every candidate is checked against the filesystem below, so being
# generous here costs nothing and missing a form costs the protection.
SCRIPTS = (re.compile(r"'(/[^']+)'"),
           re.compile(r'"(/[^"]+)"'),
           re.compile(r"(/[\w./+-]+)"))


def _named_scripts(sources, protected):
    """Every script the read-only settings tell the harness to run, read-only too.

    The settings files are read-only above, and that is not enough: a command
    inside one NAMES a script, and those sit in the harness's own directory —
    which a box gets writable, because that is where the harness keeps its
    state. So a box could rewrite one and the HOST harness would run it at its
    next session event, outside any container. Confirmed on this machine for
    ~/.claude/hooks/herdr-agent-state.sh and ~/.codex/herdr-agent-state.sh.

    `sources` is every settings file mounted read-only just above, including the
    per-account profile copies — not the provider's declared list, which leaves
    those out.

    The boundary is the directory each settings file lives in, and not the
    harness home: agy's home IS your home, so "under the home" would have meant
    every tool you own — including the MCP servers mounted by name further down,
    which docker then refuses as a duplicate mount point. A settings file that
    sits directly in the home is skipped for the same reason.
    """
    args = []
    seen = set(protected)
    # Compared as written, not resolved: a settings file names a path the way
    # the person typed it, and resolving one side only never matches.
    home = expand("~") + os.sep
    for host in sources:
        inside = os.path.dirname(host) + os.sep
        if inside == home or home.startswith(inside):
            continue
        try:
            with open(host, encoding="utf-8", errors="replace") as handle:
                # JSON holds a quoted path as \", and the quote is what delimits
                # a name with a space in it.
                text = handle.read().replace('\\"', '"')
        except OSError:
            continue
        for pattern in SCRIPTS:
            for found in pattern.findall(text):
                if found in seen or not found.startswith(inside):
                    continue
                if not os.path.isfile(found):
                    continue
                seen.add(found)
                args += _mount(os.path.realpath(found), "ro", found)
    return args


def _trust_toml(path, targets):
    """codex's trust entries, appended for paths not yet trusted.

    TOML cannot be rewritten the way claude's JSON is without a writer the
    engine does not carry — but it needs none: `[projects."path"]` is a table,
    and appending a table that does not exist yet is valid TOML however the
    file is laid out. What exists already is found by scanning for the table
    header rather than by parsing: the engine must load on a python without
    tomllib (see test/installer.test.js), and a table that exists must never
    be appended twice — a duplicate table definition makes the whole file
    unparseable and takes codex down with it. A path the host has already
    decided on, either way, keeps its decision. Returns True when anything
    was added.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        missing = [t for t in targets
                   if not re.search(r'^\[projects\."%s"\]' % re.escape(t), text, re.M)]
        if not missing:
            return False
        with open(path, "a", encoding="utf-8") as handle:
            for target in missing:
                handle.write('\n[projects."%s"]\ntrust_level = "trusted"\n' % target)
    except OSError as exc:
        warn("could not pre-answer codex folder trust for this box (%s)" % exc)
        return False
    return True


def _trusted_config(provider, profile, name, workdir=None):
    """A staged copy of codex's config.toml with the box's folders trusted.

    codex asks folder trust on its first screen, and inside a box the answer
    cannot be saved: config.toml travels read-only (BOX_SETTINGS), the write
    dies with -32603, and the session never starts. The folders are the box's
    own rw list, given by the same person the question is meant for — so the
    answer is written into the copy the box is mounted, and the host's file
    is not touched. None when there is nothing to add: the real file will do.

    The directory the box STARTS in is trusted as well, and it is the one that
    matters: codex keys trust on that exact path and inherits nothing from a
    parent, so a box whose rw list is one wide tree — `/Volumes/hdd/Projects`
    for this machine's `m` — pre-answered a question codex never asks and left
    the real one, `…/Projects/kopanev-me`, to die on the read-only mount.
    """
    if provider.NAME != "codex":
        return None
    # Same as _trust above: the box asks for this with "trust": true, or it
    # answers codex's first screen itself.
    if not profile.get("trust"):
        return None
    targets = [target for _, target in _paths(profile, "rw")]
    if workdir and workdir not in targets:
        targets.append(workdir)
    if not targets:
        return None
    host = None
    for entry in getattr(provider, "BOX_SETTINGS", ()):
        candidate = expand(entry)
        if os.path.basename(candidate) == "config.toml" and os.path.isfile(candidate):
            host = candidate
            break
    if not host:
        return None
    # One file per box AND per set of trusted folders. The content now depends
    # on where the run started, and copy2 truncates the file it writes — the
    # same inode a container already running this box has bind-mounted. Two
    # boxes of one name in two directories would rewrite each other's config
    # under them; keyed this way, each gets its own.
    tag = hashlib.sha256("\n".join(sorted(targets)).encode("utf-8")).hexdigest()[:12]
    copy = os.path.join(config.CONFIG_DIR, "box", "files", name.replace("/", "_"),
                        tag, "config.toml")
    try:
        os.makedirs(os.path.dirname(copy), mode=0o700, exist_ok=True)
        shutil.copy2(host, copy)
    except OSError as exc:
        warn("could not stage config.toml to trust the box's folders (%s)" % exc)
        return None
    if not _trust_toml(copy, targets):
        return None
    return copy


def settings(provider, profile, env, name, canonical, http_config, settings_mounted,
             workdir=None):
    """What the host decided and the box may read but not rewrite."""
    args = []
    # Host settings stay read-only. Runtime state in the same home stays writable.
    config_target = http_config[1] if http_config else None
    # Where the staged MCP copy will be mounted, compared by what it RESOLVES to.
    # The staged copy goes to the real path of the config this run was pointed
    # at; for a harness whose per-account profile is a mirror, that profile's
    # file is a symlink to the canonical one, so the two names differ while the
    # target is the same file. Comparing the names only, this mounted the
    # canonical config twice, and docker refused the container outright:
    # "Duplicate mount point: ~/.gemini/config/mcp_config.json". agy could not
    # start in a box at all on a real run — only on a passthrough like
    # --version, which picks no account and so has no profile.
    staged = set()
    if http_config:
        staged = {os.path.realpath(http_config[1]), os.path.realpath(http_config[2])}
    protected = set(settings_mounted)
    sources = []
    # codex's folder-trust answer rides in a staged copy of config.toml, and
    # every config.toml mount below serves that copy instead of the host's
    # file — read-only either way, so the box still cannot rewrite what the
    # host decided. See _trusted_config above.
    trusted = _trusted_config(provider, profile, name, workdir)
    for entry in getattr(provider, "BOX_SETTINGS", ()):
        host = expand(entry)
        if os.path.isfile(host):
            sources.append(host)
        if (os.path.isfile(host) and os.path.realpath(host) not in staged
                and host not in settings_mounted):
            source = trusted if trusted and os.path.basename(host) == "config.toml" \
                else os.path.realpath(host)
            args += _mount(source, "ro", host)
            protected.add(host)
    if provider.NAME == "codex" and env.get("CODEX_HOME"):
        profile_home = os.path.abspath(expand(env["CODEX_HOME"]))
        if profile_home != canonical:
            for filename in ("config.toml", "hooks.json"):
                host = os.path.join(profile_home, filename)
                if os.path.isfile(host):
                    source = trusted if trusted and filename == "config.toml" \
                        else os.path.realpath(host)
                    args += _mount(source, "ro", host)
                    protected.add(host)
                    sources.append(host)
    if config_target:
        protected.add(config_target)
    args += _named_scripts(sources, protected)
    return args
