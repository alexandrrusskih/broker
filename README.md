# @pbl/broker

Centralized OAuth **token broker** — the *sole refresh authority* for
`codex` / `claude` / `agy` across CI runners and dev machines. It owns the
rotating refresh token, refreshes it centrally under a lock, and hands out fresh
access tokens — so no two clients ever race and burn each other's refresh token
(`refresh_token_reused`).

The broker can run **self-hosted** (one HTTP server + private JSON files) or as
Cloud Functions in a **dedicated Firebase project**. The API and refresh logic
are shared; clients only need a URL and a key. For a private Tailscale endpoint,
system LaunchDaemon and remote Docker clients, see [self-hosted setup](docs/self-hosted.md).

In the Firebase deployment, refresh
tokens live in Firestore (Google-managed encryption at rest, no customer-managed
KMS). Deny-all client rules isolate the database; only the function's Admin SDK
accesses it. A Secret Manager value protects the atomic one-time bootstrap.

## Install

git is the only source. The npm registry copy trails this repo, so installing
from it would put an older CLI — and an older `broker-cx` — over a working setup.

```sh
bash install.sh          # installs CLI; optionally prompts for a client connection
bash install.sh --server # opt-in macOS system daemon, suitable for SSH/headless use
```

Or by hand, from a checkout:

```sh
bun install -g .  # or: npm install -g .
```

An existing client connection is left untouched. A new client can enter its URL
and key interactively (the key is hidden), or use
`bash install.sh --client-config /path/to/client.json --no-ask`. A client install
does not create a daemon or replace the native Codex command; installing its shim
is the explicit `broker codex install` step.

`broker upgrade` updates the CLI and already-installed wrappers; `--all` also
updates the native harnesses. **Only `broker upgrade --server`** additionally
updates/restarts an installed self-hosted daemon. Firebase deployment is unchanged.

For **Medulla in Docker**, run this once on each Docker host (Docker Desktop or
Colima):

```sh
broker setup --container
# Or import a securely delivered CLIENT config directly:
broker setup --container --client-config /path/to/client.json
```

This installs the container Codex shim and a private client config in Medulla's
host overlay, then verifies authenticated access from a temporary container on
the default Docker network. It does not change the host's Codex setup.
An existing overlay keeps its connection; otherwise the saved host client is
used. On a managed broker server, a loopback connection is replaced by that
same server's external URL from `client.json`. Use `--url` to explicitly choose
a container-reachable endpoint. Container DNS/routing must reach it; ordinary
`docker run` does not mount Medulla's overlay automatically. For a known
Tailscale hostname that fails DNS on Colima, setup offers a single-host DNS
mapping and asks before restarting that profile. `--no-ask` never restarts
anything: an unresolved connection exits nonzero, not "ready". Docker Desktop
network settings are never edited. The probe uses `python:3.12-slim` (pulled if
missing); `--image <trusted-image-with-python3>` checks another image instead.

For an unpublished branch use `bash install.sh --from /path/to/checkout`
(add `--server` for the server), and `broker upgrade --from /path/to/checkout`
(also add `--server` to update that daemon). Without `--from`, both commands use
the upstream default branch, not the branch of the current directory.

## Use (zero-manual)

```sh
# 1) deploy to a dedicated Firebase project (functions + deny-all rules + key)
broker deploy --project my-broker-project --dedicated-project

# 2) log in to a provider as usual, then hand the broker its refresh token
codex login                # or: claude /login, agy
broker seed codex

# 3) use the wrapper instead of the bare CLI — it pulls auth from the broker
broker codex install       # 'broker-cx' + shim: plain 'codex' goes through the broker too
broker-cx exec "..."              # codex via broker; no rotation race
```

In CI, fetch a fresh auth file from the broker before running the tool. The
auth file now carries an **opaque handle**, not the real refresh token, so codex
must be told to route its own mid-session refresh/logout back through the broker —
otherwise, the moment codex self-refreshes, it would POST the handle to OpenAI and
fail. Export both override URLs with the same account (`broker-cx` does this for you; bare
CI codex must do it explicitly):

