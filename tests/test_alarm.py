"""Tests with no network, no Reminders and no Calendar access."""

import importlib.util
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
import typer
from typer.testing import CliRunner

_spec = importlib.util.spec_from_file_location("alarm", Path(__file__).parent.parent / "alarm.py")
alarm = importlib.util.module_from_spec(_spec)
sys.modules["alarm"] = alarm  # @dataclass needs the module to be registered
_spec.loader.exec_module(alarm)

NOW = datetime(2030, 3, 10, 12, 0)


@pytest.fixture(autouse=True)
def no_real_side_effects(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to reach the network or run a program")

    monkeypatch.setattr(alarm.httpx, "post", refuse)
    monkeypatch.setattr(alarm.subprocess, "run", refuse)
    for name in ("PUSHCUT_SECRET", "PUSHCUT_NOTIFICATION", "PUSHCUT_SHORTCUT"):
        monkeypatch.delenv(name, raising=False)


def invoke(*args, **kwargs):
    return CliRunner().invoke(alarm.app, list(args), **kwargs)


@pytest.mark.parametrize(
    "text,seconds", [("5m", 300), ("1h 5m 10s", 3910), ("90", 5400), ("45s", 45)]
)
def test_parse_duration(text, seconds):
    assert alarm._parse_duration(text) == timedelta(seconds=seconds)


@pytest.mark.parametrize("text", ["", "banana", "m", "5d", "99999999999h"])
def test_parse_duration_rejects_junk(text):
    with pytest.raises(typer.BadParameter):
        alarm._parse_duration(text)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("14:55", datetime(2030, 3, 10, 14, 55)),
        ("2:55pm", datetime(2030, 3, 10, 14, 55)),
        ("3 PM", datetime(2030, 3, 10, 15, 0)),
        ("09:30", datetime(2030, 3, 11, 9, 30)),
        ("9:30am", datetime(2030, 3, 11, 9, 30)),
        ("2030-04-01 08:15", datetime(2030, 4, 1, 8, 15)),
        ("in 30m", datetime(2030, 3, 10, 12, 30)),
    ],
)
def test_parse_when(text, expected):
    assert alarm._parse_when(text, now=NOW) == expected


@pytest.mark.parametrize("text", ["soon", "14", "25:00"])
def test_parse_when_rejects_junk(text):
    with pytest.raises(typer.BadParameter):
        alarm._parse_when(text, now=NOW)


def test_parse_icalbuddy():
    raw = (
        "* Design review\t2030-03-10 at 14:00 - 15:00\n"
        "* Planning / budget\t2030-03-11 at 09:00 - 2030-03-11 at 10:00\n"
        "* Already started\t2030-03-10 at 11:00 - 13:00\n"
        "* Too far away\t2030-03-12 at 09:00 - 10:00\n"
        "* All day\t2030-03-11\n"
    )
    got = alarm._parse_icalbuddy(raw, horizon_hours=24, now=NOW)
    assert [(a.label, a.when) for a in got] == [
        ("Design review", datetime(2030, 3, 10, 14, 0)),
        ("Planning / budget", datetime(2030, 3, 11, 9, 0)),
    ]


