"""Build systemd unit and timer text from a command and a schedule."""

from __future__ import annotations

import os
import shlex
from dataclasses import dataclass, field
from typing import List, Optional, Tuple


class ScheduleError(ValueError):
    """The schedule cannot be expressed as a systemd calendar expression."""


DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _expand_field(field_text: str, low: int, high: int) -> Tuple[str, bool]:
    """Turn one cron field into a systemd component.

    Returns (component, is_wildcard). Raises ScheduleError when the field uses
    something systemd cannot express (names, step ranges, odd syntax).
    """
    field_text = field_text.strip()
    if field_text in ("*", "?"):
        return ("*", True)
    if field_text.startswith("*/"):
        step = field_text[2:]
        if not step.isdigit() or int(step) < 1:
            raise ScheduleError(f"cannot read the step in {field_text!r}")
        return (f"0/{int(step)}", False)
    values = []
    for part in field_text.split(","):
        part = part.strip()
        if not part:
            raise ScheduleError(f"empty value in {field_text!r}")
        if "-" in part:
            start, _, end = part.partition("-")
            if not (start.isdigit() and end.isdigit()):
                raise ScheduleError(f"cannot read the range {part!r}")
            if int(start) > int(end):
                raise ScheduleError(f"range {part!r} runs backwards")
            values.append(f"{int(start):02d}..{int(end):02d}")
        elif part.isdigit():
            values.append(f"{int(part):02d}")
        else:
            raise ScheduleError(
                f"cannot express {part!r} in a systemd calendar; use numbers, ranges, "
                "lists or */N, or write OnCalendar yourself"
            )
    for value in values:
        number = value.split("..")[0]
        if not low <= int(number) <= high:
            raise ScheduleError(f"{number} is outside {low}-{high}")
    return (",".join(values), False)


def cron_to_calendar(expression: str) -> str:
    """Convert a five field cron expression to a systemd OnCalendar value."""
    parts = expression.split()
    if len(parts) != 5:
        raise ScheduleError("a cron expression needs five fields: minute hour day month weekday")
    minute, hour, day, month, weekday = parts

    if weekday != "*":
        # systemd puts the weekday in front: Mon *-*-* 09:00:00
        if weekday.isdigit():
            number = int(weekday) % 7
            day_name = DAYS[number - 1] if number else "Sun"
        elif weekday in ("1-5",):
            day_name = "Mon..Fri"
        elif weekday in ("0,6", "6,0", "0,7", "7,0"):
            day_name = "Sat,Sun"
        else:
            raise ScheduleError(
                f"cannot express weekday {weekday!r}; use 0-6, 1-5 or 0,6"
            )
    else:
        day_name = ""

    if day != "*" and weekday != "*":
        raise ScheduleError(
            "cron runs a job when either day-of-month or day-of-week matches; systemd "
            "requires both, so this expression has no exact equivalent. Write OnCalendar yourself."
        )

    minute_part, minute_wild = _expand_field(minute, 0, 59)
    hour_part, hour_wild = _expand_field(hour, 0, 23)
    day_part, _ = _expand_field(day, 1, 31)
    month_part, _ = _expand_field(month, 1, 12)

    date = f"*-{month_part}-{day_part}"
    if minute_wild and hour_wild:
        clock = "*:*:00"
    elif hour_wild:
        clock = f"*:{minute_part}:00"
    elif minute_wild:
        clock = f"{hour_part}:*:00"
    else:
        clock = f"{hour_part}:{minute_part}:00"

    return f"{day_name} {date} {clock}".strip()


@dataclass
class UnitSpec:
    name: str
    command: List[str]
    description: str = ""
    user: Optional[str] = None
    group: Optional[str] = None
    workdir: Optional[str] = None
    environment: List[str] = field(default_factory=list)
    on_calendar: Optional[str] = None
    persistent: bool = True
    randomized_delay: Optional[int] = None

    def validate(self) -> None:
        if not self.name:
            raise ValueError("a name is required")
        if not all(c.isalnum() or c in "-_." for c in self.name):
            raise ValueError("the name may only contain letters, digits, dash, underscore and dot")
        if not self.command:
            raise ValueError("a command is required")
        if self.workdir and not self.workdir.startswith("/"):
            raise ValueError("the working directory must be an absolute path")

    @property
    def service_name(self) -> str:
        return f"{self.name}.service"

    @property
    def timer_name(self) -> str:
        return f"{self.name}.timer"