```sh
ACCOUNT="${CODEX_ACCOUNT:-account-a}"
install -d -m 700 ~/.codex
( umask 077; broker get codex --account "$ACCOUNT" --format authjson > ~/.codex/auth.json )
# Route codex's refresh through the broker ONLY when it handed us a HANDLE (64-hex).
# While the rollout flag is off the broker returns the REAL token, and codex must keep
# refreshing against OpenAI — setting the overrides then would POST the real token to
# /oauthRefresh and 401. This mirrors what `broker-cx` does automatically; do not export the
# overrides unconditionally.
RT=$(jq -r '.tokens.refresh_token // ""' ~/.codex/auth.json)
if printf '%s' "$RT" | grep -qE '^[0-9a-f]{64}$'; then
  BROKER_URL=$(jq -er '.url' ~/.config/broker/config.json)
  export CODEX_REFRESH_TOKEN_URL_OVERRIDE="$BROKER_URL/oauthRefresh?provider=codex&account=$ACCOUNT"
  export CODEX_REVOKE_TOKEN_URL_OVERRIDE="$BROKER_URL/oauthRevoke?provider=codex&account=$ACCOUNT"
fi
```

## Commands

| Command | What |
|---|---|
| `broker setup [--url <url> \| --client-config <file>] [--no-ask]` | Connect a new client without overwriting an existing connection. |
| `broker setup --container [--client-config <file>] [--url <url>] [--image <image>] [--no-ask]` | Prepare Medulla's overlay and verify container access; Colima DNS repair/restart requires confirmation. |
| `broker server install [--url <url>]` | Install/update a macOS system LaunchDaemon. |
| `broker server status\|restart\|stop` | Manage the system daemon. |
| `broker upgrade [--all] [--server] [--from <checkout>]` | Update CLI/wrappers, optionally harnesses and/or the managed server. |
| `broker deploy --project <id> --dedicated-project [--alert-webhook <url>]` | Secure deploy + bootstrap + save config. |
| `broker seed <codex\|claude\|agy>` | Give the broker a freshly-logged-in refresh token. |
| `broker get <provider> [--format authjson\|raw]` | Fetch a fresh token (scripts/CI). |
| `broker <provider> install` | Install a `broker-cx`/`broker-cl`/`broker-agy` wrapper. |
| `broker accounts <provider>` | List the accounts seeded for a provider. |
| `broker forget <provider> --account <name> --yes` | Delete an account and its token from the broker. |
| `broker set-default <account>` | Set the default account for commands and wrappers. |
| `broker config [--url <url>] [--key <key>]` | Show/set local config. |

## `--box`: give the harness everything, inside a container

The point is not sandboxing for its own sake. It is being able to say yes to
every permission a harness asks for — write files, run commands, install things —
while the blast radius stays the directories you named.

```sh
broker box build                 # the image: claude, codex, agy, gh, glab, node, bun, docker, medulla
claude --box work                # interactive, with only what 'work' lists
claude --box work --resume abc   # past sessions are still there
codex --box work exec "..."      # same box, other harness
```

Boxes live in `~/.config/broker/boxes.json`, which is yours to edit and is never
rewritten by the broker (comments are fine):

```jsonc
{
  "work": {
    "rw": ["~/Projects/example"],
    "ro": ["~/Projects/reference"]
  }
}
```

The [complete box example](box/boxes.example.jsonc) lists every supported
profile setting, including Docker, SSH, MCP, path mapping and remote machines.

### `--box .`: the project you are in

```sh
cd ~/Projects/new-thing
agy --box .                      # no entry needed
```

`.` is the git repository around the current directory (or the directory itself
outside one), read-write and nothing else. A box whose `rw` already holds it is
used as it is, `ssh` and all; any other project gets a box made on the spot,
and nothing is written to the file. The way back it prints is `--box .` again,
from the same project. A home directory, or anything above one, is refused.

What such a box carries besides the project comes from `__defaults` — which is
also the starting point of every named box:

```jsonc
"__defaults": {
  "env": { "GIT_AUTHOR_NAME": "Me", "GIT_COMMITTER_NAME": "Me" },
  "mcp": { "codebase-memory": { "identity_env": ["CBM_ALLOWED_ROOT"] } }
}
```

A box's own value wins: objects merge key by key, lists add to the template's.
`rw` and `dockerfile` are refused there, since they would apply to every box.

