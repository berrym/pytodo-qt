"""Deliver the task notifications the policy says are due.

``TaskNotifier`` is the bridge between the pure policy in
``core.notification_policy`` and the application: it reads what has
already fired from storage, evaluates the policy at the current time,
records what the evaluation consumed, turns the structured result into
translated text and hands each notification to a delivery callable.

Everything it depends on is passed in — where the lists, settings and
clock come from, and how a notification is delivered — so it can be
driven in tests with a fixed clock and no window.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import NamedTuple
from uuid import UUID

from PyQt6.QtCore import QObject

from ..core.config import TimeBlockConfig
from ..core.database import DatabaseStorage
from ..core.logger import Logger
from ..core.meeting_link import detect_meeting_link
from ..core.models import TodoItem, TodoList, _format_time
from ..core.notification_policy import (
    ComingUp,
    Evaluation,
    FiredKey,
    Kind,
    PolicySettings,
    Preview,
    Reminder,
    Snooze,
    Standing,
    Summary,
    TimedItem,
    evaluate,
    forecast_snooze,
    in_quiet_hours,
    is_event,
    standing_of,
)
from ..core.reminder_outcomes import OUTCOME_WINDOW, to_ms
from .completion_report import for_time, short_name

logger = Logger(__name__)

# Reminders due together that have a notification each, with its buttons.
# More than these share one, which has none.
MAX_SEPARATE = 3
# Lines shown in a notification that lists several items; the rest are
# counted in a trailing "+N more".
_MAX_LINES = 5
# Missed items named inline in the daily summary.
_MAX_SUMMARY_MISSED = 3
# Advance reminders named inline in the daily summary.
_MAX_SUMMARY_COMING_UP = 3
# The name of a task in the title of a notice that says what became of it.
# A title is one line and is cut at its end, which is where that is said.
_MAX_NOTICE_NAME = 20
# Log entries older than this are deleted. Nothing looks further back
# than the current day, so the margin only bounds the table's size.
_LOG_RETENTION = timedelta(days=30)


@dataclass(frozen=True)
class ReminderTarget:
    """What the buttons of a notification about one task act on (#60).

    ``key`` is the reminder's key in the notification log, by which
    Snooze puts it off. ``join`` is whether the task's text held a
    meeting link when the notification was made; Join reads the link
    again when it is pressed.

    ``completions`` and ``missed`` are the counts of a repeating task
    when it was given. By them the buttons tell whether the occurrence
    it was about has gone by undone since (#194, #198).
    """

    item_id: UUID
    key: FiredKey
    join: bool
    completions: int = 0
    missed: int = 0

    @property
    def occurrence(self) -> datetime:
        """When the task was due, or its time block began."""
        return datetime.fromisoformat(self.key.occurrence)


class Settled(NamedTuple):
    """A task that was dealt with after its reminder was given (#199)."""

    item_id: UUID
    title: str
    """What became of it, as the title of a notice: '"Lock up" is done'."""
    details: tuple[str, ...]
    """The lines under it: the whole of a name too long for the title, and
    when a task that was moved is due now."""


class TaskNotifier(QObject):
    """Evaluates the notification policy and delivers what is due.

    ``deliver`` is given a title, a body, and a ``ReminderTarget`` for a
    notification about one task (which carries its buttons), or None for
    any other.
    """

    def __init__(
        self,
        *,
        storage: DatabaseStorage,
        lists: Callable[[], Iterable[TodoList]],
        settings: Callable[[], PolicySettings],
        time_blocks: Callable[[], TimeBlockConfig],
        time_format: Callable[[], str],
        deliver: Callable[[str, str, ReminderTarget | None], None],
        focus_active: Callable[[], bool] = lambda: False,
        clock: Callable[[], datetime] = datetime.now,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._storage = storage
        self._lists = lists
        self._settings = settings
        self._time_blocks = time_blocks
        self._time_format = time_format
        self._deliver = deliver
        self._focus_active = focus_active
        self._clock = clock
        self._last_pruned: date | None = None
        # The last reminder given of each task that nobody has dealt with
        # yet, and the task's name in it. For as long as the application
        # runs, as the notifications are.
        self._unanswered: dict[UUID, tuple[ReminderTarget, str]] = {}

    def evaluate(self, *, leaving: bool = False) -> Evaluation:
        """Deliver every notification due now and record it as fired.

        With ``leaving``, only those of the repeating tasks about to move
        on to another day: to be called before they are moved.

        What the evaluation consumed is recorded before anything is
        delivered, so a failure while delivering cannot cause the same
        notification to be produced again on the next evaluation.

        A notification held back by quiet hours or a running focus
        session is neither recorded nor delivered; a later evaluation
        produces it once the wait is over.
        """
        now = self._clock()
        # A snooze is kept as an absolute moment; the policy works in
        # the local time of now.
        snoozed = {
            key: Snooze(datetime.fromtimestamp(until), missed)
            for key, (until, missed) in self._storage.get_snoozed_reminders().items()
        }
        result = evaluate(
            self._lists(),
            self._settings(),
            now,
            self._storage.get_fired_notifications(),
            self._time_blocks(),
            focus_active=self._focus_active(),
            snoozed=snoozed,
            leaving=leaving,
        )
        if result.fired:
            self._storage.record_notifications(result.fired)
        if result.snoozes_done:
            self._storage.forget_snoozed_reminders(result.snoozes_done)
        self._prune(now)

        for reminder in result.reminders:
            self._unanswered[reminder.item_id] = (self.target_of(reminder), reminder.title)
        if len(result.reminders) > MAX_SEPARATE:
            self._deliver(*self.format_reminders(result.reminders), None)
        else:
            for reminder in result.reminders:
                self._deliver(*self.format_reminders((reminder,)), self.target_of(reminder))
        if result.reminders:
            self._record_shown(result.reminders, now)
        # The summary, the report of missed items and the evening
        # preview share one notification: a preview due together with
        # either of the others is a line in it.
        if result.summary is not None:
            self._deliver(*self.format_summary(result.summary, result.preview), None)
        elif result.missed:
            self._deliver(*self.format_missed(result.missed, result.preview), None)
        elif result.preview is not None:
            self._deliver(*self.format_preview(result.preview), None)
        return result

    @staticmethod
    def target_of(reminder: Reminder) -> ReminderTarget:
        """What the buttons of a reminder's notification act on. Several
        reminders in one notification have no task buttons; a click opens
        the window."""
        return ReminderTarget(
            reminder.item_id,
            reminder.key,
            detect_meeting_link(reminder.title) is not None,
            reminder.completions,
            reminder.missed,
        )

    def standing_of(self, target: ReminderTarget, item: TodoItem) -> Standing:
        """What has become of the occurrence a notification is about."""
        return standing_of(
            item, target.occurrence, target.completions, target.missed, self._time_blocks()
        )

    def is_unanswered(self, item_id: UUID) -> bool:
        """Whether a reminder of the task was given, and nobody has dealt
        with the task since, as far as ``settle`` has seen."""
        return item_id in self._unanswered

    def settle(self) -> list[Settled]:
        """The tasks that were dealt with since their reminder was given:
        done, deleted, or given another date or time, in whatever way.

        Each is returned once. A repeating task that moved on by itself is
        not among them: nobody has answered its reminder.
        """
        if not self._unanswered:
            return []
        items = {
            item.id: item
            for todo_list in self._lists()
            if not todo_list.deleted
            for item in todo_list.items.values()
            if item.id in self._unanswered and not item.deleted
        }
        settled = []
        for item_id, (target, title) in list(self._unanswered.items()):
            item = items.get(item_id)
            standing = None if item is None else self.standing_of(target, item)
            if standing in (Standing.CURRENT, Standing.UNDONE):
                continue
            del self._unanswered[item_id]
            whole = self._title(title)
            name = short_name(whole, _MAX_NOTICE_NAME)
            details = [] if name == whole else [whole]
            if item is None:
                said = self.tr('"{title}" was deleted')
            elif standing is Standing.DONE:
                said = self.tr('"{title}" is done')
            else:
                said = self.tr('"{title}" was moved')
                details.append(self._due_now(item))
            settled.append(Settled(item_id, said.format(title=name), tuple(details)))
        return settled

    def may_interrupt(self) -> bool:
        """Whether a notice that nobody waits for may be shown now: not in
        quiet hours, and not while a focus session runs."""
        return not (in_quiet_hours(self._clock().time(), self._settings()) or self._focus_active())

    def snooze(
        self, target: ReminderTarget, todo_list: TodoList, item: TodoItem, minutes: int
    ) -> str:
        """Put the reminder of a notification off, and return what to say:
        when the task is really reminded of next (#196).

        It comes back with a full minute, as every reminder does.
        """
        now = self._clock()
        undone = self.standing_of(target, item) is Standing.UNDONE
        snooze = Snooze(
            now.replace(second=0, microsecond=0) + timedelta(minutes=minutes),
            target.missed if undone else item.missed_recurrences,
        )
        forecast = None
        if not todo_list.private:
            forecast = forecast_snooze(
                item, target.key, snooze, self._settings(), now, self._time_blocks()
            )
        if forecast is None:
            return self.tr("Not snoozed: that reminder no longer applies to the task")
        if forecast.returns is None and forecast.sooner is None:
            return self.tr("Not snoozed: quiet hours last longer than the task repeats")
        self._storage.snooze_reminder(target.key, snooze.until.timestamp(), snooze.missed or 0)

        sooner = "" if forecast.sooner is None else self._time(forecast.sooner)
        if forecast.returns is None:
            return self.tr("The task's next alert comes first, at {time}").format(time=sooner)
        if forecast.quiet:
            line = self.tr("Reminder snoozed until {time}, when quiet hours end")
        else:
            line = self.tr("Reminder snoozed until {time}")
        line = line.format(time=self._time(forecast.returns))
        if sooner:
            line += self.tr(" — the alert at {time} comes first").format(time=sooner)
        return line

    def time_phrase(self, occurrence: datetime) -> str:
        """An earlier occurrence as the status bar names it: "for
        yesterday, 23:55"."""
        return for_time(occurrence, self._clock().date(), self._time(occurrence))

    def _record_shown(self, reminders: Iterable[Reminder], now: datetime) -> None:
        """Record the lead reminders just shown, to count what follows them.

        Left out: an event, which is attended and not ticked off; a time
        block, which has no due time; and a reminder back from Snooze,
        recorded when it was first shown.
        """
        shown = [
            (str(r.item_id), to_ms(r.at))
            for r in reminders
            if r.kind is Kind.LEAD and not r.is_event and r.block is None and not r.snoozed
        ]
        if not shown:
            return
        try:
            self._storage.record_reminders_shown(shown, to_ms(now))
        except sqlite3.Error:
            # A count is missed; the rest of the evaluation is delivered.
            logger.log.exception("Could not record the reminders shown")

    def _prune(self, now: datetime) -> None:
        """Delete old log entries and outcomes, at most once per day."""
        today = now.date()
        if self._last_pruned == today:
            return
        self._last_pruned = today
        removed = self._storage.prune_notification_log((today - _LOG_RETENTION).isoformat())
        if removed:
            logger.log.debug("Pruned %d notification log entries", removed)
        self._storage.prune_reminder_outcomes(to_ms(now - OUTCOME_WINDOW))

    # ------------------------------------------------------------------
    # Text
    # ------------------------------------------------------------------

    def format_reminders(self, reminders: tuple[Reminder, ...]) -> tuple[str, str]:
        """Return (title, body) for the lead reminders and due-now alerts
        of one evaluation. A single reminder is titled with its item; several
        are listed one per line."""
        if len(reminders) == 1:
            reminder = reminders[0]
            when = self._time(reminder.at)
            if reminder.snoozed and reminder.minutes_until == 0:
                body = self.tr("Snoozed · was due at {time}").format(time=when)
            elif reminder.snoozed:
                body = self.tr("Snoozed · due at {time} · in {minutes} min").format(
                    time=when, minutes=reminder.minutes_until
                )
            elif reminder.kind is Kind.DUE_NOW:
                body = self.tr("Due now · {time}").format(time=when)
            elif reminder.block is not None:
                body = self._block_window(reminder)
            elif reminder.is_event:
                body = self.tr("Starts at {time} · in {minutes} min").format(
                    time=when, minutes=reminder.minutes_until
                )
            else:
                body = self.tr("Due at {time} · in {minutes} min").format(
                    time=when, minutes=reminder.minutes_until
                )
            return self._title(reminder.title), body

        lines = [
            self.tr("{time}  {title} — {what}").format(
                time=self._time(r.at), title=self._title(r.title), what=self._what(r)
            )
            for r in reminders
        ]
        return self.tr("%n reminders", "", len(reminders)), self._capped(lines)

    def format_summary(self, summary: Summary, preview: Preview | None = None) -> tuple[str, str]:
        """Return (title, body) for the daily summary, with the evening
        preview as its last line when both are due together."""
        counts: list[str] = []
        if summary.due_today:
            counts.append(self.tr("%n due today", "", summary.due_today))
        if summary.overdue:
            counts.append(self.tr("%n overdue", "", summary.overdue))

        lines: list[str] = []
        if counts:
            lines.append(" · ".join(counts))
        if summary.next_up is not None:
            lines.append(
                self.tr("Next: {title} at {time}").format(
                    title=self._title(summary.next_up.title), time=self._time(summary.next_up.at)
                )
            )
        if summary.missed:
            shown = [
                self.tr("{title} ({time})").format(
                    title=self._title(item.title), time=self._time(item.at)
                )
                for item in summary.missed[:_MAX_SUMMARY_MISSED]
            ]
            hidden = len(summary.missed) - len(shown)
            if hidden > 0:
                shown.append(self.tr("+{count} more").format(count=hidden))
            lines.append(self.tr("Earlier today: {items}").format(items=", ".join(shown)))
        if summary.coming_up:
            shown = [self._coming_up(item) for item in summary.coming_up[:_MAX_SUMMARY_COMING_UP]]
            hidden = len(summary.coming_up) - len(shown)
            if hidden > 0:
                shown.append(self.tr("+{count} more").format(count=hidden))
            lines.append(self.tr("Coming up: {items}").format(items=", ".join(shown)))
        if preview is not None:
            lines.append(self._preview_line(preview))
        return self.tr("Today"), "\n".join(lines)

    def format_preview(self, preview: Preview) -> tuple[str, str]:
        """Return (title, body) for the evening preview on its own."""
        if preview.first is None:
            return self.tr("Tomorrow"), self.tr("%n due tomorrow", "", preview.due_tomorrow)
        return self.tr("Tomorrow"), self._preview_counts(preview)

    def _preview_line(self, preview: Preview) -> str:
        """The evening preview as a line of another notification."""
        return self.tr("Tomorrow: {preview}").format(preview=self._preview_counts(preview))

    def _preview_counts(self, preview: Preview) -> str:
        count = self.tr("%n due", "", preview.due_tomorrow)
        if preview.first is None:
            return count
        first = self.tr("First: {title} at {time}").format(
            title=self._title(preview.first.title), time=self._time(preview.first.at)
        )
        return f"{count} · {first}"

    def _coming_up(self, item: ComingUp) -> str:
        """An advance reminder as it reads within the summary's line."""
        title = self._title(item.title)
        if item.days_until == 1:
            return self.tr("{title} tomorrow").format(title=title)
        return self.tr("{title} in {days} days").format(title=title, days=item.days_until)

    def format_missed(
        self, missed: tuple[TimedItem, ...], preview: Preview | None = None
    ) -> tuple[str, str]:
        """Return (title, body) for reminders whose moment passed while
        nothing was evaluating, with the evening preview as the last
        line when both are due together."""
        lines = [
            self.tr("{time}  {title}").format(
                time=self._time(item.at), title=self._title(item.title)
            )
            for item in missed
        ]
        body = self._capped(lines)
        if preview is not None:
            body = f"{body}\n{self._preview_line(preview)}"
        return self.tr("Earlier today"), body

    def _what(self, reminder: Reminder) -> str:
        if reminder.snoozed and reminder.minutes_until == 0:
            return self.tr("snoozed, was due")
        if reminder.snoozed:
            return self.tr("snoozed, due in {minutes} min").format(minutes=reminder.minutes_until)
        if reminder.kind is Kind.DUE_NOW:
            return self.tr("due now")
        if reminder.block is not None:
            return self._block_phrase(reminder.block, inline=True)
        if reminder.is_event:
            return self.tr("starts in {minutes} min").format(minutes=reminder.minutes_until)
        return self.tr("due in {minutes} min").format(minutes=reminder.minutes_until)

    def _block_window(self, reminder: Reminder) -> str:
        """Describe a block reminder by its window: "This evening ·
        17:00–21:00". A block is a stretch of the day, not a moment to
        count down to."""
        assert reminder.block is not None
        phrase = self._block_phrase(reminder.block, inline=False)
        block_range = self._time_blocks().block_range(reminder.block)
        if block_range is None:
            return phrase
        end = reminder.at + timedelta(minutes=block_range[1] - block_range[0])
        return self.tr("{block} · {start}–{end}").format(
            block=phrase, start=self._time(reminder.at), end=self._time(end)
        )

    def _block_phrase(self, block: str, *, inline: bool) -> str:
        """How a block is referred to on the day it falls: "This
        evening" on its own line, "this evening" within a line."""
        standalone = {
            "early_morning": self.tr("Early this morning"),
            "morning": self.tr("This morning"),
            "late_morning": self.tr("Late this morning"),
            "noon": self.tr("Around noon"),
            "early_afternoon": self.tr("Early this afternoon"),
            "afternoon": self.tr("This afternoon"),
            "late_afternoon": self.tr("Late this afternoon"),
            "early_evening": self.tr("Early this evening"),
            "evening": self.tr("This evening"),
            "late_evening": self.tr("Late this evening"),
            "night": self.tr("Tonight"),
            "late_night": self.tr("Late tonight"),
            "midnight": self.tr("Around midnight"),
        }
        within_line = {
            "early_morning": self.tr("early this morning"),
            "morning": self.tr("this morning"),
            "late_morning": self.tr("late this morning"),
            "noon": self.tr("around noon"),
            "early_afternoon": self.tr("early this afternoon"),
            "afternoon": self.tr("this afternoon"),
            "late_afternoon": self.tr("late this afternoon"),
            "early_evening": self.tr("early this evening"),
            "evening": self.tr("this evening"),
            "late_evening": self.tr("late this evening"),
            "night": self.tr("tonight"),
            "late_night": self.tr("late tonight"),
            "midnight": self.tr("around midnight"),
        }
        phrases = within_line if inline else standalone
        return phrases.get(block, _block_label(block))

    def _due_now(self, item: TodoItem) -> str:
        """The date or time a task has now that it was moved."""
        if item.due_date is None:
            return self.tr("No due date now")
        if item.due_time is not None:
            when = self.tr("{day} at {time}").format(
                day=self._day(item.due_date), time=_format_time(item.due_time, self._time_format())
            )
        elif item.due_time_block:
            when = self.tr("{day}, {block}").format(
                day=self._day(item.due_date), block=_block_label(item.due_time_block).lower()
            )
        else:
            when = self._day(item.due_date)
        if item.due_time is not None and is_event(item):
            return self.tr("Now starts {when}").format(when=when)
        return self.tr("Now due {when}").format(when=when)

    def _day(self, day: date) -> str:
        """A day within a line: "today", "tomorrow", "on Tue, Jan 05"."""
        today = self._clock().date()
        if day == today:
            return self.tr("today")
        if day == today + timedelta(days=1):
            return self.tr("tomorrow")
        shown = day.strftime("%a, %b %d" if day.year == today.year else "%b %d, %Y")
        return self.tr("on {day}").format(day=shown)

    def _capped(self, lines: list[str]) -> str:
        if len(lines) > _MAX_LINES:
            hidden = len(lines) - _MAX_LINES
            lines = [*lines[:_MAX_LINES], self.tr("+{count} more").format(count=hidden)]
        return "\n".join(lines)

    def _time(self, moment: datetime) -> str:
        return _format_time(moment.time(), self._time_format())

    def _title(self, title: str) -> str:
        """An item's text as shown in a notification: a meeting URL is
        dropped, since it is long and cannot be followed from a banner."""
        link = detect_meeting_link(title)
        if link is None:
            return title
        stripped = " ".join(title.replace(link.url, " ").split())
        return stripped or self.tr("{provider} meeting").format(provider=link.provider)


def _block_label(block: str) -> str:
    return block.replace("_", " ").title()
