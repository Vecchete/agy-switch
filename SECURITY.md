# Security policy

agy-switch moves sign-ins. It keeps the Google sign-in of every account and the keys you give it, and its optional
service of root puts keys in a terminal. A flaw in it can expose an account or a terminal, so please report one
privately.

## Reporting a vulnerability

Use the private vulnerability reporting of GitHub, on the security advisories page of the repository. Please don't
open a public issue for it.

Say what an attacker can do, how to reproduce it, and what you tested it on: the commit of agy-switch and the output
of `agy --version`. Never send a real token or key. A made up one shows the problem as well.

## Supported versions

Only the latest commit of `main` gets fixes. There are no releases yet.

## The agy-switch-remote service

An agy session outside tmux keeps the account it started on until it ends, and bringing it back takes keys in its
terminal. Since Linux 6.2, only `CAP_SYS_ADMIN` can put a key in a terminal (TIOCSTI) when `dev.tty.legacy_tiocsti`
is 0. So `sudo ./install.sh --root` installs a small service of root for it, and `sudo ./install.sh --remove-root`
takes it out.

| File | What it is |
|---|---|
| `/usr/local/libexec/agy-switch/remote-keys.py` | its program, a copy of `share/root/remote-keys.py` |
| `/etc/systemd/system/agy-switch-remote.socket` | the socket `/run/agy-switch-remote.sock`, open to every user |
| `/etc/systemd/system/agy-switch-remote@.service` | what systemd starts as root for each connection |

Nothing of it runs between requests. systemd starts the program for each connection, with the connection as its
standard input and output, and it ends once it answered, after 60 seconds at most.

### What it does

A request names one agy session: its pid, when it started, the conversation it holds, which of two messages it goes
on with, and the name its shell finds agy by. The service presses Ctrl+E, Ctrl+D and a second later Ctrl+D again in
the session's terminal, which ends agy at its empty prompt. Once agy ended and its shell waits for a command again,
it types there Ctrl+U, then `agy` with the options that session ran with, its conversation and the message, and
Enter. It goes to the folder of the session first when that is not the shell's. The messages are those of
[The sessions that run](README.md#the-sessions-that-run), written in the program. It types nothing else, and writes
no file but a mark of each session it pressed a key in.

### What it checks first

It does that only when all of these hold:

- the process runs as the user who asks, read from the socket, is called `agy` and started when the request says, so
  a pid used again is never taken for it,
- it holds the lock of that conversation, a file of that user,
- the name to type is `agy`, or the program that process runs, never another one,
- its controlling terminal is a pseudo-terminal of that user, where it is the foreground, in raw mode, as agy keeps
  it while it reads keys. The service opens the terminal the session holds, not one by its number, since a container
  has pseudo-terminals of its own under the same numbers,
- every process on that terminal runs as that user, so no program of another user, a root shell the session runs
  under for one, ever reads a key it puts there,
- the session of that terminal is the one of a shell of that user, which runs agy as a job of its own and takes the
  terminal back once agy ended: `bash`, `zsh`, `fish`, `sh`, `dash`, `ash`, `ksh`, `mksh`, `tcsh`, `csh` or `yash`,
- that shell reads the line as it is meant: no control character in it, 4000 bytes at most, and in `fish`, `tcsh` and
  `csh`, which read them in their own way, no other folder and no `\` or `!` in an option,
- it didn't do the same for that process in the last 20 seconds.

The options come from the command line of the process itself, never from the request. Ctrl+D goes only while all of
that holds, and the second one only while agy still reads keys there, so an agy that ends on the first one leaves its
shell alone. Each key of the line goes only while the shell is still the foreground. When agy didn't end within 15
seconds, the service answers `later` and presses nothing more. When the shell didn't wait for a command again within
5 seconds, steadily for 0.3 seconds, it types nothing and answers `ended`.

### What it can't see

It reads no screen. So agy-switch asks only for a session that a limit stopped, by the log of that session, once
nobody pressed a key in its terminal for 30 seconds and no command of it runs. Over a draft, Ctrl+E takes the cursor
to its end, where Ctrl+D deletes nothing, and agy stays. agy-switch asks again only once a key was pressed there.

### How systemd runs it

It has no capability but `CAP_SYS_ADMIN`, to put a key in a terminal, `CAP_DAC_OVERRIDE`, to open the terminal of
another user, and `CAP_SYS_PTRACE`, to read which files a process of another user holds. It gets no new privileges,
pseudo-terminals as its only devices, a read-only system, no home folders, a `/tmp` of its own, no network, Unix
sockets only, and the system calls of a service. Every request goes to the journal, with what it did or why it
refused: `journalctl -u 'agy-switch-remote@*'`.