### Other harnesses in the same box

A box is built around the harness that starts it. Everything else in the image
is a binary with no login — so medulla in an agy box could not run a claude or
codex node. A box that names them carries them too:

```jsonc
"__defaults": {
  "harnesses": ["claude", "codex", "agy", "opencode"]
}
```

Each comes along as it would as the box's own: its directory, an account picked
for it on the host the way a run of it would pick one, its credentials, its MCP
servers. The harness that started the box is not carried twice. One that has no
account to give is left out with a line saying why; the box still starts. Say
`"harnesses": false` in a box to carry none of them there.

Every one of them is another set of credentials inside the container — that is
the price, and why nothing is carried unless a box says so.

A box that needs more than the base image brings its own Dockerfile:

```jsonc
"infra": {
  "rw": ["~/Projects/example-infra"],
  "dockerfile": "~/Projects/example-infra/.box/Dockerfile"
}
```

It starts `FROM broker-box`, and `broker box build` builds the base and then
every box extending it, tagging this one `broker-box-infra`. Keeping project
tools out of the base is the point: a rust toolchain for one project and
browsers for another would quadruple an image every box shares. See
`box/Dockerfile.example`.

A box also decides what flags the harness starts with — including how much it is
trusted inside:

```jsonc
"work": {
  "rw": ["~/Projects/example"],
  "args": { "claude": ["--some-flag"], "codex": ["--another"] }
}
```

The broker does not decide that for you, and nothing is implied by a box
existing: an empty `args` means the harness behaves exactly as it does outside.
A plain list applies to every harness; flags you type yourself win, because the
box's come first.

Three decisions are worth knowing about:

**Paths match the host exactly.** `~/Projects/example` is mounted at
`~/Projects/example`, and `$HOME` is your `$HOME`. Harnesses key session history
off the absolute path of the working directory, so a project remapped to
`/workspace` would lose every past session and every `--resume`.

**The harness's own directory comes along, whole.** `~/.claude` for claude,
`~/.codex` for codex, `~/.gemini` for agy: settings, MCP servers, agents,
commands, history. Listing
parts of it would silently drop whatever the next release adds. The one exception
is the credentials file, which is covered by an empty one — the token arrives
from the broker in the environment, and a copy on disk inside the box is a copy
that can leave it.

**codex's folder trust is answered for you.** codex asks it on its first screen,
and inside a box the answer cannot be saved: `config.toml` travels read-only, so
the write dies with `-32603` and the session never starts. The broker mounts a
staged copy instead, with the box's own `rw` paths trusted and the directory the
box starts in with them. Both are needed: codex keys trust on that exact path
and inherits nothing from a parent, so a box whose `rw` list is one wide tree
would otherwise pre-answer a question codex never asks and leave the real one to
die on the read-only mount. Your `~/.codex/config.toml` is not touched, and a
path you have already decided on, either way, keeps your decision.

Everything after a bare `--` reaches the harness untouched, so a prompt that
mentions `--box` is a prompt.

### What a box shares, and what it keeps

Sessions are shared; databases are not.

The harness's own directory comes along on its own — settings, MCP servers,
agents, history. Inside that directory the split is:

| | |
|---|---|
| session files (`jsonl`) | **shared** — written straight into the real pile on the host |
| databases (`*.sqlite`) | **private** — a copy per box, made fresh at every start |
| journals (`-wal`, `-shm`) | **private**, cloned and mounted alongside their database |

The databases cannot be shared, because SQLite's locks do not cross the
container boundary: a box holding an exclusive lock is invisible to the harness
outside, both write at once, and the file tears. Measured, then seen repeatedly
in one afternoon as "database disk image is malformed" and "wrong # of entries
in index".

The journals are part of that and are easy to miss. SQLite keeps them BESIDE
the database, and the newest pages live in `-wal` until a checkpoint folds them
in. Cloning the database alone leaves the journals coming from the directory
mount underneath — so a box writes its pages into its own copy and its journal
into everyone's. They are cloned too, including when the host has no journal
yet, since SQLite would otherwise create one in the shared directory the moment
it opens the database.

Nothing is lost by working on a copy, because the work itself is in the session
file, which is shared. On the way out the box asks the harness to read that
session back into the history out here (see `BOX_SYNC`), in the background —
folding is a full scan of every session the harness has, and waiting for it held
the prompt for seconds.

