"""Probing accounts and ranking them. Provider-agnostic: the provider module
turns its own API answer into the shape used here."""

import json
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import api, config

TIMEOUT = 15


def stub(account):
    return {
        "account": account,
        "auth": None,
        "email": "?",
        "plan": "?",
        "used": None,
        "window": None,
        "resets_in": None,
        "blocked": False,
        "error": None,
        # None, not 0: a provider that reports neither must not be shown as an
        # account with nothing left. The table leaves both columns out entirely
        # when no row carries them.
        "credits_balance": None,
        "credits_spendable": None,
        "credits_resets_in": None,
        "resets_held": None,
        "resets_applicable": None,
    }


def probe(cfg, provider, account, cheap_only=False, fresh=False):
    """What the pick needs to judge one account. Never raises.

    `cheap_only` refuses to pay for the answer: claude has no usage endpoint its
    token may read, so measuring it means RUNNING the harness. That is fine on
    the auto-pick path, where the result is cached and reused; it is not fine
    when the caller already named the account and is waiting to start.
    """
    row = stub(account)
    try:
        row["auth"] = api.fetch_auth(cfg, provider, account)
    except api.Unreachable:
        raise  # not this account's fault — the caller decides whether to fall back
    except RuntimeError as exc:
        row["error"] = str(exc)
        return row

    # A provider whose numbers do not come from an HTTP endpoint answers for
    # itself. claude is one: its limits are only visible in the event stream of
    # the harness, since the token it runs on cannot read the usage API.
    own = getattr(provider, "probe_row", None)
    if own:
        measured = own(account, row["auth"], cheap_only=cheap_only, fresh=fresh)
        if measured is not None:
            row.update(measured)
        return row

    try:
        with urllib.request.urlopen(provider.usage_request(row["auth"]), timeout=TIMEOUT) as resp:
            usage = json.load(resp)
    except urllib.error.HTTPError as exc:
        # The broker still hands out this token happily — only the provider knows
        # it was revoked (a logout elsewhere, or a refresh that raced the broker
        # and tripped reuse detection).
        # 401 means the provider itself rejected the token the broker holds: it
        # was revoked elsewhere, or it simply reached the end of its life (a
        # claude setup-token lasts a year). Either way the account cannot be
        # used until someone acts, so say which two actions exist.
        row["error"] = (
            "token rejected — run '%s auth %s' to mint a new one, or "
            "'broker forget %s --account %s --yes' to drop it"
            % (provider.CMD, account, provider.NAME, account)
            if exc.code == 401
            else "usage unavailable: HTTP %s" % exc.code
        )
        return row
    except (urllib.error.URLError, OSError, ValueError) as exc:
        row["error"] = "usage unavailable: %s" % exc
        return row

    row.update(provider.read_usage(usage))

    # A usage answer with no email leaves "?". A provider whose token names the
    # account fills it in from there, which costs no round-trip.
    email_of = getattr(provider, "email_of", None)
    if email_of and row.get("email") in (None, "?"):
        row["email"] = email_of(row["auth"]) or row["email"]

    # Quota is not the only way an account can be unusable: agy answers the quota
    # endpoint for accounts its product will refuse outright. A provider that can
    # tell says so here, so the picker never hands work to one of them.
    gate = getattr(provider, "check_eligibility", None)
    if gate:
        problem = gate(row["auth"])
        if problem:
            row["error"] = problem
    return row


def probe_all(cfg, provider, names, fresh=False):
    """Probe every account, every time — limits are only worth acting on while
    they are current, and a stale pick sends work to an exhausted account."""
    # A provider whose probe runs the harness cannot take eight at once: they
    # contend over one state directory and some come back empty.
    limit = getattr(provider, "PROBE_CONCURRENCY", 8)
    with ThreadPoolExecutor(max_workers=min(limit, max(1, len(names)))) as pool:
        rows = list(pool.map(lambda n: probe(cfg, provider, n, fresh=fresh), names))
    rows.sort(key=rank)
    return rows


