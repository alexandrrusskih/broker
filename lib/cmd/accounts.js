// Which accounts the broker holds for a provider, and letting one go.
"use strict";

const fs = require("fs");
const os = require("os");
const pathMod = require("path");
const config = require("../config");

async function list(positional) {
  const cfg = config.require();
  const provider = positional[0];
  if (!provider) throw new Error("usage: broker accounts <codex|claude|agy|glm>");
  const r = await fetch(`${cfg.url}/listAccounts?provider=${encodeURIComponent(provider)}`, {
    headers: { "x-broker-key": cfg.key }
  });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(`listAccounts ${r.status}: ${body.error || "failed"}`);
  const current = cfg.account || "default";
  const accounts = body.accounts || [];
  if (!accounts.length) {
    console.log(`no ${provider} accounts seeded — run 'broker seed ${provider} --account <name>'`);
    return;
  }
  for (const a of accounts) console.log(a === current ? `* ${a}` : `  ${a}`);
}

async function forget(flags, positional) {
  const cfg = config.require();
  const provider = positional[0];
  const account = flags.account || positional[1];
  if (!provider || !account || account === true) {
    throw new Error("usage: broker forget <provider> --account <name>");
  }
  if (!flags.yes) throw new Error(`refusing without --yes: this drops ${provider}/${account}'s refresh token for good`);
  const r = await fetch(
    `${cfg.url}/deleteAccount?provider=${encodeURIComponent(provider)}&account=${encodeURIComponent(account)}`,
    { method: "POST", headers: { "x-broker-key": cfg.key } }
  );
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(`deleteAccount ${r.status}: ${body.error || "failed"}`);
  console.log(body.existed ? `✓ ${provider}/${account} deleted` : `${provider}/${account} was not there`);
  // Deleting the account in the broker used to leave its token on this
  // machine — and for agy that is the real refresh token, so "deleted" meant
  // deleted in one place only. History stays; credentials do not.
  const { removed, failed } = dropCredentials(provider, account);
  for (const gone of removed) console.log(`  removed its credentials: ${gone}`);
  for (const why of failed) console.error(`  its credentials may still be here: ${why}`);
  if (failed.length) process.exitCode = 1;
  // An explicit home is one directory for every account, so the login in it may
  // belong to another one. It is named, not cleaned.
  const name = { codex: "CODEX_HOME", agy: "BROKER_AGY_HOME" }[provider];
  const explicit = name && process.env[name] && process.env[name].replace(/^~(?=\/|$)/, os.homedir());
  if (explicit && !samePath(explicit, ownDir(provider, account))) {
    console.log(`  not touched: $${name} (${explicit}) — if it holds this account's login, clean it by hand`);
  }
}

function setDefault(flags, positional) {
  const account = positional[0] || flags.account;
  if (!account || account === true) throw new Error("usage: broker set-default <account>");
  const before = config.read().account || "default";
  config.write({ account: String(account) });
  console.log(`✓ default account: ${before} -> ${account} (${config.FILE})`);
  console.log(`  broker-cx and broker-agy pick per run; broker-cl follows this default`);
}

// The broker stores any name, and here the name becomes part of a path: one
// with a separator in it would reach files of somebody else. Anything else is
// allowed, because `broker seed` takes names like alice@example.com.
const oneName = (part) => !/[/\0]/.test(part);

// The profile directory of this account alone, or null where there is none.
function ownDir(provider, account) {
  if (!oneName(account)) return null;
  const w = require("../wrap").WRAP[provider];
  return w && w.profileBase ? pathMod.join(os.homedir(), `${w.profileBase}-${account}`) : null;
}

function samePath(a, b) {
  if (!a || !b) return false;
  if (a === b) return true;
  try {
    return fs.realpathSync.native(a) === fs.realpathSync.native(b);
  } catch (_e) {
    return false; // not known to be the same, so the caller says what it left
  }
}

// Known to be missing. A read-only mount answers EROFS to unlink even where
// there is nothing to remove, so the unlink error alone does not say.
function absent(target) {
  try {
    fs.lstatSync(target);
    return false;
  } catch (error) {
    return error.code === "ENOENT" || error.code === "ENOTDIR";
  }
}

// Where an account's credentials sit on this machine, for the two shapes that
// exist: a file inside a per-account profile, and the wrapper's own cache.
function dropCredentials(provider, account) {
  if (!oneName(provider) || !oneName(account)) {
    return { removed: [], failed: [`'${account}' has a path separator in it, so no local file was looked for`] };
  }
  const w = require("../wrap").WRAP[provider];
  const cached = `${provider}-${account}.json`;
  const paths = [
    pathMod.join(config.CACHE_DIR, cached),
    // Where the engine caches when the config tree is read-only: _cache_dir()
    // in lib/wrappers/broker/credentials.py.
    pathMod.join(process.env.TMPDIR || "/tmp", `broker-cache-${process.getuid()}`, cached)
  ];
  const own = ownDir(provider, account);
  if (own && w.authRel) paths.push(pathMod.join(own, w.authRel));
  const removed = [];
  const failed = [];
  for (const target of paths) {
    try {
      fs.unlinkSync(target);
      removed.push(target);
    } catch (error) {
      if (!absent(target)) failed.push(`${target}: ${error.message}`);
    }
  }
  return { removed, failed };
}

module.exports = { list, forget, setDefault };
