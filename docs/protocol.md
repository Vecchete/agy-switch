# The switch protocol, version 1

How another program drives agy-switch without a terminal. The same contract is spoken by the other switches
of this family, each for its own AI tool, so a program can show and switch the accounts of all of them alike.

## Principles

1. The commands people type stay as they are. The protocol is the same verbs with `--json`, plus `protocol`,
   `group`, `add` by method and the `login` steps.
2. With `--json`, standard output carries exactly one JSON object. No prompt, no colour, no wait for a terminal.
3. A secret (a key, a token) comes on standard input, one line. Never on the command line, never printed: a key
   shows as its start, `…` and its last 4 characters.
4. The switch owns its store and its locks. A caller never reads or writes the store's files.
5. Every write to the AI tool's files keeps their mode, owner and group, follows a symbolic link to the file it
   names, and writes aside then renames.
6. Times are seconds since the epoch, UTC. Percentages are 0 to 100.
7. A command that changes nothing says `"changed": false` and exits 0, so a caller may repeat any call but `add`
   (`exists`) and `login start` (`in-progress`).

## Envelope and exit status

```json
{"protocol": 1, "ok": true, "changed": true, "message": "agy uses work from its next session.", "notes": []}
{"protocol": 1, "ok": false, "error": {"code": "not-found", "message": "No account named work."}}
```

| Exit | `ok` | When |
|---|---|---|
| 0 | true | done, or nothing to do |
| 1 | false | refused: `error.code` says why, `error.message` says it to a person |
| 2 | false | a wrong call, `error.code` `usage` |
| 75 | false | busy, `error.code` `busy`: another run or the AI tool holds a lock; try again |

| `error.code` | Means |
|---|---|
| `usage` | the call itself is wrong |
| `busy` | a lock is held |
| `not-found` | no such account, group, method or sign-in |
| `exists` | that name, or that same credential, is kept already; `error.account` names the account that keeps it |
| `invalid` | a secret or a field does not look right |
| `refused` | the vendor or the gateway refused it |
| `not-installed` | the AI tool is not installed |
| `unwritable` | a file of the AI tool cannot be written as it must be; nothing changed |
| `in-progress` | a sign-in is under way already |
| `expired` | the sign-in took too long |
| `active` | the account is the one in use: switch away first |
| `empty` | the group has no account |
| `signed-out` | the account's sign-in ended: `login start --renew ID` first |
| `unsupported` | the switch does not do that here |
| `internal` | anything else |

## Commands

| Command | Reads stdin | Answers |
|---|---|---|
| `protocol --json` | no | versions, the tool, capabilities, kinds and methods |
| `list --json [--group G \| --all-groups] [--refresh]` | no | the groups and the accounts |
| `use ID --json` | no | the switch |
| `add --method M [--name N] [--group G] [--field K=V]... [--switch] --json` | the secret | `account`: the id added |
| `renew ID --json` | the new secret | a key account given its new key |
| `login start [--method M] [--name N] [--group G] [--switch] --json` | no | `flow`: a sign-in under way |
| `login start --renew ID --json` | no | a sign-in again to that account |
| `login state FLOW --json`, `login cancel FLOW --json` | no | `flow` |
| `delete ID --json` | no | forgotten here; never revoked at the vendor |
| `rename ID NEW --json` | no | renamed |
| `order [--group G] [ID...] --json`, `order --by-kind [KIND...] --json` | no | the group's order |
| `auto [on \| off] [--group G] --json`, `auto 5-hour [on \| off] [--group G] --json` | no | rotation, the 5-hour limit |
| `group --json`, `group use G --json`, `group move ID G --json` | no | the groups |
| `refresh --json` | no | renews the sign-ins that need it |
| `watch [--refused limit \| budget \| sign-in [--until T]] --json` | no | one look of rotation, told what the account in use just refused a session and until when (capability `refused`) |

`ID` is an account's `id`, stable across renames; its `name` is accepted too while it is unique. `G` defaults to
the active group.

## `protocol`

