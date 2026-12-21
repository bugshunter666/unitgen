# unitgen

[![test](https://github.com/bugshunter666/unitgen/actions/workflows/test.yml/badge.svg)](https://github.com/bugshunter666/unitgen/actions/workflows/test.yml)

Generate a systemd service and timer for a command, validate them, then print them.

If you were searching for it: **how do I create a systemd service and timer for my script**.

```
pipx install git+https://github.com/bugshunter666/unitgen
```

There is no PyPI package. The repository and its release are the only source; the name is
unclaimed on PyPI, not ours.

```
unitgen 0.1.2
  backup  schedule *-*-* 02:30:00

VALIDATED
  systemd-analyze verify accepted both units.

=== backup.service ===
[Unit]
Description=Run backup
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=root
WorkingDirectory=/srv
ExecStart=/tmp/backup.sh
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target

=== backup.timer ===
[Unit]
Description=Schedule for backup

[Timer]
Unit=backup.service
OnCalendar=*-*-* 02:30:00
Persistent=true

[Install]
WantedBy=timers.target

INSTALL
  1. sudo cp backup.service backup.timer /etc/systemd/system/
  2. sudo systemctl daemon-reload
  3. sudo systemctl enable --now backup.timer
  4. systemctl list-timers backup.timer
```

_Captured from `unitgen --name backup --user root --workdir /srv --daily 02:30 -- /tmp/backup.sh` on a machine with `systemd-analyze` installed._


## Why this exists

Every systemd unit is written by copying someone else's and changing the paths, and the
mistakes are quiet: `Type=oneshot` missing on a job that exits, `Persistent=true` missing so a
missed run never happens, output going nowhere, a relative `WorkingDirectory`. The top systemd
question on Stack Overflow is about redirecting a service's output, which is a symptom of
writing the file by hand.

`unitgen` writes the file, checks it with `systemd-analyze verify`, and only then prints it.
If the check fails, it prints the verifier's complaint and nothing else. If `systemd-analyze`
is not on the machine, it says **NOT VALIDATED** at the top and tells you to read the file
before installing, rather than pretending the check happened.

## Use it

```
unitgen --name backup --user root --workdir /srv --daily 02:30 -- /usr/bin/restic backup /srv
unitgen --name poller --from-cron '*/5 * * * *' -- /usr/bin/python3 /opt/poll.py
unitgen --name migrate --no-timer --workdir /srv/app --env MODE=prod -- /srv/app/migrate.sh
unitgen --name report --on-calendar 'Mon *-*-* 03:00:00' --exec '/opt/report.sh --week'
```

Options: `--description`, `--user`, `--group`, `--workdir`, `--env KEY=VALUE` (repeatable; a value
with a space is quoted for you and a literal `%` is doubled, because systemd expands both),
`--daily HH:MM`, `--from-cron`, `--on-calendar`, `--no-timer`, `--out DIR` (keep the files),
`--json`.

Exit codes: `0` generated and validated, `1` generated but `systemd-analyze verify` rejected
it, `3` the input cannot be turned into a unit.

Code 2 is not used by this tool. A usage error exits 3, because the parser's default of 2 would otherwise be indistinguishable from a real result.

## Cron conversion

`--from-cron` accepts what maps cleanly:

| cron | OnCalendar |
|---|---|
| `* * * * *` | `*-*-* *:*:00` |
| `*/5 * * * *` | `*-*-* *:0/5:00` |
| `30 2 * * *` | `*-*-* 02:30:00` |
| `0,30 * * * *` | `*-*-* *:00,30:00` |
| `0 3 * * 1` | `Mon *-*-* 03:00:00` |
| `0 9 * * 1-5` | `Mon..Fri *-*-* 09:00:00` |

It refuses rather than guesses when the cron expression has no exact systemd equivalent:
day-of-month together with day-of-week (cron ORs them, systemd ANDs them), weekday names, and
step ranges. The error names the field and tells you to write `OnCalendar` yourself.

## Limits, honestly

- Validation is `systemd-analyze verify`. That checks the unit's syntax and references, not
  whether your command works. If the binary path is wrong but exists, it passes.
- No hardening options yet (`ProtectSystem`, `PrivateTmp`, `NoNewPrivileges` and friends). If
  you need them, add them to the generated file.
- It writes system units by default. For user units, generate with `--user` omitted, install
  under `~/.config/systemd/user/`, and use `systemctl --user`.
- The cron converter covers the common forms listed above and refuses the rest. That is
  deliberate: a silently wrong schedule is worse than an error.
- Nothing is installed. The tool prints the commands and, with `--out`, writes the files.

## Development

```
git clone https://github.com/bugshunter666/unitgen
cd unitgen
python3 -m unittest discover -s tests
```

The tests need `systemd-analyze` for the validation path and skip the check cleanly when it is
missing. They do not need root and never install anything.

## License

MIT
