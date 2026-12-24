"""Deleting an account: in the broker, and on this machine."""

import os
import re
import sys

from . import api, credentials, profile
from .out import die, warn

UNTOUCHED = "not touched: %s - if it holds this account's login, clean it by hand"


def cmd_delete_auth(cfg, provider, args):
    """Forget an account in the broker.

    The refresh token goes with it, so this is irreversible: getting the account
    back means a fresh login plus a new seed. The local profile is left alone —
    it holds that account's history.
    """
    names = [a for a in args if not a.startswith("-")]
    if not names:
        die("usage: %s delete-auth <name> [--yes]" % provider.CMD)
    account = names[0]

    known = api.list_accounts(cfg, provider.NAME, die)
    if account not in known:
        die("no such account: %s (have: %s)" % (account, ", ".join(known) or "none"))

    if "--yes" not in args and "-y" not in args:
        if not sys.stdin.isatty():
            die("refusing to delete without a terminal — pass --yes to mean it")
        try:
            answer = input(
                "delete '%s' from the broker? its refresh token is gone for good. "
                "type the name to confirm: " % account
            ).strip()
        except EOFError:
            answer = ""
        if answer != account:
            die("not confirmed — nothing deleted")

    if not api.delete_account(cfg, provider.NAME, account, die):
        warn("%s was not in the broker" % account)
    warn("%s deleted from the broker" % account)

    removed, failed = drop_credentials(provider, account)
    for path in removed:
        warn("removed its credentials: %s" % path)
    for why in failed:
        warn("its credentials may still be here: %s" % why)

    if not _one_name(account):
        return 1  # its profile path would name somebody else's directory
    home = profile.own_dir(provider, account)
    if getattr(provider, "CREDENTIALS", "file") != "env" and os.path.isdir(home):
        warn("its profile is kept: %s   (it holds this account's history)" % home)
    return 1 if failed else 0


def _one_name(account):
    return not re.search(r"[/\0]", account)


def _absent(path):
    """Known to be missing. A read-only mount answers EROFS to a removal even
    where there is nothing to remove, so that error alone does not say."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        pass
    return False


def drop_credentials(provider, account):
    """Delete this account's credentials from the machine, keeping its history.

    Revoking an account in the broker used to leave its token sitting in the
    profile — and for agy that is the REAL refresh token, so "deleted" meant
    deleted in one place only. History stays: it is the reason the profile
    survives at all.

    Returns what was removed, and what may still be here and why.

    An explicit home from the environment is one directory for every account.
    Inside a running session it is the profile of THAT session's account, so it
    is named and never cleaned.
    """
    removed = []
    failed = []
    # The broker stores any name, and here it becomes part of a path: one with a
    # separator in it would reach files of somebody else. Anything else is
    # allowed, because `broker seed` takes names like alice@example.com.
    if not _one_name(account):
        explicit = os.environ.get(getattr(provider, "PROFILE_ENV", provider.HOME_ENV) or "")
        if explicit and getattr(provider, "CREDENTIALS", "file") != "env":
            warn(UNTOUCHED % explicit)
        return removed, ["'%s' has a path separator in it, so no local file was looked for" % account]
    candidates = credentials.cache_paths(provider, account)
    if getattr(provider, "CREDENTIALS", "file") != "env":
        own = profile.own_dir(provider, account)
        candidates.append(os.path.join(own, provider.AUTH_NAME))
        explicit = profile.profile_dir(provider, account)
        if os.path.realpath(explicit) != os.path.realpath(own):
            warn(UNTOUCHED % explicit)
    for path in candidates:
        # No look first: isfile() says "no" for a file it may not see as well.
        try:
            os.remove(path)
            removed.append(path)
        except OSError as exc:
            if not _absent(path):
                failed.append("%s: %s" % (path, exc))
    return removed, failed