def measured(row):
    """Whether this row says anything about the account's room.

    There are three states, not two: a number, "the harness answered and named
    no limit" (below_threshold), and nothing at all. The third one used to read
    as 100% free, because headroom() and rank() both spelled it `used or 0` — so
    an account whose probe came back blank outranked every account that HAD been
    measured. A probe comes back blank when the machine is busy, which is
    exactly when a wrong pick costs the most.

    Measured on finik on 28 November: the fallback picked `ar` with "? used"
    while that account sat at 100%, and the planner lost 83 attempts to a
    seven-day limit that `otion`, measured at 75%, did not have.
    """
    return row["used"] is not None or bool(row.get("below_threshold"))


def headroom(row):
    """Percent of the window still free. Ask it only of a measured row.

    An unmeasured row answers 100, which is the arithmetic of `used or 0` and
    not a claim about the account. has_room() and rank() consult measured()
    first, and so must anything that prints this number.
    """
    return 100 - (row["used"] or 0)


def has_room(cfg, row):
    """Whether work may go to this account.

    Unknown is not room. A provider that stays quiet while an account is healthy
    says so with below_threshold, which measured() accepts — so the sticky
    default still holds on every run whose probe worked.

    Credits are deliberately NOT room. If they were, the sticky default would
    hold on an account that spends money while another account's plan room sat
    unused. A spent account therefore always sends the pick looking elsewhere,
    and comes back only through rank(), as the last usable choice.
    """
    if row["error"] or row["blocked"]:
        return False
    if not measured(row):
        return False
    return headroom(row) >= config.min_headroom(cfg)


def rank(row):
    """Usable first, measured before unmeasured, then the most headroom, then
    the soonest reset.

    Measured beats unmeasured whatever the numbers say: an account with a real
    75% is a safer place to send work than one that did not answer at all.

    Credits rank AFTER the plan, never instead of it. An account serving on
    credits reports 100% used, so every account with plan room already sorts in
    front of it; the credits key only separates two accounts that are both spent,
    one of which can still work. Plan room is free and credits are money.
    """
    return (
        1 if row["error"] else 0,
        1 if row["blocked"] else 0,
        0 if measured(row) else 1,
        row["used"] or 0,
        0 if row.get("credits_spendable") else 1,
        row["resets_in"] if row["resets_in"] is not None else 0,
    )


# A window that has not reported a reset sorts after every window that has.
# None is not "now": an account whose reset is unknown must never look like the
# one about to refresh, or `--expiring-first` would send every run to the one
# account it knows least about.
NO_RESET = float("inf")


def rank_expiring(row):
    """Usable first, then the window that resets SOONEST, then the emptiest.

    `rank` above keeps the fullest account in front, which is right when a
    window has days to run. This is for the other question: which room is about
    to disappear. The nearest reset wins, and a tie between two windows that
    reset together goes to the one with less left in it — finishing a window
    off costs nothing, and leaving it half used loses whatever was in it.
    """
    return (
        1 if row["error"] else 0,
        1 if row["blocked"] else 0,
        0 if measured(row) else 1,
        row["resets_in"] if row["resets_in"] is not None else NO_RESET,
        headroom(row),
    )


def expiring_order(cfg, rows):
    """`rows` that --expiring-first may use, nearest reset first.

    Dropped: anything that failed, is rate-limited, or was not measured, and
    anything already at the ceiling. The ceiling is the only floor this mode
    has. See config.EXPIRING_CEILING for why it is so much higher than
    min_headroom.
    """
    ceiling = config.expiring_ceiling(cfg)
    usable = [r for r in rows
              if not r["error"] and not r["blocked"] and measured(r)
              and (r["used"] or 0) < ceiling]
    return sorted(usable, key=rank_expiring)


def would_pick(cfg, provider, rows):
    """Which account a bare run lands on — the same rules `select` uses."""
    home = config.home_account(cfg, provider.NAME)
    if home:
        row = next((r for r in rows if r["account"] == home), None)
        if row and has_room(cfg, row):
            return home
    usable = [r for r in rows if not r["error"]]
    return usable[0]["account"] if usable else None