def escape_exec_arg(arg: str) -> str:
    """Quote one argument for ExecStart."""
    if arg == "" or any(ch in arg for ch in ' \t"\''):
        return '"' + arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'
    return arg.replace("%", "%%")


def escape_env_assignment(item: str) -> str:
    """Quote one Environment= assignment for systemd.

    systemd splits Environment= on whitespace and expands % specifiers inside the
    value, so a value with a space needs double quotes and every literal percent
    has to be doubled. Without this, --env 'MSG=hello world' set MSG to "hello"
    and --env 'PCT=100%' was rejected as a bad specifier, while systemd-analyze
    verify still called the unit valid.
    """
    key, sep, value = item.partition("=")
    if not sep or not key:
        raise ValueError(f"environment entries need KEY=VALUE, got {item!r}")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    if any(ch in value for ch in ' \t"\\'):
        escaped = f'"{escaped}"'
    return f"{key}={escaped}"


def escape_setting_value(value: str) -> str:
    """Double the percent signs in a plain setting value so systemd keeps them."""
    return value.replace("%", "%%")


def service_text(spec: UnitSpec) -> str:
    spec.validate()
    description = escape_setting_value(spec.description or f"Run {spec.name}")
    lines = [
        "[Unit]",
        f"Description={description}",
        "After=network-online.target",
        "Wants=network-online.target",
        "",
        "[Service]",
        "Type=oneshot",
    ]
    if spec.user:
        lines.append(f"User={spec.user}")
    if spec.group:
        lines.append(f"Group={spec.group}")
    if spec.workdir:
        lines.append(f"WorkingDirectory={escape_setting_value(spec.workdir)}")
    for item in spec.environment:
        lines.append(f"Environment={escape_env_assignment(item)}")
    lines.append("ExecStart=" + " ".join(escape_exec_arg(a) for a in spec.command))
    lines.append("StandardOutput=journal")
    lines.append("StandardError=journal")
    if spec.on_calendar:
        lines.append("")
        lines.append("[Install]")
        lines.append("WantedBy=multi-user.target")
    else:
        lines.append("")
        lines.append("[Install]")
        lines.append("WantedBy=multi-user.target")
    return "\n".join(lines) + "\n"


def timer_text(spec: UnitSpec) -> str:
    if not spec.on_calendar:
        raise ValueError("a timer needs a schedule")
    description = spec.description or f"Schedule for {spec.name}"
    lines = [
        "[Unit]",
        f"Description={description}",
        "",
        "[Timer]",
        f"Unit={spec.service_name}",
        f"OnCalendar={spec.on_calendar}",
    ]
    if spec.persistent:
        lines.append("Persistent=true")
    if spec.randomized_delay:
        lines.append(f"RandomizedDelaySec={spec.randomized_delay}")
    lines.append("")
    lines.append("[Install]")
    lines.append("WantedBy=timers.target")
    return "\n".join(lines) + "\n"


def write_units(spec: UnitSpec, directory: str) -> List[str]:
    os.makedirs(directory, exist_ok=True)
    paths = []
    service_path = os.path.join(directory, spec.service_name)
    with open(service_path, "w", encoding="utf-8") as fh:
        fh.write(service_text(spec))
    paths.append(service_path)
    if spec.on_calendar:
        timer_path = os.path.join(directory, spec.timer_name)
        with open(timer_path, "w", encoding="utf-8") as fh:
            fh.write(timer_text(spec))
        paths.append(timer_path)
    return paths


def install_commands(spec: UnitSpec, target_dir: str = "/etc/systemd/system") -> List[str]:
    commands = [
        f"sudo cp {spec.service_name}" + (f" {spec.timer_name}" if spec.on_calendar else "")
        + f" {target_dir}/",
        "sudo systemctl daemon-reload",
    ]
    if spec.on_calendar:
        commands.append(f"sudo systemctl enable --now {spec.timer_name}")
        commands.append(f"systemctl list-timers {spec.timer_name}")
    else:
        commands.append(f"sudo systemctl enable --now {spec.service_name}")
    return commands


def parse_command(text: str) -> List[str]:
    return shlex.split(text)