def test_calendar_command_line(monkeypatch):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(alarm.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(alarm.subprocess, "run", fake_run)
    assert alarm._read_calendar_events(72) == []
    cmd = seen["cmd"]
    assert cmd[cmd.index("-ps") + 1] == "|\t|"
    assert "-nrd" in cmd
    assert cmd[-1] == "eventsToday+3"


def test_calendar_error_is_reported(monkeypatch):
    monkeypatch.setattr(alarm.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(
        alarm.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "error: No calendars.", ""),
    )
    with pytest.raises(RuntimeError, match="could not read calendars"):
        alarm._read_calendar_events(18)


def test_missing_icalbuddy_is_reported(monkeypatch):
    monkeypatch.setattr(alarm.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="brew install ical-buddy"):
        alarm._read_calendar_events(18)


def test_calendar_dry_run_counts_the_alerts_and_sends_none(monkeypatch):
    soon = alarm.datetime.now() + alarm.timedelta(hours=1)
    monkeypatch.setattr(alarm, "_read_calendar_events", lambda horizon: [alarm.Alert(soon, "Standup", "Standup")] * 2)
    monkeypatch.setattr(alarm, "_dispatch", lambda *a, **kw: pytest.fail("a dry run sent an alert"))
    result = invoke("sync-calendar", "--dry-run")
    assert "would schedule 2 alert(s)" in result.output


def test_reminder_values_are_arguments_not_script(monkeypatch):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen.update(cmd=cmd, script=kwargs["input"])
        return subprocess.CompletedProcess(cmd, 0, stdout="id\n", stderr="")

    monkeypatch.setattr(alarm.shutil, "which", lambda name: f"/fake/{name}")
    monkeypatch.setattr(alarm.subprocess, "run", fake_run)
    label = 'Say "hi" \\ } & do shell script'
    alarm._create_reminder(alarm.Alert(datetime(2030, 2, 28, 7, 5), label), "Work")
    assert label not in seen["script"]
    assert seen["cmd"] == ["osascript", "-", "Work", label, "", "2030", "2", "28", "7", "5"]


@pytest.mark.skipif(shutil.which("osascript") is None, reason="needs macOS")
@pytest.mark.parametrize("when", [datetime(2030, 2, 28, 7, 5), datetime(2031, 12, 31, 23, 59)])
def test_applescript_date_on_macos(monkeypatch, when):
    """Runs only the date handlers. No application is addressed."""
    monkeypatch.undo()
    script = alarm._APPLESCRIPT_DATES + (
        "on run argv\n"
        "  set {y, m, d, h, mi} to argv\n"
        "  return stamp(makeDate(y, m, d, h, mi))\n"
        "end run\n"
    )
    args = [str(v) for v in (when.year, when.month, when.day, when.hour, when.minute)]
    assert alarm._run_osascript(script, args) == alarm._stamp(when)


def test_urls_encode_names():
    assert (
        alarm._execute_url("abc123", "Create Alarm")
        == "https://api.pushcut.io/abc123/execute?shortcut=Create%20Alarm"
    )
    assert (
        alarm._notify_url("abc123", "Wake/Up")
        == "https://api.pushcut.io/abc123/notifications/Wake%2FUp"
    )


def test_request_bodies():
    alert = alarm.Alert(datetime(2030, 3, 10, 14, 55), "Call Example Person | room 2")
    assert alarm._alarm_body(alert) == {"input": "14:55|Call Example Person / room 2"}
    body = alarm._notify_body(alert, "loud")
    assert body["scheduleTimestamp"] == str(int(alert.when.timestamp() * 1000))
    assert body["isTimeSensitive"] is True


@pytest.mark.parametrize("backend", ["reminders", "pushcut", "pushcut-alarm"])
def test_dry_run_sends_nothing_and_hides_secret(monkeypatch, backend):
    monkeypatch.setenv("PUSHCUT_SECRET", "not-a-real-secret")
    result = invoke("at", "in 30m", "Team standup", "-b", backend, "--dry-run")
    assert result.exit_code == 0, result.output
    assert "DRY-RUN" in result.output
    assert "not-a-real-secret" not in result.output


def test_live_send_uses_configured_notification(monkeypatch):
    sent = []
    monkeypatch.setenv("PUSHCUT_SECRET", "abc123")
    monkeypatch.setenv("PUSHCUT_NOTIFICATION", "Desk")
    monkeypatch.setattr(
        alarm.httpx, "post", lambda url, **kw: sent.append(url) or httpx.Response(200)
    )
    result = invoke("at", "in 30m", "Team standup", "-b", "pushcut")
    assert result.exit_code == 0, result.output
    assert sent == ["https://api.pushcut.io/abc123/notifications/Desk"]


def test_missing_secret_gives_clear_error(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["alarm.py", "at", "in 30m", "X", "-b", "pushcut"])
    with pytest.raises(SystemExit) as exit_info:
        alarm.main()
    assert exit_info.value.code == 1
    assert "PUSHCUT_SECRET is not set" in capsys.readouterr().err


@pytest.mark.parametrize("failure", ["status", "connection"])
def test_failed_request_does_not_leak_secret(monkeypatch, failure):
    def fake_post(url, **kwargs):
        if failure == "connection":
            raise httpx.ConnectError(f"cannot reach {url}")
        return httpx.Response(401, text="unauthorised")

    monkeypatch.setattr(alarm.httpx, "post", fake_post)
    with pytest.raises(RuntimeError) as error:
        alarm._post(alarm._notify_url("not-a-real-secret", "Alarm"), {})
    assert "not-a-real-secret" not in str(error.value)


def test_echoed_secret_is_redacted_from_error(monkeypatch):
    monkeypatch.setenv("PUSHCUT_SECRET", "not-a-real-secret")
    monkeypatch.setattr(
        alarm.httpx, "post", lambda url, **kw: httpx.Response(404, text=f"Cannot POST {url}")
    )
    with pytest.raises(RuntimeError, match="<SECRET>/notifications") as error:
        alarm._post(alarm._notify_url("not-a-real-secret", "Alarm"), {})
    assert "not-a-real-secret" not in str(error.value)


def test_malformed_secret_gives_clear_error(monkeypatch):
    def fake_post(url, **kwargs):
        raise httpx.InvalidURL("Invalid non-printable ASCII character in URL")

    monkeypatch.setattr(alarm.httpx, "post", fake_post)
    with pytest.raises(RuntimeError, match="PUSHCUT_SECRET has characters") as error:
        alarm._post(alarm._notify_url("not-a-real-secret\r", "Alarm"), {})
    assert "not-a-real-secret" not in str(error.value)


def test_clock_alarm_more_than_a_day_ahead_is_refused():
    result = invoke(
        "at", "in 30h", "X", "-b", "pushcut-alarm", "--dry-run", standalone_mode=False
    )
    assert "within the next 24 hours" in str(result.exception)


def test_alert_in_the_past_is_refused():
    result = invoke("at", "in 2m", "X", "--dry-run", standalone_mode=False)
    assert "is in the past" in str(result.exception)
