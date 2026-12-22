"""Handing control to the real harness binary."""

import os
import subprocess
import sys

from . import credentials, profile
from .out import die, warn

# Mistaking a shim for the real binary is how a wrapper ends up calling itself —
# a loop no in-process guard survives, because every turn of it is a fresh
# process doing something legitimate. Shims written before the September 2026
# rename say "hltm-broker shim", which CONTAINS this string, so they are still
# recognised with no second marker to carry. Never shorten this to "broker"
# alone: it would then match any file that merely mentions the word.
SHIM_MARK = "broker shim"

# Set once the credentials for this run are in place. The harness spawns itself
# for sandboxed commands and helper processes, and under a shim every one of
# those re-entered the wrapper: a fresh broker call and usage probe per
# subprocess (280 of them in one observed panel run). Nested calls skip straight
# to the binary — the profile and the environment they inherit are already set.
ACTIVE_ENV = "BROKER_ACTIVE"


def real_bin(provider):
    """The actual binary, never a shim.

    Once the native command is shimmed, resolving by name would loop back into
    us. Prefer the install's own path, and if that is missing, walk PATH skipping
    anything carrying our mark.
    """
    # A vendored platform binary beats a launcher script: launchers tend to
    # re-invoke the command by name, which under a shim never terminates.
    vendored = getattr(provider, "vendored_bins", lambda: [])()
    for candidate in list(vendored) + list(getattr(provider, "REAL_BINS", (provider.REAL_BIN,))):
        # isfile as well as X_OK: on a DIRECTORY the execute bit only means the
        # directory may be traversed, so os.access alone sends a directory to
        # execv, which raises PermissionError. The PATH loop below has always
        # checked this; the vendored list had not.
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK) and not _is_shim(candidate):
            return candidate
    for directory in (os.environ.get("PATH") or "").split(os.pathsep):
        candidate = os.path.join(directory, provider.BIN)
        if not os.access(candidate, os.X_OK) or os.path.isdir(candidate):
            continue
        try:
            with open(candidate, "rb") as fh:
                head = fh.read(512)
                if SHIM_MARK.encode() in head:
                    continue
        except OSError:
            continue
        # The install's own path was missing (a half-finished update, usually),
        # so this is a guess: it is merely the first thing named right. Say so —
        # running some unrelated program with the account's credentials in the
        # environment should never look like normal operation.
        warn(
            "%s is not where it should be (%s) — falling back to %s"
            % (provider.BIN, provider.REAL_BINS[0], candidate)
        )
        return candidate
    return None


