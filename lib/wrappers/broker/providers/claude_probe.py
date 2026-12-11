"""How much room an account has left, measured by asking for one token.

The provider module declares what claude is. This is the code behind its
probe_row, and it reaches back for the token only when it runs.
"""

import datetime
import json
import os
import subprocess

from .. import config


def _seconds_until(when):
    """Seconds until an instant given as epoch seconds or an ISO-8601 string."""
    if not when:
        return None
    now = datetime.datetime.now(datetime.timezone.utc)
    if isinstance(when, (int, float)):
        moment = float(when) / (1000 if when > 1e11 else 1)
        return max(0, int(moment - now.timestamp()))
    try:
        parsed = datetime.datetime.fromisoformat(str(when).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return max(0, int((parsed - now).total_seconds()))


# How the limits are actually visible. The usage API needs `user:profile` and a
# setup-token carries only `user:inference` — so a year-long token can spend the
# quota and never read it (verified: 403, required_scopes user:profile). The
# harness itself, however, emits the numbers as a `rate_limit_event` in its
# stream: status, utilization, which window, and when it resets. So the probe IS
# a tiny run of claude, and its answer is cached — a run costs a few tokens and a
# couple of seconds, which is fine every few minutes and absurd every invocation.
PROBE_TTL = 600
# An empty measurement is never written at all. Remembering one for even a
# minute is how a single failed probe made an account show dashes while it was
# perfectly healthy, and four probes racing each other over one ~/.claude is
# exactly when a probe comes back empty. Nothing measured, nothing to remember.
# A probe takes seconds; a lock older than this belongs to a run that died.
LOCK_STALE = 90
# How long to wait for the probe that holds the lock, before measuring anyway.
# The waiter used to give up at once and report nothing, which is how a run
# started while another was measuring said "this token cannot read usage".
LOCK_WAIT = 20
LOCK_POLL = 0.5
# Probing claude means RUNNING claude, and parallel runs contend over the same
# state directory. Two at a time measures four accounts quickly enough without
# them tripping over each other.
PROBE_CONCURRENCY = 2
WINDOW_SECONDS = {"five_hour": 5 * 3600, "seven_day": 7 * 86400}
PROBE_PROMPT = "hi"


def _windows(info):
    """Every window the event describes, as (name, {utilization, resetsAt}).

    The harness only lifts a window to the top level of rate_limit_info once it
    is worth warning about; an account with room reports `status: allowed` and
    keeps its numbers in `unifiedWindows` alone. Reading only the top level
    therefore measured accounts near their limit and left every quiet account
    looking unmeasured — which is exactly backwards.
    """
    windows = []
    unified = info.get("unifiedWindows")
    if isinstance(unified, dict):
        windows = [(name, w) for name, w in unified.items() if isinstance(w, dict)]
    if info.get("utilization") is not None:
        windows.append((info.get("rateLimitType"), info))
    return windows


def _probe_cache(account):
    return os.path.join(
        config.CACHE_DIR, "claude-%s-usage.json" % account
    )


# Cache disabled by request: every answer is measured when it is asked for.
# Measured on finik, 11 December: 585 claude sessions in one hour behind about
# twenty real runs. Probing claude means STARTING claude, and with no cache every
# invocation started one per account — nine accounts on that host, and no machine
# default, so each run went through the fallback and measured all nine.
#
# The cache went off because of two faults, and both are answered now. An empty
# measurement is no longer written, so one failed probe cannot make a healthy
# account show dashes. A cached row carries `age`, and the run path says how old
# the number is instead of presenting it as just measured.
CACHE_ENABLED = True


def _read_probe_cache(account):
    if not CACHE_ENABLED:
        return None
    try:
        with open(_probe_cache(account)) as fh:
            cached = json.load(fh)
    except (OSError, ValueError):
        return None
    row = dict(cached.get("row") or {})
    age = datetime.datetime.now().timestamp() - cached.get("at", 0)
    if age > PROBE_TTL:
        return None
    # An older broker wrote empty rows here. One of those would say an account
    # cannot be measured for ten minutes, which is the fault the cache was
    # turned off over.
    if row.get("used") is None:
        return None
    # How old the answer is, so a caller can say so instead of presenting a
    # nine-minute-old number as if it were just measured.
    row["age"] = int(age)
    return row


def _write_probe_cache(account, row):
    if not CACHE_ENABLED:
        return
    # Nothing measured, nothing to remember. A probe comes back empty when the
    # machine is busy or another probe held the state directory, and neither is
    # a fact about the account.
    if row.get("used") is None:
        return
    path = _probe_cache(account)
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        with open(path, "w") as fh:
            json.dump({"at": datetime.datetime.now().timestamp(), "row": row}, fh)
        os.chmod(path, 0o600)
    except OSError:
        pass  # a cache that cannot be written only costs speed


def probe_row(account, auth, cheap_only=False, fresh=False):
    """What the engine ranks on, measured by running the harness once, briefly.

    `fresh` ignores the cache. Asking "what is left right now" must never answer
    from something measured ten minutes ago — that is the whole point of asking.
    The run path still uses the cache: there a stale number costs nothing, while
    measuring would add a harness start to every single invocation.
    """
    cached = None if fresh else _read_probe_cache(account)
    if cached is not None:
        return cached
    if cheap_only:
        return None  # nothing cached, and measuring costs a run — say nothing

    # The lock only made sense alongside the cache: one process measured, the
    # others read its answer. With no cache there is nothing to read, so a lock
    # would just hand them an empty row — which is exactly how a freshly started
    # run reported "this token cannot read usage" while the account was fine.
    # Everyone measures for themselves now; slower, but never blank.
    lock = None
    if CACHE_ENABLED:
        lock = _probe_cache(account) + ".lock"
    try:
        if lock is None:
            raise OSError  # no lock in use — go straight to measuring
        os.makedirs(os.path.dirname(lock), mode=0o700, exist_ok=True)
        if os.path.exists(lock) and datetime.datetime.now().timestamp() - os.path.getmtime(lock) > LOCK_STALE:
            os.remove(lock)  # a probe that died mid-flight must not block forever
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    except FileExistsError:
        # Somebody else is measuring this account right now. Wait for their
        # answer rather than report nothing: a blank row ranks the account below
        # every account that answered, and the account is fine.
        import time

        for _ in range(int(LOCK_WAIT / LOCK_POLL)):
            time.sleep(LOCK_POLL)
            theirs = _read_probe_cache(account)
            if theirs is not None:
                return theirs
            if not os.path.exists(lock):
                break  # they finished without writing one: measure it ourselves
        lock = None  # fall through and measure, holding no claim
    except OSError:
        lock = None

    try:
        return _measure(account, auth, lock)
    finally:
        # Every exit releases the claim: a probe that timed out or was
        # interrupted used to leave its lock behind, and every later probe of
        # that account then reported nothing for the three minutes it took the
        # stale-lock sweep to notice.
        if lock:
            try:
                os.remove(lock)
            except OSError:
                pass


def _measure(account, auth, lock):
    row = {"email": "?", "plan": "max", "blocked": False,
           "used": None, "window": None, "resets_in": None}

    # The provider module, asked for when this runs: it imports this file, so it
    # cannot be imported at the top of it.
    from . import claude
    from ..run import real_bin

    binary = real_bin(claude)
    if not binary:
        # Not "unmeasured": nothing can run at all, so every account carrying
        # this answer is genuinely unusable and must say so rather than queue
        # behind the ones that could be measured.
        row["error"] = "cannot find the real %s to measure with" % claude.BIN
        return row

    env = dict(os.environ)
    env[claude.ENV_NAME] = claude.env_token(auth) or ""
    for name in claude.CLEAR_ENV:
        env.pop(name, None)
    try:
        done = subprocess.run(
            # The probe needs the account, nothing else: no user MCP servers (each
            # would register a fresh client, e.g. an agntbus guest per probe), no
            # hooks, no user or project settings.
            [binary, "-p", PROBE_PROMPT, "--output-format", "stream-json", "--verbose",
             "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--setting-sources="],
            env=env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL
        )
    except subprocess.TimeoutExpired:
        # A busy machine, not a broken one. The row stays unmeasured, so the
        # picker ranks this account below every account it could measure and
        # still uses it if nothing else answered. Marking it an error instead
        # would stop every run on a host whose probes all time out at once.
        return row
    except (OSError, subprocess.SubprocessError):
        row["error"] = "could not run %s to measure it" % claude.BIN
        return row
    except KeyboardInterrupt:
        # Ctrl-C during a probe should end the probe, not be swallowed by it.
        raise

    # claude reports a limit only once it crosses a warning threshold — 75% for
    # the weekly window, 90% for the five-hour one. Below that it says nothing,
    # and an empty row then reads as "no data / broken" when it actually means
    # "comfortably under the line". Remember that the run itself succeeded.
    answered = False
    for line in done.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "rate_limit_event":
            info = event.get("rate_limit_info") or {}
            for name, window in _windows(info):
                used = window.get("utilization")
                if not isinstance(used, (int, float)):
                    continue
                used = used * (100 if used <= 1 else 1)
                # The tighter window wins, exactly as it does for codex.
                if row["used"] is None or used > row["used"]:
                    row["used"] = int(round(used))
                    # The table renders this as a duration, so give it the
                    # window's length rather than its name.
                    row["window"] = WINDOW_SECONDS.get(name)
                    row["resets_in"] = _seconds_until(window.get("resetsAt"))
            # Usage credits are a SECOND purse, and this event describes it
            # apart from the plan: overageStatus is "allowed" while the account
            # may still spend them. Measured on sk, 1 December: the seven_day
            # window said rejected at utilization 1, overageStatus said allowed,
            # and the probe's own run returned subtype success, exit 0. So a
            # rejected window is not the same thing as an account that cannot
            # work, and reading only `status` threw that difference away.
            if info.get("overageStatus") is not None:
                row["credits_spendable"] = info.get("overageStatus") == "allowed"
                row["credits_resets_in"] = _seconds_until(info.get("overageResetsAt"))
            if info.get("status") == "rejected":
                # A rejection carries no utilization — it is past that — but it
                # does carry when the window reopens, which is the thing you
                # actually want to know about an account you cannot use.
                row["used"] = 100
                row["window"] = WINDOW_SECONDS.get(info.get("rateLimitType"))
                row["resets_in"] = _seconds_until(info.get("resetsAt"))
                # "blocked" means work sent here fails. An account serving on
                # credits does not fail, so it stays usable — and stays at 100%,
                # which is exactly what ranks it below every account that still
                # has plan room. Subscription first, credits only if there is no
                # subscription left anywhere.
                row["blocked"] = not row.get("credits_spendable")
        if event.get("type") == "result" and not event.get("is_error"):
            answered = True
        if event.get("type") == "result" and event.get("api_error_status") == 429:
            row["blocked"] = True
            row["used"] = 100

    # Nothing reported, but the harness answered: that is "below the warning
    # threshold", not "unknown".
    if row["used"] is None and answered:
        row["below_threshold"] = True
    _write_probe_cache(account, row)
    return row