One consequence worth knowing: a thread started inside a box is recorded in the
box's copy of the database, and that record dies with the copy. The session
file survives, so `resume <id>` opens it and registers the thread out here — the
line the box prints on the way out is exactly that command. Until it is opened
once, the thread will not appear in the picker.

Registering it automatically on the way out was tried and taken back out.
Archiving the session and unarchiving it does the job, but between those two
commands the session IS archived — and a box starting in that instant clones a
database that says so, then refuses to reopen its own session over a thread the
host considers perfectly live. The session file is the record; one `resume` is
the price of having it listed.

### When a box dies badly

A harness takes the terminal over completely: alternate screen, mouse
reporting, and the kitty keyboard protocol, in which Enter arrives as `27;3u`
and an arrow as `1:1A`. On a normal exit it undoes all of that.

Killed outright it undoes none of it, and the pane is left answering the
keyboard in a language the shell underneath does not speak — typing into it
produces `zsh: command not found: 1:1A`. So the undoing lives out here, in the
thing that outlives the container: the terminal's settings are captured before
the run and restored afterwards whatever happened — a clean exit, a crash,
`docker stop` from another window, SIGTERM.

SIGKILL cannot be caught. For that one:

```sh
broker box repair    # run it in the pane that went strange
```

### ssh from a box

Mounting `~/.ssh` hands a box every key on the machine — GitHub, the cloud VMs,
whatever else is in there — when what it usually needs is one host. So keys are
named, one at a time:

```jsonc
{
  "work": {
    "rw": ["~/Projects/example"],
    "ssh": { "hosts": { "10.0.0.5": "~/.ssh/box_work" } }
  }
}
```

Only that key is mounted, at its own path. The others are not forbidden — they
are absent, so nothing inside can use them however it is asked to. The generated
config pins the host to its key with `IdentitiesOnly`, because the tools that
need this call plain `ssh <host>` with no `-i` of their own, and `known_hosts`
is built from your own, filtered to the hosts the box actually uses.

Your `~/.ssh/config` does not come along either, so a name that is not an
address needs spelling out — otherwise it resolves on the host and to nothing
inside the box:

```jsonc
"ssh": {
  "hosts": {
    "10.0.0.5": "~/.ssh/box_work",
    "gateway": { "key": "~/.ssh/box_gw", "hostname": "100.64.0.7", "user": "ops", "port": 2222 }
  }
}
```

`hostname`, `user`, `port` and `proxyjump` are written in ssh's own spelling;
anything else is passed through as given.

A box with no `ssh` section gets no ssh material at all.

### MCP inside a box

MCP servers keep working, including the ones that could never run in a container:
some of them are native macOS binaries, and the image has nothing to run them
with. So the server stays on the host and only its stdio crosses the
boundary — a listener on loopback here, a stand-in mounted **at the server's own
command path** there. The harness's config is not rewritten: it already points
at that path.

Servers reached over http need none of this and are left alone.

A loopback port is reachable by every process on the machine, so the first line
a client sends is a secret generated per listener and readable only by you
(`~/.config/broker/box/`). A connection that does not match is closed before any
server is spawned.

A bridged server also inherits the environment of whatever raised it, and then
outlives that shell. agentbus is the clear case: it takes its bus identity and
workspace from the Herdr pane it was started in (`ws_slug` comes from the Herdr
workspace, nothing else), so a listener raised in one pane and reused from
another would post to the bus as the wrong agent. A listener therefore belongs
to the identity that raised it; a different pane or workspace gets its own. Add
`"identity_env": ["SOME_VAR"]` under a server in a box if it keys on something
else.

Since the server runs on the host, it answers with the host's view of the world —
which is usually right (agentbus keeps your identity on the bus) and sometimes
not (a code-memory server would answer about the whole machine). So a box can say
what a server should see:

```jsonc
{
  "work": {
    "rw": ["~/Projects/example"],
    "mcp": {
      "codebase-memory": {
        "env": {
          "CBM_ALLOWED_ROOT": "~/Projects/example",
          "CBM_CACHE_DIR": "~/.cache/code-memory/example"
        }
      }
    }
  }
}
```

