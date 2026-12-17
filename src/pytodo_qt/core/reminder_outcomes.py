"""reminder_outcomes.py

What followed a lead reminder: the task was done by its due time, done
later, or not done.

Pure logic, with no storage and no Qt. DatabaseStorage keeps one row for
each lead reminder shown and settles it here whenever it saves the items;
AnalyticsService counts the rows.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta
from typing import NamedTuple

from .config import LEAD_MINUTES_RANGE
from .models import TodoItem, occurrence_date, recurrence_day_of

# How far back the outcomes are counted, and how long they are kept.
OUTCOME_WINDOW = timedelta(days=30)

# The fewest reminders the counts are given for, and the fewest done
# tasks a typical time is given for.
MIN_REMINDERS = 10

_MINUTE_MS = 60_000


@dataclass(frozen=True)
class ReminderOutcome:
    """One lead reminder that was shown. Times are ms since the epoch."""

    item_id: str
    due_at: int
    """The due time the reminder was about."""
    shown_at: int
    done_at: int | None = None
    done_for: int | None = None
    """The task's due time when it was done. A repeating task that is open
    again was reopened if its due time is still this one; otherwise it has
    gone on to another occurrence."""


def to_ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def due_ms(item: TodoItem) -> int | None:
    """The due time of a task that has one."""
    if item.due_date is None or item.due_time is None:
        return None
    return to_ms(datetime.combine(item.due_date, item.due_time))


def _next_day_ms(outcome: ReminderOutcome, item: TodoItem) -> int:
    """The start of the day of the occurrence after the one reminded of,
    until when a repeating task stays at that one."""
    due = datetime.fromtimestamp(outcome.due_at / 1000).date()
    kind = item.recurrence_type or "daily"
    if kind == "minutely":  # changed to it since: such a task has no lead reminder
        kind = "daily"
    following = occurrence_date(due, kind, item.recurrence_interval, 1, recurrence_day_of(item))
    return to_ms(datetime.combine(following, time(0, 0)))


def settle(outcome: ReminderOutcome, item: TodoItem) -> ReminderOutcome | None:
    """The outcome of the latest reminder about ``item``, as the item now is.

    None means the reminder has none: the task had been done before it was
    shown, as a sync can report afterward.
    """
    due = due_ms(item)
    if not item.complete:
        reopened = not item.is_recurring or due == outcome.done_for
        if outcome.done_at is not None and reopened:
            return replace(outcome, done_at=None, done_for=None)
        return outcome

    done_at = item.completed_at
    if done_at is None:
        return outcome
    if outcome.done_at is not None and item.is_recurring and due != outcome.done_for:
        # Settled; this is the completion of another occurrence.
        return outcome
    if item.is_recurring and done_at >= _next_day_ms(outcome, item):
        # Done for a later occurrence, or marked complete on the day the
        # repeats ran out: not what followed this reminder.
        return outcome
    if done_at < outcome.shown_at:
        return None
    return replace(outcome, done_at=done_at, done_for=due)


class ReminderOutcomes(NamedTuple):
    """What followed the lead reminders of the last 30 days."""

    total: int
    on_time: int
    later: int
    typical_minutes: float | None
    """The median time from a reminder to the task being done. None where
    too few were done, or where the times differ too much for one of them
    to stand for the rest."""
    lead_minutes: float = 0
    """How long before its due time the latest of the reminders was shown."""

    @property
    def not_done(self) -> int:
        return self.total - self.on_time - self.later

    def summary(self) -> str | None:
        """The counts as a sentence, or None for too few reminders."""
        if self.total < MIN_REMINDERS:
            return None
        parts = [f"{self.on_time} of {self.total} done by the due time"]
        if self.later:
            parts.append(f"{self.later} done later")
        if self.not_done:
            parts.append(f"{self.not_done} not done")
        text = f"Reminders, last {OUTCOME_WINDOW.days} days: {', '.join(parts)}."
        if self.typical_minutes is not None:
            text += f" Typically done {_spoken(self.typical_minutes)} after the reminder."
        return text

    def suggestion(self) -> str | None:
        """Advice to be reminded earlier, where most tasks get done and
        most of those after their due time, unless reminders already come
        as early as the setting allows."""
        done = self.on_time + self.later
        if round(self.lead_minutes) >= LEAD_MINUTES_RANGE[1]:
            return None
        if self.total < MIN_REMINDERS or done * 2 <= self.total or self.later * 2 <= done:
            return None
        return (
            f"{self.later} of the {done} tasks done after a reminder were done past their "
            f"due time. An earlier reminder may suit you better: Settings, Notifications, "
            f"How far ahead."
        )


def count_outcomes(outcomes: Iterable[ReminderOutcome], now: datetime) -> ReminderOutcomes:
    """Count the reminders of the last 30 days whose due time has passed.

    One whose due time is ahead is left out, done or not: counting only
    those already done would favor them. A due time is a minute, and a task
    done within that minute is on time.
    """
    now_ms = to_ms(now)
    since = to_ms(now - OUTCOME_WINDOW)
    total = on_time = later = 0
    minutes: list[float] = []
    latest: ReminderOutcome | None = None
    for outcome in outcomes:
        end = outcome.due_at + _MINUTE_MS
        if outcome.shown_at < since or now_ms < end:
            continue
        total += 1
        if latest is None or outcome.shown_at > latest.shown_at:
            latest = outcome
        if outcome.done_at is None:
            continue
        minutes.append((outcome.done_at - outcome.shown_at) / _MINUTE_MS)
        if outcome.done_at < end:
            on_time += 1
        else:
            later += 1
    lead = (latest.due_at - latest.shown_at) / _MINUTE_MS if latest is not None else 0
    return ReminderOutcomes(total, on_time, later, _typical(minutes), lead)


def _typical(minutes: list[float]) -> float | None:
    """The median, where it stands for the rest: the middle half of the
    times is between half of it and twice it."""
    if len(minutes) < MIN_REMINDERS:
        return None
    low, median, high = statistics.quantiles(minutes, n=4, method="inclusive")
    if low < median / 2 or high > median * 2:
        return None
    return median


def _spoken(minutes: float) -> str:
    for size, unit in ((24 * 60, "day"), (60, "hour"), (1, "minute")):
        # 59.6 minutes round to an hour, not to 60 minutes.
        if round(minutes) >= size:
            count = round(minutes / size)
            return f"{count} {unit}{'' if count == 1 else 's'}"
    return "less than a minute"
