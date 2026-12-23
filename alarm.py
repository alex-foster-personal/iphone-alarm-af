#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["typer>=0.16", "httpx>=0.27", "rich>=13"]
# ///
"""Set an iPhone alert from the command line.

Backends: reminders (macOS Reminders), pushcut (scheduled notification),
pushcut-alarm (a Shortcut on a Pushcut Automation Server creates a Clock alarm).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from urllib.parse import quote

import httpx
import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

PUSHCUT_API_BASE = "https://api.pushcut.io"

console = Console()
# Rich tracebacks can print local variables, which would include the secret.
app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    pretty_exceptions_enable=False,
    help=__doc__,
)


class Backend(str, Enum):
    reminders = "reminders"
    pushcut = "pushcut"
    pushcut_alarm = "pushcut-alarm"


@dataclass(frozen=True)
class Alert:
    when: datetime
    label: str
    note: str = ""


@dataclass(frozen=True)
class Target:
    """Where an alert goes."""

    backend: Backend
    reminders_list: str
    notification: str
    shortcut: str
    sound: str


BACKEND = typer.Option(Backend.reminders, "--backend", "-b")
LEAD = typer.Option("5m", "--lead", "-l", help="Alert this long before the event.")
SOUND = typer.Option("loud", "--sound", help="Pushcut sound name.")
LIST = typer.Option("Reminders", "--list", help="Reminders list to add to.")
NOTIFICATION = typer.Option(
    "Alarm", "--notification", envvar="PUSHCUT_NOTIFICATION", help="Pushcut notification name."
)
SHORTCUT = typer.Option(
    "Create Alarm", "--shortcut", envvar="PUSHCUT_SHORTCUT", help="Shortcut that creates the alarm."
)


# ----------------------------------------------------------------------------- time
def _parse_duration(text: str) -> timedelta:
    """'5m', '1h 5m 10s', '90s' or '90' (minutes) -> timedelta."""
    units = {"h": 3600, "m": 60, "s": 1}
    total, num = 0, ""
    matched = False
    for ch in text.replace(" ", ""):
        if ch in "0123456789":
            num += ch
        elif ch in units and num:
            total += int(num) * units[ch]
            num, matched = "", True
        else:
            raise typer.BadParameter(f"bad duration: {text!r} (use forms like '5m', '1h 30m')")
    if num:  # trailing bare number = minutes
        total += int(num) * 60
        matched = True
    if not matched:
        raise typer.BadParameter(f"bad duration: {text!r}")
    if total > 366 * 86400:  # larger values overflow date arithmetic
        raise typer.BadParameter(f"duration too long: {text!r} (the limit is 366 days)")
    return timedelta(seconds=total)


def _parse_when(text: str, now: datetime | None = None) -> datetime:
    """'14:55', '2:55pm', '2027-01-15 14:55' or 'in 30m' -> local datetime."""
    now = now or datetime.now()
    stripped = text.strip().lower()
    if stripped.startswith("in "):
        return now + _parse_duration(stripped[3:])
    try:
        return datetime.strptime(stripped, "%Y-%m-%d %H:%M")
    except ValueError:
        pass
    for fmt in ("%H:%M", "%I:%M%p", "%I%p"):
        try:
            clock = datetime.strptime(stripped.replace(" ", ""), fmt)
        except ValueError:
            continue
        parsed = now.replace(hour=clock.hour, minute=clock.minute, second=0, microsecond=0)
        # A time of day that already passed means tomorrow.
        return parsed if parsed > now else parsed + timedelta(days=1)
    raise typer.BadParameter(
        f"could not parse time: {text!r} (use '14:55', '2:55pm', 'YYYY-MM-DD HH:MM' or 'in 30m')"
    )


# ----------------------------------------------------------------------------- reminders
# Values reach AppleScript as arguments, never as script text. Dates are built from
# numbers so that the result does not depend on the system locale. The day is set to 1
# first so that changing the month cannot overflow into the next one.
_APPLESCRIPT_DATES = """
on makeDate(y, m, d, h, mi)
    set theDate to current date
    set day of theDate to 1
    set year of theDate to (y as integer)
    set month of theDate to (m as integer)
    set day of theDate to (d as integer)
    set hours of theDate to (h as integer)
    set minutes of theDate to (mi as integer)
    set seconds of theDate to 0
    return theDate