Any variable the server reads can go in there, `~` included. A value that is an
existing path is resolved through symlinks first — writing `~/Projects/foo` where
that is a link would otherwise key a code-memory database under a second name and
reindex the project from scratch. Values that are not paths are left alone.

The cache usually needs no box of its own: the server keys a database per
project already, so one store holds them all, and it lives on the host — the box
never touches those files. Split it only if you want the projects' databases in
separate directories.

`CBM_ALLOWED_ROOT` defaults to the box's first `rw` path even without that — as
the **physical** path, because that server keys its per-project database off the
path it is given, and the symlinked spelling would start a second database and
reindex the project from scratch. Set `"mcp": false` to bridge nothing.

For the same reason a project that is a symlink (`~/Projects/foo` →
`/Volumes/.../foo`) is mounted under **both** names. A server running on the host
resolves symlinks and answers with the physical path; without the second mount
the harness inside the box could not open a single file it named.

### Logging into an MCP server that wants OAuth

Some servers are reached over https and ask you to sign in (an error tracker, a
ticket tracker, anything with accounts of its own). Two things decide whether
that login survives, and both bite inside a box.

**Log in on the host, not in a box.** The flow opens a browser and waits on a
callback at `http://127.0.0.1:<port>`. A container has no browser, and the port
it listens on is not the port your browser would reach. Signing in on the host
is enough, because the tokens are shared — see below.

**Keep the tokens in a file.** codex stores them in the system keyring by
default, and a container has none: the callback arrives, the login succeeds, and
then there is nowhere to save it. In `~/.codex/config.toml`:

```toml
mcp_oauth_credentials_store = "file"
```

It is read at startup, so a box already running keeps the old setting.

**The tokens themselves are shared, deliberately.** They are credentials for
OTHER services, and those services are the same whichever account the broker
picks — so `~/.codex/.credentials.json` and the locks beside it are shared by
every profile, and a box gets the real file rather than an empty stand-in. One
login, and it holds for every account and inside every box.

The same applies to claude: `~/.claude/.credentials.json` holds `mcpOAuth`, not
the account's token — that one arrives in the environment and is never written
to disk — so it travels into a box like the rest of the directory.

A server that speaks stdio needs none of this: it runs on the host as you, and a
box reaches it through the bridge above.

### A browser on the host, opened from a box

An agent in a box meets a login wall — IAP, OAuth, a console that wants a human
— and has nowhere to put a browser. The container has no display, and the
browser you are already signed in to is on the host, with the host's cookies. A
Chromium inside the box is a different browser with an empty profile, and Xvfb
is a display nobody is looking at.

So the browser stays on the host and only the URL crosses. A box that asks for
it gets a stand-in at `open` and `xdg-open`:

```bash
open https://admin-staging.example.com/settings
# → opened on the host in Google Chrome: https://admin-staging.example.com/settings
```

It is **off unless a box asks**, and a box may be held to the hosts it needs:

```jsonc
"work": {
  "rw": ["~/Projects/example"],
  "browser": ["admin-staging.example.com", ".example.com"]
}
```

| value | what the box may open |
| --- | --- |
| `true` | any `http`/`https` address |
| `["host", …]` | those hosts; an entry starting with `.` matches subdomains |
| `{"app": …, "allow": …}` | the same, plus which browser to open |

A URL opened in a signed-in session is not passive — a plain GET can change
state, and a session that reaches an admin console reaches it as you — so the
host decides, every time: `http`/`https` only, no credentials in the URL, one
address per call, at most one window every two seconds and thirty in an hour.
The address is decided on as a parsed URL rather than as a string, because an
allowlist a caller can get past by spelling the host differently is decoration.
Every request is appended to `~/.config/broker/box/browser.log`, allowed and
refused alike.

Two things it does not do. The window opens in the session of the user running
the broker **on the machine the box runs on** — a box on another machine opens
it there, not on yours, and with no one logged in to that screen `open` fails
and the box is told so. And it does not hand the agent your login: the cookies
stay in the host's browser. An OAuth flow whose callback must return to
`127.0.0.1` inside the container needs more than this bridge.

### Reaching the terminal manager from a box