def _is_shim(path):
    """Our own shim, wherever it turns up.

    The PATH walk always checked this; the provider's own list did not — and for
    claude the installed binary and the shim share one path, so the wrapper found
    the shim, ran it, and the shim called the wrapper again. A loop with no exit.
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(512)
            return SHIM_MARK.encode() in head
    except OSError:
        return False


def _path_without_shim(provider, target):
    """A PATH where the harness's own name resolves to the real binary.

    The harness re-invokes itself by name for helper processes. Under a shim
    that lands back in this wrapper, which starts the harness, which re-invokes
    itself… — a loop that survives any in-process guard, because each turn is a
    fresh process doing something legitimate. So before handing over, put a
    directory first on PATH where `codex` IS the real binary.
    """
    shim_free = os.path.join(
        os.environ.get("TMPDIR", "/tmp"), "broker-real-%s-%d" % (provider.NAME, os.getuid())
    )
    try:
        os.makedirs(shim_free, mode=0o700, exist_ok=True)
        link = os.path.join(shim_free, provider.BIN)
        if os.path.realpath(link) != os.path.realpath(target):
            tmp = link + ".new"
            if os.path.lexists(tmp):
                os.unlink(tmp)
            os.symlink(target, tmp)
            os.replace(tmp, link)
    except OSError as exc:
        warn("could not shield the child PATH (%s) — nested calls may loop" % exc)
        return os.environ.get("PATH", "")
    return shim_free + os.pathsep + (os.environ.get("PATH") or "")


def box_home_env():
    from .box import REAL_HOME_ENV

    return REAL_HOME_ENV


def install_credentials(cfg, provider, account, auth, env):
    """Put this account's credentials where the harness will read them.

    `env` is the environment the harness will get: this process's own for the
    harness about to run, or a copy for one a box carries along beside it.
    """
    # Two ways a harness takes credentials. codex and agy read a file, so the
    # account gets a profile directory. claude reads an environment variable, so
    # there is nothing on disk to isolate — and therefore no profile at all, and
    # nothing of ~/.claude (MCP servers, history, projects) splits per account.
    if getattr(provider, "CREDENTIALS", "file") == "env":
        token = provider.env_token(auth)
        if not token:
            die("the broker returned no usable token for %s" % account)
        env[provider.ENV_NAME] = token
        for name in getattr(provider, "CLEAR_ENV", ()):
            env.pop(name, None)
        try:
            credentials.write_cache(provider, account, auth)
        except OSError as exc:
            warn("could not cache the token (%s) — offline runs will not work" % exc)
    else:
        home = profile.profile_dir(provider, account)
        try:
            credentials.write_auth(provider, home, auth)
        except OSError as exc:
            die("cannot write %s in %s: %s" % (provider.AUTH_NAME, home, exc))
        if provider.HOME_ENV:
            # Remember the home being replaced: a box resolves its own paths
            # against it, and "~" would otherwise mean the profile.
            if provider.HOME_ENV == "HOME" and env.get("HOME"):
                env.setdefault(box_home_env(), env["HOME"])
                # The token store stays behind with the person, not with the
                # account's profile. mcp-remote keeps every remote MCP server's
                # OAuth tokens in $HOME/.mcp-auth, so moving HOME moves the
                # store — and an account that has never logged in there finds
                # none. Measured on this machine: the agy account's own home
                # held 842 files of abandoned attempts and not one tokens.json,
                # so joppa and ntk sat in "initializing" forever, waiting on a
                # browser callback nobody was going to answer. Both worked for
                # claude and codex, whose HOME is not replaced — which is
                # exactly the tell.
                #
                # setdefault, because a person who names this themselves means
                # it. Only this branch: a provider with a home variable of its
                # own (CODEX_HOME) leaves HOME alone and was never affected.
                env.setdefault("MCP_REMOTE_CONFIG_DIR",
                               os.path.join(env["HOME"], ".mcp-auth"))
            env[provider.HOME_ENV] = home
    provider.route_refresh(env, cfg, account, auth)
    harness_env = getattr(provider, "harness_env", None)
    if harness_env:
        harness_env(env)


def exec_harness(cfg, provider, account, auth, argv, extra_env=None, in_box=None):
    """Install the credentials for this account and become the harness."""
    install_credentials(cfg, provider, account, auth, os.environ)
    for key, value in (extra_env or {}).items():
        os.environ[key] = value
    os.environ[ACTIVE_ENV] = "%s:%s" % (provider.NAME, account)

    # In a box the harness is the one inside the image, not the one on this
    # machine — a macOS binary would not run there anyway. Everything above
    # still had to happen: the account is picked and its credentials resolved
    # here, on the host, and handed in.
    if in_box:
        from . import box
        box.exec_box(provider, in_box, argv, os.environ, account)

    target = real_bin(provider)
    if not target:
        die("cannot find the real %s — is it installed?" % provider.BIN)
    # Only for a harness that re-invokes itself BY NAME. codex's npm launcher does
    # exactly that, and under a shim it never terminates — hence the shield. claude
    # does not, and shielding it did active harm: inside a brokered session the
    # bare name then resolved straight to the binary, bypassing the broker, and
    # the harness does not pass its token to child processes — so a plain `claude`
    # in an agent's own terminal answered "Not logged in".
    if getattr(provider, "PATH_SHIELD", True):
        os.environ["PATH"] = _path_without_shim(provider, target)
    try:
        os.execv(target, [provider.BIN] + argv)
    except OSError as exc:
        die("cannot run %s: %s" % (target, exc))


def exec_passthrough(provider, argv):
    """Run a subcommand that must not touch account selection at all.

    `login`, `logout` and `update` are about the installation, not about running
    work: picking an account for them would write someone else's credentials into
    the profile, and a logout would then revoke the wrong account.
    """
    target = real_bin(provider)
    if not target:
        die("cannot find the real %s — is it installed?" % provider.BIN)
    if getattr(provider, "PATH_SHIELD", True):
        os.environ["PATH"] = _path_without_shim(provider, target)
    os.execv(target, [provider.BIN] + argv)
    sys.exit(0)


def _version(target):
    try:
        out = subprocess.run([target, "--version"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return out.strip().splitlines()[0] if out.strip() else None


def update_harness(provider):
    """Update the real harness: walk the provider's ways of doing it until one works.

    A provider that knows its installs (`update_methods`) is updated with the tool
    that put it there; one that does not gets its own `update`, as before. The
    harness's own updater is the last resort rather than the only try, because it
    guesses the install from where the binary sits, and a wrapper that starts the
    binary directly gives it nothing else to go on.

    Returns an exit code; the caller decides what a failure costs.
    """
    target = real_bin(provider)
    if not target:
        warn("cannot find the real %s — is it installed?" % provider.BIN)
        return 1
    methods = getattr(provider, "update_methods", lambda t: [("update", [t, "update"])])(target)
    env = dict(os.environ)
    # Shield only where the ways are ours to choose: a provider without
    # update_methods is updated exactly as it was before this walk existed.
    if hasattr(provider, "update_methods") and getattr(provider, "PATH_SHIELD", True):
        env["PATH"] = _path_without_shim(provider, target)
    before = _version(target)
    failed = []
    for name, argv in methods:
        warn("updating via %s: %s" % (name, " ".join(argv)))
        try:
            code = subprocess.call(argv, env=env)
        except OSError as exc:
            warn("%s could not start: %s" % (name, exc))
            code = 127
        if code == 0:
            after = _version(real_bin(provider) or target)
            warn("%s: %s → %s" % (provider.BIN, before or "?", after or "?") if before != after
                 else "%s: already current (%s)" % (provider.BIN, after or "?"))
            return 0
        failed.append(name)
        warn("%s failed (exit %d)%s" % (name, code, " — trying the next way" if name != methods[-1][0] else ""))
    warn("no way to update %s worked: %s" % (provider.BIN, ", ".join(failed)))
    return 1