end makeDate

on stamp(theDate)
    return ((year of theDate) as text) & "-" & ((month of theDate) as integer) & "-" & (day of theDate) & " " & (hours of theDate) & ":" & (minutes of theDate)
end stamp
"""

_APPLESCRIPT_CREATE = """
on run argv
    set {listName, theName, theBody, y, m, d, h, mi} to argv
    set dueDate to makeDate(y, m, d, h, mi)
    tell application "Reminders"
        set r to make new reminder at end of list listName with properties {name:theName, body:theBody, remind me date:dueDate}
        return id of r
    end tell
end run
"""

_APPLESCRIPT_SELFTEST = """
on run argv
    set {listName, theName, theBody, y, m, d, h, mi} to argv
    set dueDate to makeDate(y, m, d, h, mi)
    tell application "Reminders"
        set r to make new reminder at end of list listName with properties {name:theName, body:theBody, remind me date:dueDate}
        set readback to (name of r) & linefeed & my stamp(remind me date of r)
        delete r
        return readback
    end tell
end run
"""


def _run_osascript(script: str, args: list[str]) -> str:
    if shutil.which("osascript") is None:
        raise RuntimeError("the reminders backend needs macOS (osascript was not found)")
    result = subprocess.run(
        ["osascript", "-", *args], input=script, capture_output=True, text=True
    )
    if result.returncode != 0:
        raise RuntimeError(f"osascript failed: {result.stderr.strip()}")
    return result.stdout.strip()


def _stamp(dt: datetime) -> str:
    return f"{dt.year}-{dt.month}-{dt.day} {dt.hour}:{dt.minute}"


def _reminder_args(alert: Alert, reminders_list: str) -> list[str]:
    when = alert.when
    parts = (when.year, when.month, when.day, when.hour, when.minute)
    return [reminders_list, alert.label, alert.note, *(str(p) for p in parts)]


def _create_reminder(alert: Alert, reminders_list: str) -> None:
    _run_osascript(_APPLESCRIPT_DATES + _APPLESCRIPT_CREATE, _reminder_args(alert, reminders_list))


def _reminder_selftest(alert: Alert, reminders_list: str) -> str:
    """Create a reminder, read it back and delete it."""
    readback = _run_osascript(
        _APPLESCRIPT_DATES + _APPLESCRIPT_SELFTEST, _reminder_args(alert, reminders_list)
    )
    expected = f"{alert.label}\n{_stamp(alert.when)}"
    if readback.replace("\r", "\n") != expected:
        raise RuntimeError(f"reminder readback mismatch: expected {expected!r}, got {readback!r}")
    return readback


# ----------------------------------------------------------------------------- pushcut
def _secret() -> str:
    secret = os.environ.get("PUSHCUT_SECRET")
    if not secret:
        raise RuntimeError(
            "PUSHCUT_SECRET is not set. In a Pushcut webhook URL "
            "(https://api.pushcut.io/<SECRET>/notifications/<name>) it is the <SECRET> part. "
            "Run: export PUSHCUT_SECRET=<SECRET>"
        )
    return secret


def _notify_url(secret: str, notification: str) -> str:
    return f"{PUSHCUT_API_BASE}/{secret}/notifications/{quote(notification, safe='')}"


def _execute_url(secret: str, shortcut: str) -> str:
    return f"{PUSHCUT_API_BASE}/{secret}/execute?shortcut={quote(shortcut, safe='')}"


def _notify_body(alert: Alert, sound: str) -> dict[str, object]:
    return {
        "title": alert.label,
        "text": alert.note or f"Alarm: {alert.label}",
        # Unix time in milliseconds. Pushcut holds the notification until then.
        "scheduleTimestamp": str(int(alert.when.timestamp() * 1000)),
        "isTimeSensitive": True,
        "sound": sound,
    }


def _alarm_body(alert: Alert) -> dict[str, object]:
    # The Shortcut splits its input on "|" into time and label.
    return {"input": f"{alert.when:%H:%M}|{alert.label.replace('|', '/')}"}


def _check_alarm_window(when: datetime) -> None:
    # A Clock alarm holds a time of day only, so a later date would ring too early.
    if when - datetime.now() > timedelta(hours=24):
        raise typer.BadParameter("pushcut-alarm can only set alarms within the next 24 hours")


def _post(url: str, body: dict[str, object]) -> None:
    # Messages here must never include the URL: it contains the secret.
    try:
        resp = httpx.post(url, json=body, timeout=15)
    except httpx.InvalidURL:  # not a subclass of HTTPError
        raise RuntimeError(
            "PUSHCUT_SECRET has characters that cannot go in a URL, such as a line ending"
        ) from None
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Pushcut request failed: {type(exc).__name__}") from None
    if not 200 <= resp.status_code < 300:
        # An error page can echo the request path, which contains the secret.
        key = os.environ.get("PUSHCUT_SECRET")
        detail = resp.text.replace(key, "<SECRET>") if key else resp.text
        raise RuntimeError(f"Pushcut request failed [{resp.status_code}]: {detail}")


# ----------------------------------------------------------------------------- dispatch
def _dispatch(alert: Alert, target: Target, *, dry_run: bool = False) -> None:
    if target.backend is Backend.reminders:
        if dry_run:
            console.print(
                f"  DRY-RUN reminder in {target.reminders_list}: {alert.label} "
                f"@ {alert.when:%Y-%m-%d %H:%M}",
                markup=False,
            )
        else:
            _create_reminder(alert, target.reminders_list)
        return

    secret = "<SECRET>" if dry_run else _secret()
    if target.backend is Backend.pushcut:
        url = _notify_url(secret, target.notification)
        body = _notify_body(alert, target.sound)
    else:
        _check_alarm_window(alert.when)
        url = _execute_url(secret, target.shortcut)
        body = _alarm_body(alert)

    if dry_run:
        console.print(f"  DRY-RUN POST {url}", markup=False, soft_wrap=True)
        console.print(f"  body {body}", markup=False, soft_wrap=True)
    else:
        _post(url, body)


# ----------------------------------------------------------------------------- calendar
def _read_calendar_events(horizon_hours: int) -> list[Alert]:
    """Read upcoming timed events with icalBuddy."""
    if shutil.which("icalBuddy") is None:
        raise RuntimeError("icalBuddy not found. Install it with: brew install ical-buddy")
    now = datetime.now()
    days = max(1, ((now + timedelta(hours=horizon_hours)).date() - now.date()).days)
    proc = subprocess.run(
        [
            "icalBuddy",
            "-nc",  # no calendar names
            "-nrd",  # no "today" or "tomorrow"
            "-ea",  # no all-day events
            "-b", "* ",
            "-ps", "|\t|",  # the outer "|" marks the value, the separator is a tab
            "-iep", "title,datetime",
            "-po", "title,datetime",
            "-tf", "%H:%M",
            "-df", "%Y-%m-%d",
            f"eventsToday+{days}",
        ],
        capture_output=True,
        text=True,
    )
    errors = (proc.stdout.strip(), proc.stderr.strip())
    if proc.returncode != 0 or any(e.startswith("error:") for e in errors):
        raise RuntimeError(
            f"icalBuddy could not read calendars ({' '.join(errors).strip()!r}). Allow your "
            "terminal in System Settings, Privacy & Security, Calendars, then retry."
        )
    return _parse_icalbuddy(proc.stdout, horizon_hours)


def _parse_icalbuddy(raw: str, horizon_hours: int, now: datetime | None = None) -> list[Alert]:
    now = now or datetime.now()
    horizon = now + timedelta(hours=horizon_hours)
    alerts: list[Alert] = []
    for line in raw.splitlines():
        if not line.startswith("* "):
            continue
        title, sep, when = line[2:].rpartition("\t")
        if not sep:
            continue
        # Start of "YYYY-MM-DD at HH:MM - HH:MM".
        words = when.split()
        if len(words) < 3:
            continue
        try:
            start = datetime.strptime(f"{words[0]} {words[2]}", "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        if now < start <= horizon:
            alerts.append(Alert(when=start, label=title.strip()))
    return alerts


# ----------------------------------------------------------------------------- commands
@app.command()
def at(
    time: str = typer.Argument(..., help="When the event is, e.g. '14:55' or 'in 30m'."),
    label: str = typer.Argument(..., help="What it is for, e.g. 'Team standup'."),
    backend: Backend = BACKEND,
    lead: str = LEAD,
    sound: str = SOUND,
    reminders_list: str = LIST,
    notification: str = NOTIFICATION,
    shortcut: str = SHORTCUT,
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would be sent, send nothing."),
) -> None:
    """Schedule one alert --lead before TIME."""
    event_at = _parse_when(time)
    fire_at = event_at - _parse_duration(lead)
    if fire_at <= datetime.now():
        raise typer.BadParameter(f"alert time {fire_at:%Y-%m-%d %H:%M} is in the past")
    alert = Alert(when=fire_at, label=label, note=f"{label} at {event_at:%H:%M}")
    target = Target(backend, reminders_list, notification, shortcut, sound)
    _dispatch(alert, target, dry_run=dry_run)
    console.print(
        f"[green]✓[/green] \\[{backend.value}] alert for [bold]{escape(label)}[/bold] "
        f"at [bold]{fire_at:%a %H:%M}[/bold] ({escape(lead)} before {event_at:%H:%M})"
        + (" [dim](dry-run)[/dim]" if dry_run else "")
    )


@app.command("sync-calendar")
def sync_calendar(
    backend: Backend = BACKEND,
    lead: str = LEAD,
    horizon: int = typer.Option(18, "--horizon", min=1, help="Hours ahead to look."),
    sound: str = SOUND,
    reminders_list: str = LIST,
    notification: str = NOTIFICATION,
    shortcut: str = SHORTCUT,
    dry_run: bool = typer.Option(False, "--dry-run", help="List the alerts, send nothing."),
) -> None:
    """Schedule an alert before each upcoming calendar event."""
    lead_td = _parse_duration(lead)
    if backend is Backend.pushcut_alarm and horizon > 24:
        raise typer.BadParameter("pushcut-alarm needs --horizon of 24 or less")
    events = _read_calendar_events(horizon)
    if not events:
        console.print("[yellow]No upcoming events in horizon.[/yellow]")
        raise typer.Exit(0)
    target = Target(backend, reminders_list, notification, shortcut, sound)
    table = Table("Event", "Starts", "Alert at", title=f"sync-calendar ({backend.value})")
    scheduled = 0
    for ev in events:
        fire_at = ev.when - lead_td
        late = fire_at <= datetime.now()
        table.add_row(escape(ev.label), f"{ev.when:%H:%M}", "PAST" if late else f"{fire_at:%H:%M}")
        if late:
            continue
        if not dry_run:
            _dispatch(Alert(fire_at, ev.label, f"{ev.label} at {ev.when:%H:%M}"), target)
        scheduled += 1
    console.print(table)
    console.print(
        f"[green]✓[/green] {'would schedule' if dry_run else 'scheduled'} {scheduled} alert(s)" + (" (dry-run)" if dry_run else "")
    )


@app.command("test-backend")
def test_backend(
    backend: Backend = BACKEND,
    sound: str = SOUND,
    reminders_list: str = LIST,
    notification: str = NOTIFICATION,
    shortcut: str = SHORTCUT,
    live: bool = typer.Option(False, "--live", help="Really send (Pushcut backends only)."),
) -> None:
    """Smoke test a backend.

    reminders always runs for real: it creates a reminder, reads it back and deletes it.
    The Pushcut backends only preview the request unless --live is given.
    """
    fire_at = (datetime.now() + timedelta(minutes=3)).replace(second=0, microsecond=0)
    alert = Alert(when=fire_at, label="[iphone-alarm self-test]", note="self-test, safe to ignore")
    if backend is Backend.reminders:
        _reminder_selftest(alert, reminders_list)
        console.print("[green]✓[/green] reminders: created, read back and deleted.")
        return
    target = Target(backend, reminders_list, notification, shortcut, sound)
    _dispatch(alert, target, dry_run=not live)
    verb = "request sent, check the device" if live else "dry run only, add --live to send"
    console.print(f"[green]✓[/green] {backend.value}: {verb}.")


def main() -> None:
    try:
        app()
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