Herdr runs on the host and a box can be told it may call it. Its socket is not
the obstacle — it crosses, and a process inside connects to it — the client is:
`herdr` is a macOS binary and a Linux container has nothing to run it with. So
the socket stays on the host and the command crosses, the same shape as the
browser above.

```jsonc
"work": {
  "rw": ["~/Projects/example"],
  "herdr": ["tab", "pane"]
}
```

The first word decides, which is how herdr groups its own commands. `true`
gives everything; a box that declares nothing gets no stand-in at all. Narrow
it on purpose: through that socket `herdr agent read` shows any agent's screen,
`send-keys` types into any of them, and `pane process-info` prints command lines
that carry the fleet's tokens.

Both bridges keep their rule for as long as they live, and they outlive the
container — the port and the secret are written into the stand-in when the box
starts. A rule you narrow in `boxes.json` replaces the listener, so boxes
already running hold the old port and lose the bridge, which is the right
direction to fail when access is being taken away.

## Accounts

Tokens are isolated per account in the broker, and every command takes
`--account <name>`.

The account is resolved per run: `$CODEX_ACCOUNT` / `$CLAUDE_ACCOUNT` /
`$AGY_ACCOUNT`, then `$BROKER_ACCOUNT`, then the default from
`broker set-default` — and with none of those set, the wrapper picks whichever
account has the most headroom left.

claude needs no profile: it takes its token from the environment, so `~/.claude`
stays one directory for every account — MCP servers, projects and history are
shared without a single symlink. codex and agy read a credentials *file*, so each
of their accounts gets its own profile directory (`~/.codex-<account>`,
`~/.agy-<account>`) and parallel runs never share one auth file.

## broker-cx: pick the account with room left

`broker-cx` chooses an account one of three ways: you name it, **your own account still
has room**, or it falls back to whoever has the most headroom left.

The sticky default is the point: an account should be used from as few places as
possible, because every extra machine on it is another IP against the same
subscription. So while your account (`broker set-default <name>`) has at least
20% of its window left, `broker-cx` stays there and **does not probe the others at all**
— a probe carries that account's own token, which would light it up from here
too. Below the threshold it looks for room elsewhere. Set `min_headroom` in the
broker config to move the line.

```sh
broker-cx                    # auto-pick, then run codex
broker-cx exec "..."         # same, arguments pass straight through
broker-cx account            # table: plan, % used, when it resets (broker-cx list is the same)
broker-cx account account-a  # run this one, whatever the default is
broker-cx auth account-b     # log a new account in and hand it to the broker, in one go
broker-cx login / logout / update   # pass straight through to codex, no account picked
broker-cx delete-auth account-b # forget it again — asks for the name first
broker-cx refresh            # create/link a profile for every seeded account
broker-cx version            # what is installed, and whether broker-cx is behind the repo
broker-cx upgrade            # pull the newest broker + wrapper from git, then update codex
```

```
   ACCOUNT    EMAIL               PLAN  USED  WINDOW  RESETS IN  CREDITS  RESETS  STATUS
*  account-a  user-a@example.com  pro   98%   7d      18h 05m    —        (1)     ok
   account-b  user-b@example.com  pro   100%  7d      13h 27m    62500!   1       limit reached

! = a balance this plan will not spend on the model in use — money on the account, not room to run.
(n) = banked rate-limit resets, not redeemable yet: one applies only once that account is out of room.
Neither is used to pick an account — `broker-cx` still goes by the window alone.
```

`CREDITS` and `RESETS` are reported, not acted on, and both are easy to read as
more room than they are.

A credit balance is not permission to spend it. Whether credits unlock a model
is a property of the PLAN: on one that already includes the model the answer is
no, however much money is on the account. Measured here with two `pro` accounts
holding 62500 each and `credits_would_enable: false` on every model, beside a
`prolite` account with a zero balance and the same field true. A balance the
plan will not take is flagged `!` rather than hidden — it is real money, it is
just not a way past a spent window.

A banked reset ("Full reset") clears both windows and moves the weekly date
about seven days out, and each account gets very few. The snapshot reports two
different numbers: how many are banked, and how many could be redeemed right
now — which is none until that account is actually out of room. A parenthesised
count is the first kind, so a column of them does not read as a way out.

