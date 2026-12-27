"""Snooze says when the task is really reminded of next (#196)."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime, time, timedelta

import pytest

from pytodo_qt.core.notification_policy import DueNowMode, PolicySettings

from .computer import DAY, at

SETTINGS = PolicySettings(summary_enabled=False)
ONLY_DUE = replace(SETTINGS, lead_enabled=False)
QUIET = {"quiet_allow_timed": False}


def snoozed(computer, minutes: int, first: datetime, seconds: int = 20) -> str:
    """The line shown for the first notification, given at ``first``."""
    computer.window._config.notifications.snooze_minutes = minutes
    computer.clock.now = first
    computer.run_until(first)
    assert computer.alerts == [f"{first:%H:%M}"]
    computer.press("snooze", first + timedelta(seconds=seconds))
    return computer.said[-1]


@pytest.mark.parametrize("seconds", [0, 20, 59])
def test_the_time_it_comes_back(computer, seconds):
    """To the minute, however late in its minute it was pressed."""
    computer.every(1, at(10), recurrence_type=None)
    computer.settings = ONLY_DUE
    assert snoozed(computer, 15, at(10), seconds) == "Reminder snoozed until 10:15"
    computer.run_until(at(11))
    assert computer.alerts == ["10:00", "10:15"]


def test_the_tasks_next_time_comes_first(computer):
    computer.every(5, at(10))
    assert snoozed(computer, 10, at(10)) == "The task's next alert comes first, at 10:05"
    computer.run_until(at(10, 12))
    assert computer.alerts == ["10:00", "10:05", "10:10"]


def test_the_alert_at_the_due_time_comes_first(computer):
    computer.every(1, at(10), recurrence_type=None)
    computer.settings = SETTINGS
    said = snoozed(computer, 30, at(9, 45))
    assert said == "Reminder snoozed until 10:15 — the alert at 10:00 comes first"
    computer.run_until(at(11))
    assert computer.alerts == ["09:45", "10:00", "10:15"]


def test_quiet_hours_hold_it(computer):
    computer.every(1, at(21, 55), recurrence_type="daily")
    computer.settings = replace(ONLY_DUE, **QUIET)
    said = snoozed(computer, 10, at(21, 55))
    assert said == "Reminder snoozed until 07:00, when quiet hours end"
    computer.run_until(at(7, 5, day=1))
    assert computer.alerts == ["21:55", "07:00"]


def test_over_midnight(computer):
    computer.every(1, at(23, 55), recurrence_type="daily")
    computer.settings = ONLY_DUE
    assert snoozed(computer, 10, at(23, 55)) == "Reminder snoozed until 00:05"


@pytest.mark.parametrize(
    ("last", "line", "comes"),
    [
        (None, "The task's next alert comes first, at 00:20", "00:20"),
        (DAY, "Reminder snoozed until 00:30", "00:30"),
    ],
)
def test_the_new_day_begins_in_between(computer, last, line, comes):
    """Due again at 0:20, unless the day before was its last."""
    computer.every(1, at(0, 20), recurrence_type="daily", recurrence_end_date=last)
    computer.settings = ONLY_DUE
    computer.window._config.notifications.snooze_minutes = 60
    computer.clock.now = at(0, 20)
    computer.run_until(at(0, 20))
    computer.press("snooze", at(23, 30))
    assert computer.said == [line]
    computer.run_until(at(1, day=1))
    assert computer.alerts == ["00:20", comes]


@pytest.mark.parametrize("change", ["off", "kind off", "retimed", "private"])
def test_one_that_would_not_come_back_is_not_snoozed(computer, change):
    item = computer.every(1, at(10), recurrence_type=None)
    computer.settings = ONLY_DUE
    computer.clock.now = at(10)
    computer.run_until(at(10))
    if change == "off":
        computer.settings = replace(ONLY_DUE, enabled=False)
    elif change == "kind off":
        computer.settings = replace(ONLY_DUE, due_now=DueNowMode.OFF)
    elif change == "retimed":
        item.due_time = time(16)
    else:
        computer.list.private = True
    computer.press("snooze", at(10, 1))
    assert computer.said == ["Not snoozed: that reminder no longer applies to the task"]
    assert computer.window._storage.get_snoozed_reminders() == {}


def test_quiet_hours_that_outlast_the_task(computer):
    """Its last alerts, at 22:40 and 23:30, are held until it has ended."""
    computer.every(50, at(21, 50), recurrence_end_date=DAY)
    computer.settings = replace(ONLY_DUE, **QUIET)
    said = snoozed(computer, 60, at(21, 50))
    assert said == "Not snoozed: quiet hours last longer than the task repeats"
    computer.run_until(at(7, 5, day=1))
    assert computer.alerts == ["21:50"]


RULES = [
    {"recurrence_type": None},
    {"recurrence_type": "daily"},
    {"recurrence_type": "daily", "recurrence_end_date": DAY},
    {"recurrence_type": "weekly"},
    {"recurrence_type": "minutely", "recurrence_interval": 7},
    {"recurrence_type": "minutely", "recurrence_interval": 25},
    {"recurrence_type": "minutely", "recurrence_interval": 50, "recurrence_end_date": DAY},
]


@pytest.mark.parametrize("rule", RULES)
@pytest.mark.parametrize("due", [at(10), at(21, 50), at(23, 58), at(23, 59)])
@pytest.mark.parametrize(
    "settings",
    [SETTINGS, ONLY_DUE, replace(SETTINGS, **QUIET), replace(ONLY_DUE, **QUIET)],
)
@pytest.mark.parametrize("minutes", [5, 30, 60])
def test_what_it_says_is_what_happens(computer, rule, due, settings, minutes):
    """Whatever the task and the settings, each time named is one a
    notification comes at, and the first named is the next to come."""
    computer.settings = settings
    computer.every(1, due, **rule)
    computer.clock.now = due - timedelta(minutes=20)
    while not computer.given and computer.clock.now < due + timedelta(hours=1):
        computer.run_until(computer.clock.now + timedelta(minutes=1), after=0)
    if not computer.given:
        assert settings.quiet_allow_timed is False  # Held: nothing to snooze
        return
    pressed = computer.clock.now
    computer.window._config.notifications.snooze_minutes = minutes
    computer.press("snooze", pressed)
    (said,) = computer.said
    named = sorted(re.findall(r"\d\d:\d\d", said), key=lambda t: (t < f"{pressed:%H:%M}", t))
    computer.given.clear()
    end = pressed + timedelta(minutes=61)
    if "quiet" in said or "07:00" in said:
        end = datetime.combine(pressed.date() + timedelta(days=1), time(7, 1))
    computer.run_until(end)
    if named:
        assert computer.alerts[: len(named)] == named
    else:
        assert computer.alerts == []
