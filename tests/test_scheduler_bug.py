# encoding: utf-8
"""Test for the weekly schedule day-of-week fix.

ISSUE: The built-in weekly schedule runs Monday; docs say Sunday.

APScheduler's CronTrigger uses ISO weekday numbers where 0=Monday, 6=Sunday.
Standard cron uses 0=Sunday, 6=Saturday.

The weekly preset "0 3 * * sun" runs on Sunday in APScheduler.
"""

from datetime import datetime, date
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger

from app.scheduler import SCHEDULE_PRESETS


def test_weekly_preset_runs_on_sunday():
    """The weekly preset runs on Sunday after the fix.

    The preset should use 'sun' or '6' for Sunday.
    """
    # The weekly preset uses "0 3 * * sun"
    cron_expr = SCHEDULE_PRESETS["weekly"]
    assert cron_expr == "0 3 * * sun", "Weekly preset uses 'sun' for Sunday"

    # Parse it as APScheduler would
    parts = cron_expr.split()
    minute, hour, day, month, day_of_week = parts

    trigger = CronTrigger(
        minute=minute,
        hour=hour,
        day=day,
        month=month,
        day_of_week=day_of_week,
        timezone="UTC",
    )

    # Find the next fire time from a known Saturday (2026-11-28 is Saturday)
    start = datetime(2026, 11, 28, 0, 0, tzinfo=ZoneInfo("UTC"))
    next_fire = trigger.get_next_fire_time(None, start)

    assert next_fire is not None, "Should have a next fire time"
    next_fire_date = next_fire.date()

    # 2026-11-29 is Sunday
    expected_sunday = date(2026, 11, 29)

    # The preset fires on Sunday
    assert next_fire_date == expected_sunday, (
        f"Weekly preset fires on {next_fire_date}, expected Sunday {expected_sunday}"
    )


def test_weekly_preset_uses_sunday_not_monday():
    """Verify the weekly preset correctly uses Sunday.

    The preset should use 'sun' or '6' for Sunday.
    """
    cron_expr = SCHEDULE_PRESETS["weekly"]

    # After fix, this should be "0 3 * * sun" or "0 3 * * 6"
    parts = cron_expr.split()
    day_of_week = parts[4]

    # Sunday in APScheduler can be 'sun' or '6'
    assert day_of_week in ("sun", "6"), (
        f"Weekly preset day_of_week={day_of_week!r} should be 'sun' or '6' for Sunday"
    )


if __name__ == "__main__":
    test_weekly_preset_runs_on_sunday()