Only providers that report these get the columns at all. A table of dashes says
"this account has none" where the truth is "this harness never says" — so for
`broker-agy` and `broker-cl` the table is the seven columns it always was.

The limits come from the same account snapshot codex shows under `/status`, and
reading them costs no quota — so every run reads them fresh, in parallel. That
is a second or two on the auto-pick path; naming an account skips it entirely.

Each account gets its own `$CODEX_HOME` — `~/.codex-<account>`, with no account
inheriting `~/.codex` by being special; it stays put as the shared original. The
shared parts — runtime, `config.toml`, `hooks.json`, plugins, skills, rules,
prompts, sessions — are symlinked back to `~/.codex`, so switching accounts
never forks your settings or history — the model cache included, since a stale
one only costs a refetch. An explicit `$CODEX_HOME` still wins.

A bare `broker-cx` already creates and re-links the profiles it sees on the way past —
it is filesystem work measured in fractions of a millisecond, so it is not worth
a separate step. `broker-cx refresh` is the explicit version: it also installs each
account's auth file, so every profile works straight away, including under a
bare `codex` with an explicit `CODEX_HOME`. It also points out profile
directories left behind by accounts the broker no longer knows, without touching
them.

`broker-cx auth <name>` is the whole onboarding of an extra account: it creates
`~/.codex-<name>` with its symlinks, runs `codex login` inside it (device-code
flow when it sees an SSH session, since a localhost redirect cannot reach a
browser on the other end), seeds the refresh token to the broker and reports
what the account has left. `--device` / `--browser` force either flow.

### codex's shared daemon is off on purpose

`features.daemon_auto_start = false` sits in `config.toml`, and moving it back
undoes the account pick.

codex 0.159 added a shared background app-server and turned it on by default.
It is a singleton: the first window to want one starts it, and it keeps THAT
window's environment for as long as it lives — `CODEX_HOME`, `CODEX_SQLITE_HOME`
and the refresh overrides, all of them pinned to whichever account happened to
go first. Every window afterwards attaches to it.

Which means the pick above stops meaning anything. `broker-cx` reads the limits,
chooses the account with room and points the run at its profile — and the run
then attaches to a daemon still holding the previous account's home and token
overrides. Seen here as a daemon running under `~/.codex-fsun` while the
account with room was a different one: the work billed to fsun regardless. The
per-window database split goes the same way, collapsing back onto whichever
`CODEX_SQLITE_HOME` the first window had.

In a box it does not degrade, it fails outright. The daemon is resolved from
`$CODEX_HOME/packages/app-server-daemon/current/bin/codex`, and inside a box
that path is the host's — a `Mach-O 64-bit executable arm64` handed to a Linux
container, which cannot exec it:

```
Error: failed to spawn detached app-server process using
/Users/you/.codex-<account>/packages/app-server-daemon/current/bin/codex: ENOEXEC (8)
```

One line in `config.toml` covers both, because every profile symlinks to that
one file — host and box alike, with nothing to remember per invocation and no
flag threaded through the wrapper. `codex --no-daemon <command>` is the
per-invocation version if you ever need it for one run.

What the daemon buys is several front-ends on one set of sessions: `codex
agents`, the desktop app, `remote-control` pairing, `--remote ws://…`. None of
that applies to a box, which is one container running one session; on the host
it is a real feature, and the price is that the account the broker picked is no
longer the account you run on. Re-enable it with `codex features enable
daemon_auto_start` only if you have stopped caring about the pick.

### A window's databases, and what keeps them

Each codex window gets its own copy of the SQLite set, under
`~/.cache/broker-box/codex-db/<key>`. That copy is the only place that window's
conversations live until `_share_threads` carries them to the canonical set, so
removing one is not reclaiming space, it is deleting history.

Two sweeps run at window start, and only there. One frees room when the volume
drops below `BROKER_CODEX_DB_FLOOR_GB` (25 by default; **0 turns it off, and
with it the only thing that frees space when the volume fills**). The other
removes the sets of windows whose process group is gone.

A window announces that it is alive by holding a lock in
`codex-db/locks/<key>.lock`, and a sweep removes nothing it cannot lock itself.

