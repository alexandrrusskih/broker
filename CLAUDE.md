# broker — working notes

## Add a new claude account

One command does the whole path:

```sh
broker-cl auth <name>
```

It runs `claude setup-token`, reads the printed token out of the output, then
calls `broker seed claude --account <name>` itself.

Steps and traps:

- Sign in as the account you add, not as whoever the browser remembers. Use a
  private window.
- `claude setup-token` prints the token one time only. The wrapper reads it from
  the output. Do not copy it by hand, and never print it or write it down.
- A name may hold letters, digits, dot, dash and underscore.
- Do not run `claude login` by hand. The shim picks an account and hands it
  credentials, so the login goes to the wrong account and writes no token.

Warning: run the login on the host. Do not run it in a box. The token reaches
the broker, but a box receives it as an environment variable at start, so only
boxes started after that see the new account.

Over ssh the login changes to the device-code flow by itself, because the
localhost redirect cannot reach a browser. `--device` and `--browser` force it.

After the login:

```sh
broker accounts claude               # the seeded names, no probe, no cost
broker-cl list                       # plan, percent used, when it resets
broker-cl account <name> -p "hi"     # one run on it, the default untouched
CLAUDE_ACCOUNT=<name> claude         # the same through the environment
broker set-default <name>            # make it this machine's default
broker-cl delete-auth <name>         # forget it again
```

## What is different about claude

- `CREDENTIALS = "env"`: the token travels in `CLAUDE_CODE_OAUTH_TOKEN`. claude
  needs no per-account profile directory, unlike codex (`~/.codex-<account>`)
  and agy (`~/.agy-<account>`).
- A setup-token lives for a year and never refreshes. The broker keeps it and
  hands it out. It is not a refresh authority here.
- The quota numbers are unreadable: a setup-token carries `user:inference`, and
  `/api/oauth/usage` demands `user:profile`. The account table gets its percent
  from a live probe instead.
