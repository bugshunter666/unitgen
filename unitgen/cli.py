"""Command line entry point for unitgen."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from typing import List, Optional

from . import __version__
from .units import (
    ScheduleError,
    UnitSpec,
    cron_to_calendar,
    install_commands,
    parse_command,
    service_text,
    timer_text,
    write_units,
)

EXIT_OK = 0
EXIT_INVALID = 1
EXIT_USAGE = 3


class Parser(argparse.ArgumentParser):
    """Usage errors exit 3, not argparse's default 2, so each code means one thing."""

    def error(self, message):
        self.print_usage(sys.stderr)
        print(f"{self.prog}: {message}", file=sys.stderr)
        raise SystemExit(EXIT_USAGE)


def validate_units(paths: List[str]) -> tuple:
    """Run systemd-analyze verify. Returns (state, output)."""
    tool = shutil.which("systemd-analyze")
    if not tool:
        return ("unavailable", "systemd-analyze is not installed on this machine")
    try:
        proc = subprocess.run(
            [tool, "verify", *paths], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return ("unavailable", f"systemd-analyze could not run: {exc}")
    return ("passed" if proc.returncode == 0 else "failed", (proc.stdout or "").strip())


def _read(path: str) -> str:
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def render(spec: UnitSpec, state: str, detail: str, units: List[str], target: str) -> str:
    out = [f"unitgen {__version__}"]
    out.append(f"  {spec.name}" + (f"  schedule {spec.on_calendar}" if spec.on_calendar else ""))
    out.append("")
    if state == "failed":
        out.append("VALIDATION FAILED, nothing printed")
        out.append("  systemd-analyze verify rejected these units:")
        for line in detail.splitlines():
            out.append(f"    {line}")
        out.append("")
        out.append("  Fix the values and run it again. The generated files are not shown because "
                   "they are not valid.")
        return "\n".join(out)
    if state == "unavailable":
        out.append("NOT VALIDATED")
        out.append(f"  {detail}.")
        out.append("  The units below were generated but not checked. Read them before installing.")
        out.append("")
    else:
        out.append("VALIDATED")
        out.append("  systemd-analyze verify accepted both units.")
        out.append("")

    for path in units:
        name = os.path.basename(path)
        out.append(f"=== {name} ===")
        out.append(_read(path).rstrip())
        out.append("")
    out.append("INSTALL")
    for i, command in enumerate(install_commands(spec, target), start=1):
        out.append(f"  {i}. {command}")
    return "\n".join(out)


def main(argv: Optional[List[str]] = None) -> int:
    p = Parser(
        prog="unitgen",
        description="Generate a systemd service and timer, validate them, then print them.",
        epilog="Examples:\n"
               "  unitgen --name backup --user root --daily 02:30 -- /usr/bin/restic backup /srv\n"
               "  unitgen --name poller --from-cron '*/5 * * * *' -- /usr/bin/python3 /opt/poll.py\n"
               "  unitgen --name migrate --no-timer --workdir /srv/app -- /srv/app/migrate.sh",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--name", required=True, help="unit name, for example backup")
    p.add_argument("--exec", dest="exec_text", default=None,
                   help="command to run, as one string (or put it after --)")
    p.add_argument("--description", default="", help="Description= line for the unit")
    p.add_argument("--user", default=None, help="run as this user")
    p.add_argument("--group", default=None, help="run as this group")
    p.add_argument("--workdir", default=None, help="WorkingDirectory= (absolute path)")
    p.add_argument("--env", action="append", default=[], metavar="KEY=VALUE",
                   help="Environment= entry (repeatable)")
    p.add_argument("--on-calendar", default=None, metavar="EXPR",
                   help="systemd OnCalendar expression, for example 'Mon *-*-* 03:00:00'")
    p.add_argument("--from-cron", default=None, metavar="CRON",
                   help="five field cron expression, converted to OnCalendar")
    p.add_argument("--daily", default=None, metavar="HH:MM", help="shortcut for a daily timer")
    p.add_argument("--no-timer", action="store_true", help="write only the service")
    p.add_argument("--out", default=None, metavar="DIR", help="write the files here after validation")
    p.add_argument("--json", action="store_true", help="machine readable output")
    p.add_argument("--version", action="version", version=f"unitgen {__version__}")
    p.add_argument("command", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    args = p.parse_args(argv)

    command_text = args.exec_text
    if args.command:
        rest = [c for c in args.command if c != "--"]
        if rest:
            command_text = " ".join(rest)
    if not command_text:
        print("unitgen: no command given. Use --exec 'command args' or put the command after --",
              file=sys.stderr)
        return EXIT_USAGE

    schedules = [x for x in (args.on_calendar, args.from_cron, args.daily) if x]
    if len(schedules) > 1:
        print("unitgen: give only one of --on-calendar, --from-cron or --daily", file=sys.stderr)
        return EXIT_USAGE
    if args.no_timer and schedules:
        print("unitgen: --no-timer cannot be combined with a schedule", file=sys.stderr)
        return EXIT_USAGE

    on_calendar = None
    if args.from_cron:
        try:
            on_calendar = cron_to_calendar(args.from_cron)
        except ScheduleError as exc:
            print(f"unitgen: {exc}", file=sys.stderr)
            return EXIT_USAGE
    elif args.daily:
        if ":" not in args.daily:
            print("unitgen: --daily needs HH:MM, for example 02:30", file=sys.stderr)
            return EXIT_USAGE
        hour, _, minute = args.daily.partition(":")
        if not (hour.isdigit() and minute.isdigit()):
            print("unitgen: --daily needs HH:MM in 24 hour form", file=sys.stderr)
            return EXIT_USAGE
        on_calendar = f"*-*-* {int(hour):02d}:{int(minute):02d}:00"
    elif args.on_calendar:
        on_calendar = args.on_calendar

    try:
        spec = UnitSpec(
            name=args.name,
            command=parse_command(command_text),
            description=args.description,
            user=args.user,
            group=args.group,
            workdir=args.workdir,
            environment=args.env,
            on_calendar=on_calendar,
        )
        spec.validate()
        service_text(spec)
        if spec.on_calendar:
            timer_text(spec)
    except (ValueError, ScheduleError) as exc:
        print(f"unitgen: {exc}", file=sys.stderr)
        return EXIT_USAGE

    with tempfile.TemporaryDirectory(prefix="unitgen-") as tmp:
        paths = write_units(spec, tmp)
        state, detail = validate_units(paths)
        if args.out and state != "failed":
            paths = write_units(spec, args.out)
        payload = {
            "tool": "unitgen",
            "version": __version__,
            "name": spec.name,
            "schedule": spec.on_calendar,
            "validation": state,
            "validation_detail": detail,
            "units": {os.path.basename(p): _read(p) for p in paths},
            "install": install_commands(spec),
            "files": paths if args.out and state != "failed" else [],
        }
        if args.json:
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            print(render(spec, state, detail, paths, "/etc/systemd/system"))

    if state == "failed":
        return EXIT_INVALID
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