The lock sits BESIDE the pool, never inside the set it protects, and that is
the whole point of where it is. A descriptor holds an inode; it never holds a
name. Put the lock inside the set and the removal deletes it on the way
through, after which a window that starts creates a new file at the same path,
locks it, and agrees with itself — while the sweep is still deleting the rest
of that set underneath it.

A set is also renamed out of the way before a single file goes, so its name is
free at once and a window that starts gets a clean set instead of a
half-removed one.

The lock is taken before the harness is told where to write, and it lasts as
long as the descriptor does: `execv` carries it into the harness and `fork`
copies it to the harness's children, so the kernel frees it when the last
holder closes it. A child that deliberately closes its descriptors, or re-execs
with close-on-exec set, drops out of that count — the guarantee covers what
inherits the descriptor, not every process that may touch the files.

Warning: do not put this pool on a network volume or share it between
machines. `flock` is reliable on a local filesystem and is not on a network
one, and a process group number means nothing on another host. The broker
reads the mount table and refuses to sweep at all when it cannot see the word
`local` there, so a shared pool grows without bound instead of losing a live
window's history. That refusal is the safe failure, not a bug to work around.

Warning: a window whose set exists but cannot be locked does not start. The
run ends with a message naming the lock, deliberately — the alternative is a
window writing into a set that a sweep still believes belongs to nobody.

A pool that cannot be created at all is a different case and does not end the
run: there is no set of its own, so there is nothing for a sweep to take, and
the window falls back to the shared databases. An earlier version of this
section claimed both cases ended the run, which the code never did.

A set made before locks existed has no lock of its own, and those are still
judged by their process group alone. That path is weaker, and it is kept
because removing it would take protection away from windows that are open
right now.

## broker-agy: the same, for agy

agy has no config-dir variable — it reads `$HOME/.gemini` and nothing else — so a
per-account profile has to be a whole home directory. `~/.agy-<account>` is built
as a mirror of yours: every entry is a symlink back to the real home, and only
the directories on the way down to `.gemini/antigravity-cli/antigravity-oauth-token`
are real. Chats, history, settings and trusted workspaces stay shared; the
credentials do not. The child is handed that directory as `$HOME`, so nothing
about your own shell changes.

Google does not rotate this refresh token and tolerates concurrent refreshes, so
none of codex's handle/lease machinery applies: the broker owns the account by
being what hands the token out. Accounts rank on Antigravity's own quota view,
tightest premium model first.

```sh
broker agy install          # broker-agy + shim, so plain `agy` goes through the broker
broker-agy auth <name>      # agy prints a Google URL; paste the code back
broker-agy list             # what is left on each account
AGY_ACCOUNT=<name> agy …    # pin one run through the environment
```

The repository does not ship a Google OAuth client credential. It belongs to the
application rather than to whoever is adding an account, so it goes in the
broker's own config once and no machine holds it again:

```sh
broker config-set agy_client_id <id>
broker config-set agy_client_secret <secret>
broker config-get                       # agy_client_id_set / agy_client_secret_set
```

The value is never read back or echoed — `config-get` answers whether, not what.
`AGY_OAUTH_CLIENT_ID` and `AGY_OAUTH_CLIENT_SECRET` still override it for a
single `broker seed agy`, and the broker stores whatever it was given with that
account's token.

Seeding is admin-only: a client key may fetch tokens and not seed them, so a
teammate given one can run everything except `broker seed`. Either the person
who runs the broker seeds that account, or they hand over an admin config and
you point `BROKER_CONFIG` at it.

agy also updates itself in place, over the very path the shim occupies — so the
wrapper sets `AGY_CLI_DISABLE_AUTO_UPDATE=1` on every run, and `broker-agy
upgrade` is how you move versions. For the same reason `broker agy install`
moves the real 178 MB binary into `lib/broker/real/` first; `broker agy
remove` puts it back.

`broker-cx upgrade` installs the CLI straight from the source repo, so a fix to the
wrapper is one push away — no publish step in between. Override the source per
machine with `src_repo`/`src_subdir` in the broker config, or install from a
local checkout with `broker-cx upgrade --from <dir>`. If the repo cannot be reached the
command stops and says so, rather than reaching for an older published copy.

## Rule

Once a provider is seeded, **don't run the bare CLI/app under that account** —
only the broker may refresh, or the rotation race returns. Use the wrapper.
