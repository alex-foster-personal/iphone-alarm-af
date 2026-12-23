# iphone-alarm-af

A small command line tool that sets an iPhone alert from your computer, using macOS Reminders or the Pushcut app. It is for people who miss calls and meetings, and for scripts or coding agents that need to schedule a nudge on someone's phone.

Started Wed 1 Jul 2026 as a private tool. This public copy was cleaned up and published, with a fresh history, on Wed 23 Dec 2026.

![A dry run lists a phone alert five minutes before each calendar event, then previews a reminder for one call and a Clock alarm for the morning.](docs/demo.svg)

## Backends

| Backend | What you get | Needs |
|---|---|---|
| `reminders` (default) | A reminder with an alert time, synced to your phone by iCloud | macOS, iCloud Reminders |
| `pushcut` | A time-sensitive notification with a sound, scheduled on Pushcut's servers | Pushcut on the iPhone |
| `pushcut-alarm` | A Clock alarm, created by a Shortcut on the device running Pushcut's Automation Server | Pushcut, a device kept with Pushcut in the foreground, a Shortcut |

This tool cannot write into the iPhone's Clock app directly from a computer, which is why the Clock alarm goes through a Shortcut. Pushcut's Automation Server only processes requests while the app is in the foreground, so a spare iPad or iPhone left plugged in works best for it.

## Requirements

- [uv](https://docs.astral.sh/uv/). It reads the dependencies listed at the top of `alarm.py` and fetches them, and Python 3.10 or newer if needed.
- `reminders`: macOS.
- `pushcut` and `pushcut-alarm`: a [Pushcut](https://www.pushcut.io/) account. Some of what this tool uses needs a paid Pushcut tier: at the time of writing, Pushcut's docs say custom titles, text and inputs require Pro.
- `sync-calendar`: macOS and [icalBuddy](https://hasseg.org/icalBuddy/) (`brew install ical-buddy`).

## Install

```bash
git clone https://github.com/alex-foster-personal/iphone-alarm-af
cd iphone-alarm-af
./alarm.py --help
```

There is no install step and no background service. To remove it, delete the folder (uv keeps downloaded packages in its own cache).

## Use

```bash
# Reminder 5 minutes before a 14:55 call
./alarm.py at "14:55" "Call Example Person"

# Other ways to give the time
./alarm.py at "2:55pm" "Call Example Person" --lead 10m
./alarm.py at "in 30m" "Team standup"
./alarm.py at "2027-01-15 09:00" "Project deadline"

# Pushcut notification
./alarm.py at "14:55" "Call Example Person" -b pushcut

# Clock alarm through the Automation Server (within the next 24 hours)
./alarm.py at "07:00" "Wake up" -b pushcut-alarm

# Show what would be sent, without sending (no secret needed)
./alarm.py at "14:55" "Call Example Person" -b pushcut --dry-run

# One alert before each timed calendar event in the next 18 hours
./alarm.py sync-calendar --dry-run
./alarm.py sync-calendar -b pushcut --lead 5m --horizon 12
```

A time of day that has already passed means tomorrow. `--lead` accepts forms such as `5m`, `1h 30m`, `90s`, or a bare number of minutes, and defaults to 5 minutes.

## Setup

### reminders

macOS asks once to let your terminal control Reminders. Alerts go to the list named `Reminders`; choose another with `--list "Name"`. Check it with:

```bash
./alarm.py test-backend
```

This creates a reminder, reads it back and deletes it.

### Pushcut secret

A Pushcut webhook URL looks like `https://api.pushcut.io/<SECRET>/notifications/<name>`. Put the `<SECRET>` part in your environment:

```bash
export PUSHCUT_SECRET="<SECRET>"
```

Anyone who has it can send to your Pushcut account, so keep it out of files you commit.

| Setting | Option | Environment variable | Default |
|---|---|---|---|
| Notification name | `--notification` | `PUSHCUT_NOTIFICATION` | `Alarm` |
| Shortcut name | `--shortcut` | `PUSHCUT_SHORTCUT` | `Create Alarm` |

### pushcut

1. In Pushcut, create a notification named `Alarm`.
2. Allow notifications for Pushcut on the iPhone, and allow time-sensitive notifications for any Focus you use.
3. Try it. The notification is scheduled about 3 minutes ahead:

```bash
./alarm.py test-backend -b pushcut --live
```

### pushcut-alarm

1. On the spare device, install Pushcut with the same account, turn on the Automation Server, and keep the app in the foreground (Guided Access helps).
2. Make a Shortcut named `Create Alarm` that takes text input in the form `HH:MM|label`, splits it on `|`, and passes the first part as the time and the second as the label to the Create Alarm action.
3. Try it:

```bash
./alarm.py test-backend -b pushcut-alarm --live
```

## How it works

- `reminders` runs a short AppleScript through `osascript`. The label, list and date are passed as arguments, not pasted into the script.
- `pushcut` sends one POST to the notification webhook with `scheduleTimestamp`, so your computer can sleep or shut down afterwards.
- `pushcut-alarm` sends one POST to `/execute?shortcut=...` with `{"input": "HH:MM|label"}`. The Shortcut runs straight away and sets the alarm.
- `sync-calendar` reads events with icalBuddy and does one of the above for each. It only looks when you run it.

## Test

```bash
uv run --with-requirements alarm.py --with pytest pytest -q
```

The tests use no network, Reminders or Calendar access. On macOS two of them run a small AppleScript that only builds dates.

## Known gaps

- The tests fake Reminders, icalBuddy and Pushcut. The request formats and icalBuddy options follow their published docs, but have not been run end to end against a live account or calendar in this version. Use `test-backend` and `--dry-run` first.
- The Shortcut is not included, and the steps above are an outline. You may need to convert the time text to a date before the Create Alarm action accepts it.
- A time-sensitive notification is not a ringing alarm. Do not rely on it to sound when the phone is on silent.
- A reminder can be easy to miss.
- Running `sync-calendar` twice schedules everything twice. There is no command to list or cancel scheduled alerts.
- All-day events are skipped.
- Times are local to the computer running the tool.

## Licence

Apache-2.0, see [LICENSE](LICENSE). Copyright 2026 Alex Foster.
