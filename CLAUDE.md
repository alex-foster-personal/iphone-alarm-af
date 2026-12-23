# Notes for coding agents

- The whole tool is `alarm.py`, a single `uv` script. Tests are in `tests/test_alarm.py`.
- Test with `uv run --with-requirements alarm.py --with pytest pytest -q`.
- `test-backend` (reminders), `at` and `sync-calendar` without `--dry-run`, and anything with `--live` act on real devices and accounts. Ask the user before running them.
- The Pushcut secret is part of the request URL. Never print or log that URL.
- Pass user and calendar text to AppleScript as arguments, never inside the script text.
- Missing configuration must raise a clear error. Do not add silent fallbacks.
