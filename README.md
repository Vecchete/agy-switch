# agy-switch

Keep several accounts and keys for the Antigravity CLI (`agy`) on one Linux machine, and switch the one agy uses
with one command. Google sign-ins, Gemini API keys and the keys of LLM gateways such as LiteLLM are all accounts,
and nothing else changes: the same `~/.gemini`, the same settings, rules, MCP servers and conversations for every
account.

```text
$ agy-switch personal
agy uses personal from its next session.
```

agy-switch is an independent project. It is not made or endorsed by Google. It works on the files where agy keeps
its sign-in and its settings, so an update of agy can break it. [Compatibility](#compatibility) lists the versions
it was tested with.

## Contents

- [Why](#why)
- [Features](#features)
- [Requirements](#requirements)
- [Install](#install)
- [Quick start](#quick-start)
- [Usage](#usage)
- [What a switch changes](#what-a-switch-changes)
- [Groups](#groups)
- [Rotation](#rotation)
- [Your data](#your-data)
- [For programs](#for-programs)
- [Limitations](#limitations)
- [Compatibility](#compatibility)
- [Uninstall](#uninstall)
- [Tests](#tests)
- [License](#license)

## Why

agy keeps one Google sign-in per home and has no command to sign out: changing accounts means deleting its
token file and signing in again. agy-switch keeps every account signed in and swaps only
the sign-in.

## Features

- One command switches agy, from any folder. New agy sessions take the new account, and
  [those that run come along](#the-sessions-that-run).
- Sign-ins happen beside the one in use, in a home of their own, never over it.
- The sign-in agy renews goes back to the account it belongs to, told by its Google account.
- `list` shows what each account has left: the 5-hour and weekly buckets of each family of models, as
  `agy usage` shows them, for a Google sign-in; its budget for a gateway key. Each account is read in a home of
  its own, which also keeps its sign-in alive.
- Rotation, once you turn it on: when a family of models of the account in use is used up, agy moves to the next
  account with room, in the order you set. The 5-hour limit counts, unless you say otherwise.
- Groups, for keys that belong together, and a JSON interface for programs that drive it.
- No key or token is ever printed or put on a command line.

## Requirements

- Linux, Python 3.8 or later, and agy, with `agy` in the `PATH`.
- agy keeping its sign-in in its token file, `~/.gemini/antigravity-cli/antigravity-oauth-token`. Where a desktop
  keyring holds it instead, agy-switch cannot see it: see [Limitations](#limitations).
- A systemd user session for the background timers. Without one, everything else works: rotation then acts when
  `agy-switch watch` runs.
- tmux 3.0 or later, or outside tmux the agy-switch-remote service with systemd, only for the agy sessions that come
  along with a switch.

## Install

```bash
git clone https://github.com/Vecchete/agy-switch.git
cd agy-switch
./install.sh
```

It installs `~/.local/bin/agy-switch` (a link into `~/.local/share/agy-switch/`), the bash completion and two
systemd user timers, no system package, and needs no root. To update, pull and run it again: it copies only what
changed, and never touches your accounts. `./install.sh --check` lists what differs and changes nothing.

For the agy sessions outside tmux, `sudo ./install.sh --root` installs the agy-switch-remote service, root's: its
program in `/usr/local/libexec/agy-switch/`, its socket and its service in `/etc/systemd/system/`.
[SECURITY.md](SECURITY.md) says what it may do. `./install.sh` says when the service differs from the checkout, and
only `sudo ./install.sh --root` updates it. `sudo ./install.sh --remove-root` takes it out. `./install.sh --check-root`
needs no root and changes nothing: it exits 0 when the service is installed as the checkout has it and runs, 1 when
`--root` is due, and 3 where no systemd runs.

## Quick start

```bash
agy-switch                      # the sign-in agy has now is kept, as an account named after its e-mail
agy-switch login --name work    # sign in to another Google account: open the page, paste the code
agy-switch work                 # switch to it
agy-switch auto on              # move on by itself when an account has no room left
```

## Usage

| Command | What it does |
|---|---|
| `agy-switch` | the accounts, the one in use marked `*`, with what each has left |
| `agy-switch NAME`, `use NAME` | switch agy to NAME |
| `login [--name N] [--switch]` | sign in with Google, here: open the page it shows, paste the code |
| `login --renew NAME` | sign in again to an account whose sign-in ended |
| `add --method api-key [--name N]` | keep a Gemini API key, read from standard input |
| `add --method gateway-key --field base_url=URL` | keep a gateway key |
| `renew NAME` | give a key account its new key, from standard input |
| `rename NAME NEW`, `delete NAME` | rename, or forget an account here; nothing is revoked |
| `order NAME...`, `order --by-kind` | the order rotation follows |
| `auto on\|off`, `auto 5-hour on\|off` | rotation, and whether the 5-hour limit counts for it |
| `group`, `group use G`, `group move NAME G` | see [Groups](#groups) |
| `list --refresh` | read the limits now, no more often than once a minute |
| `watch` | one look of rotation, as its timer does; `--refused KIND` for programs, see [Rotation](#rotation) |

## What a switch changes

- A Google sign-in: agy's token file, written in place as agy writes it, its mode kept and a link followed.
- A key: a block of agy-switch's own in `~/.bashrc` and `~/.profile`, which exports `GEMINI_API_KEY`, and
  `GOOGLE_GEMINI_BASE_URL` for a gateway, the rest of each profile left byte for byte as it was; and
  `"modelProvider": "gemini"` in agy's `settings.json`, which agy needs to take a key. A switch back to a Google
  sign-in takes both away again. In the `proxy` group, `modelProvider` is left to whoever set up the gateway.

A key reaches agy through the environment, so new terminals take it at once, and an open one after
`source ~/.bashrc`.

## The sessions that run

agy reads its sign-in when a session starts and never looks at it again, so a session that runs keeps the account it
started with. In tmux, a switch to a Google sign-in brings it along: agy-switch ends it with Ctrl+D and starts agy in
the same pane, on the same conversation and with the same options.

It does so once the session waits for you with nothing typed and nothing running in its background. A switch by hand
waits an hour for that moment, and rotation looks again every 5 minutes.

A session that a usage limit stopped goes on with a message:

> Resume after the account change: this session's Google account reached its usage limit, and the last turn stopped
> before its end. Antigravity now runs on another account.
> Continue where you left off. Check what was already done before you repeat a step.

When no other account had room, nothing switches. With rotation on, the session then goes on in the same way once its
own account has room again for the models it uses, 3 times in 6 hours at most.

Outside tmux, in another terminal, over SSH or in an editor's terminal, only root can put a key in a terminal (Linux
6.2 and later). The agy-switch-remote service does it there, once `sudo ./install.sh --root` installed it, for a
session at a shell that a limit stopped. That session goes on in the same way, in an agy started again at its shell.
The service can't see the screen, so it waits until you pressed no key there for 30 seconds and no command of the
session runs. A draft stays as it is, and the session with it: the next try comes after your next key there.

These stay on the account they started with, and a switch says how many there are: a session outside tmux that no
limit stopped, or any there without the service, one of another program, and every session while a key is in use.
Restart them to move. In Yep Anywhere, dev-ai brings the sessions along.

`~/.agy-accounts/.sessions.log` says what was done.

## Groups

Every account is in one group, `own` unless you say otherwise. One group is active: agy uses an account of it, and
rotation moves only within it. `group use G` switches to group G; a group without an account is refused.

## Rotation

`agy-switch auto on` turns it on for the active group, and a timer looks every 5 minutes. When a family of models of
the account in use has no room left in its week, or in its 5 hours unless `auto 5-hour off`, agy moves to the first
account with room, in your order or by kind. It never leaves an account that has room.

An account has room while every family of models has it. Where none has, the sessions decide: agy moves to an account
where one that a limit stopped can go on. So with the week of Claude used up everywhere, a session on Gemini still
moves to the account that has Gemini left. It never moves to one where a session at work would stop.

A program that runs agy sees a refusal before the timer does. `agy-switch watch --refused limit` tells it at once,
with `--until` and the moment in seconds since the epoch when agy named one, `--refused budget` for credits or
`--refused sign-in`. The account in use then stays out of rotation until that moment, for 15 minutes or an hour
without one, and with rotation on agy moves right away.

An account whose sign-in ended counts as signed out, for an hour at a time, until it is signed in again. agy asks to
sign in when Google does not answer too, so agy-switch believes it only while it could read another Google account.

## Your data

Everything stays in `~/.agy-accounts` (`AGY_SWITCH_HOME`), readable by you alone: a file per account with its
sign-in or key, the groups and settings, the last limits read, and a home per account where its limits are read.
agy-switch talks to `generativelanguage.googleapis.com` to check a Gemini key you add and to your gateway; agy
itself talks to Google to read the limits.

## For programs

Every command takes `--json`: one JSON object on standard output. Exit status 0 done, 1 refused, 2 a wrong call,
75 busy. A sign-in for programs is `login start`, then `login state FLOW` until it asks for a code, `login input
FLOW` with the code on standard input, and `login state` until it ends. [docs/protocol.md](docs/protocol.md) has
the whole contract.

## Limitations

- Where a desktop keyring holds agy's sign-in instead of its token file, agy-switch does not see it.
- A key in the environment reaches only the shells started after the switch.
- A session outside tmux that no limit stopped keeps its account until it restarts, and so does every one there
  without the agy-switch-remote service. In tmux, one that shows a menu keeps it until the menu is closed.
- In tmux, what agy shows tells when a session waits, and outside it, agy's log tells what stopped one. An agy that
  says it in other words keeps its account too.
- The credit of a Gemini API key cannot be read.

## Compatibility

Tested with the real agy 1.5.32's first lines of `agy login --no-browser` on Ubuntu 24.04, and with the sessions of the
real agy 1.6.3, in tmux and outside it, against a stand-in for Google. The rest runs with a stand-in agy on Ubuntu
22.04, 24.04 and 26.04, and Debian 12 and 13.

The Google sign-in of `login`:

- From agy 1.5.28, which has `agy login --no-browser`, agy-switch runs that command in a home of its own, types the
  code and, when agy then asks which plan to use, chooses the account's own (Free, Google AI Pro, Google AI Ultra).
  It never chooses a Google Cloud project or a billing option: with none of the account's own offered, the sign-in
  ends and says so. The plan chosen is named when the account is kept.
- An agy before 1.5.28 has no such command: its first-run menu is driven as before.
- agy 1.5.32's `agy login` saves its sign-in as `antigravity-oauth-token-unified`, with an
  `antigravity-oauth-token-unified-session` beside it, in `~/.gemini/antigravity-cli`. Older agy wrote
  `antigravity-oauth-token`, which a newer agy leaves behind and no longer reads. agy-switch reads the unified file
  only while the companion exists, because the companion decides which file agy reads: with it agy opens the unified
  file, without it the old one, even with a unified file beside it. Then the old name, then
  `jetski-standalone-oauth-token` (read too, in `~/.gemini` and in `~/.gemini/antigravity-cli`, though agy 1.5.32 does
  not open it), whether the file nests the token under `token` or keeps it flat. The Google plan the sign-in names
  (`tier_display_name`) is the account's title.
- An account is written back under the name it came from (a jetski one under the old name), the unified file with its
  companion. agy-switch moves the pair together: agy's other sign-in files, the companion included, are moved aside as
  `<name>.agy-switch-away`, never deleted, so that agy reads the one just written.
- The first-run state agy writes after a sign-in, `~/.gemini/antigravity-cli/cache/onboarding.json`, is kept with the
  account. Putting the account in use writes it where agy has none, or sets true every flag the kept one has true and
  keeps the other keys, never turning a flag off, so that a headless agy does not show its first-run screens.
- When agy says it signed in but saves its sign-in under a name agy-switch does not know, the sign-in fails and the
  flow keeps agy's home as `kept-home` in its folder, for a look: its file names and sizes are in the detail.

## Uninstall

```bash
./install.sh --remove
```

The accounts stay in `~/.agy-accounts`. Remove that folder too to forget them. If you installed the agy-switch-remote
service, `sudo ./install.sh --remove-root` takes it out.

## Tests

The suites run in throwaway containers, never on your machine: `tests/run.sh` or `tests/run.sh 24.04`. The suite of
the agy-switch-remote service runs a second time there, as root with the capabilities that service has.
`tests/run-mutants.sh` breaks one guard at a time and checks that a test catches each.

## License

MIT, see [LICENSE](LICENSE).