`versions` lists every protocol version spoken. `tool` is `{"name", "version", "commit", "harness"}`, where
`commit` is the commit the install came from (`-dirty` when its checkout had changes). `capabilities` says what it
does. `kinds[]` are `{"id", "label"}`. `methods[]` are `{"id", "kind", "label", "hint", "flow", "groups",
"fields"}`: `flow` is `secret` (`add` with stdin), `device` (`login`, a code to enter on the vendor's page) or
`code` (`login`, a link to open, then a code to paste with `login input`); `groups` are those the method may add
to; `fields[]` are what `add` asks, `secret` on stdin and the others as `--field id=value`.

## `list`

```json
{"protocol": 1, "ok": true, "changed": false, "group": "own", "read_at": 1797000000,
 "groups": [{"name": "own", "active": true, "auto": true, "five_hour": true, "order": "kind", "accounts": 2}],
 "active": "5f2a9c1e0b7d4e33", "held": null,
 "accounts": [{"id": "5f2a9c1e0b7d4e33", "name": "work", "group": "own", "kind": "login", "position": 1,
   "title": "Google account", "detail": "me@example.com", "logo": "gemini", "active": true, "held": false,
   "room": true, "state": "ok", "until": null, "words": null,
   "limits": [{"id": "gemini-5h", "label": "Gemini · 5-hour limit", "used": 31.0, "resets_at": 1797010000},
              {"id": "gemini-weekly", "label": "Gemini · Weekly limit", "used": 64.5, "resets_at": 1797300000}],
   "budget": null, "reading": {"at": 1796999900, "source": "agy", "error": null},
   "facts": [{"label": "Added", "at": 1790000000}], "removable": false, "renamable": true}],
 "notes": []}
```

| Field | Meaning |
|---|---|
| `groups[]` | every group: `auto` rotation on, `five_hour` counted, `order` `own` (the person's) or `kind` |
| `active` | the account the AI tool uses now |
| `held` | an account a switch by hand holds while rotation is on |
| `accounts[].room` | it could take requests now |
| `accounts[].state` | `ok`, `no-room`, `refused`, `signed-out`, `token-refused`, `unreadable`, `unknown` |
| `accounts[].until` | when `state` ends, when known |
| `accounts[].words` | the switch's own short words for the state |
| `accounts[].limits[]` | each limit, its share used and its reset |
| `accounts[].budget` | a key's spend, its budget (null: none), its currency and reset |
| `accounts[].facts[]` | details: `value` text or `at` a moment |
| `--refresh` | reads the vendor now, never more often than the switch's own rule |

## Sign-ins

`login start` answers at once with a `flow`; a worker of the switch signs in, in a folder of its own, so the login
in use is never touched. The caller polls `login state FLOW`:

| `flow.state` | The caller shows | Next |
|---|---|---|
| `starting`, `working` | a spinner | `login state` again |
| `device-code` | `url` and `code`, to enter on the vendor's page | `login state` until it ends |
| `enter-code` | `url` to open, a field for the code | `login input FLOW` with the code on stdin |
| `done` | the account added (`account`) | |
| `failed` | `words` | another `login start` |
| `cancelled`, `expired` | that it ended | |

One sign-in at a time; each ends after 15 minutes.

## Groups

An account is in one group; one group is active. `group use G` switches to G: its first account with room when
rotation is on there, else the account it used last, else its first. An empty group is refused (`empty`). A
`use` of an account of another group makes that group active. A credential found in the AI tool's files that no
account keeps is kept as a new account of the active group.

## What agy-switch owns

| Account | It writes | It leaves alone |
|---|---|---|
| a Google sign-in | agy's token file | everything else |
| a key | its own block in `~/.bashrc` and `~/.profile`; `modelProvider` in `settings.json`, but in the `proxy` group | the rest of the profiles and of `settings.json` |

## Versioning

New optional fields may appear in version 1; a caller ignores what it does not know. A field removed or changed
in meaning makes version 2, and a switch keeps answering version 1 for a year after it speaks 2.
