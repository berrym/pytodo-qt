"""Decide which task notifications are due.

The policy is a pure function of the lists, the settings, the current
time and the record of what has already fired. It has no Qt dependency,
never reads the clock and performs no I/O, so every rule can be
exercised with a fixed ``now``.

Notification kinds:

- **Lead reminder** — a fixed number of minutes before a timed item's
  due time, or before the start of a named time block.
- **Due-now alert** — at the due time of a timed item that is still
  incomplete. By default only deadlines get one; an event (an item with
  an end time or a meeting link) is something already being attended
  when its start arrives.
- **Daily summary** — once per logical day: how many items are due
  today, how many are overdue, and the next item with a time.
- **Evening preview** — once per logical day, off unless switched on:
  how many items are due the next day, and the first with a time.
- **Advance reminder** — a line in the daily summary on the days
  leading up to an item's due date, for items that ask for one. It is
  never a notification of its own.
- **Missed items** — reminders whose moment passed while nothing was
  evaluating (app closed, machine asleep). They are reported once,
  inside the daily summary when it fires in the same evaluation and on
  their own otherwise.

Each timed notification is keyed by item, kind and occurrence (the due
datetime). Rescheduling an item produces a new occurrence and so re-arms
its reminders; completing or deleting it removes it from consideration.

Two things can make a notification wait:

- **Quiet hours** — a daily window, by default overnight, in which the
  summary and the report of missed items are not delivered. Lead
  reminders and due-now alerts are delivered inside it unless the
  settings silence them too.
- **A focus session** — while one is running, the summary and the
  report of missed items wait for it to end. Lead reminders and due-now
  alerts are delivered regardless.

A notification that waits is not recorded as fired, so the first
evaluation after the wait is over produces it from the state of things
at that moment.

Items in private or deleted lists are never considered, not even in
counts: a notification is visible to anyone who can see the screen.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from enum import Enum
from typing import NamedTuple
from uuid import UUID

from .config import AppConfig, TimeBlockConfig
from .meeting_link import detect_meeting_link
from .models import (
    TodoItem,
    TodoList,
    has_just_moved_on,
    occurrence_date,
    occurrences_since,
    recurrence_day_of,
    was_moved_by_hand,
    went_by_undone,
)

# A due-now alert is still worth showing this long after the due time.
# Past that, the moment is reported as missed instead.
STALE_AFTER = timedelta(minutes=10)


class Kind(Enum):
    """The kinds of notification the policy produces."""

    LEAD = "lead"
    DUE_NOW = "due_now"
    SUMMARY = "summary"
    ADVANCE = "advance"
    PREVIEW = "preview"


class DueNowMode(Enum):
    """Which timed items get an alert at their due time."""

    DEADLINES = "deadlines"
    ALL = "all"
    OFF = "off"


class FiredKey(NamedTuple):
    """Identifies one notification that has fired.

    ``item_id`` is the empty string for notifications that are not about
    a single item. ``occurrence`` is an ISO datetime for timed
    notifications and an ISO date for per-day ones.
    """

    item_id: str
    kind: str
    occurrence: str


@dataclass(frozen=True)
class PolicySettings:
    """Tunable behavior of the policy."""

    enabled: bool = True
    summary_enabled: bool = True
    summary_time: time = time(9, 0)
    preview_enabled: bool = False
    preview_time: time = time(20, 0)
    lead_enabled: bool = True
    lead_minutes: int = 15
    due_now: DueNowMode = DueNowMode.DEADLINES
    day_start_hour: int = 0
    quiet_hours_enabled: bool = True
    quiet_start: time = time(22, 0)
    quiet_end: time = time(7, 0)
    """Quiet hours run from ``quiet_start`` up to, not including,
    ``quiet_end``, and may cross midnight."""
    quiet_allow_timed: bool = True
    """Deliver lead reminders and due-now alerts inside quiet hours."""
    hold_during_focus: bool = True


@dataclass(frozen=True)
class Reminder:
    """A lead reminder or due-now alert for one item."""

    item_id: UUID
    title: str
    kind: Kind
    at: datetime
    """The item's due time, or the start of its time block."""
    is_event: bool
    block: str | None
    """The named time block ``at`` was resolved from, if any."""
    minutes_until: int
    """Whole minutes from now until ``at``, rounded up; 0 for due-now."""
    snoozed: bool = False
    """Put off with Snooze on its notification, and back now."""
    completions: int = 0
    """How often the item, if it repeats, had been completed by then."""
    missed: int = 0
    """How many occurrences it had missed while it was at this one."""

    @property
    def key(self) -> FiredKey:
        """The reminder's key in the notification log: by this its
        notification's Snooze puts it off (#60)."""
        return FiredKey(str(self.item_id), self.kind.value, self.at.isoformat(timespec="minutes"))


@dataclass(frozen=True)
class TimedItem:
    """An item and the moment it is anchored to."""

    item_id: UUID
    title: str
    at: datetime
    is_event: bool
    block: str | None


class Snooze(NamedTuple):
    """A reminder put off with Snooze on its notification."""

    until: datetime
    """The moment it comes back, in the same time as ``now``."""
    missed: int | None
    """``Reminder.missed`` of it; None where that is not known."""


class SnoozeForecast(NamedTuple):
    """What comes of a reminder put off now, if nothing is changed."""

    returns: datetime | None
    """When it comes back; None where the item's next occurrence is
    reminded of by then, in its place."""
    sooner: datetime | None
    """The item's next reminder, where that comes first. None as well as
    ``returns`` where quiet hours hold all that is left of the item."""
    quiet: bool
    """Whether it comes back later than asked, as quiet hours end."""


class Standing(Enum):
    """What has become of the occurrence a reminder was about."""

    CURRENT = "current"
    """The item is still at it."""
    UNDONE = "undone"
    """It went by undone: the item moved on to a later one by itself, or
    its end date closed it."""
    DONE = "done"
    """Somebody completed it."""
    MOVED = "moved"
    """Somebody gave the item another date or time, or took it away."""


class AdvanceCadence(Enum):
    """How often an item's advance reminder appears. The values are the
    ones stored in ``TodoItem.reminder_cadence``."""

    NONE = "none"
    ONCE = "once"
    DAILY_UNTIL_DUE = "daily_until_due"


# The fewest and the most days before the due date an advance reminder
# can start.
ADVANCE_DAYS_RANGE = (1, 90)


@dataclass(frozen=True)
class ComingUp:
    """An item whose due date is near enough for its advance reminder."""

    item_id: UUID
    title: str
    due_date: date
    days_until: int
    """Whole logical days from the summary's day to the due date; 1 is tomorrow."""


@dataclass(frozen=True)
class Summary:
    """The once-per-day overview."""

    day: date
    due_today: int
    overdue: int
    """Items whose due date is before ``day``."""
    next_up: TimedItem | None
    """The earliest item still ahead in the day, if any has a time."""
    missed: tuple[TimedItem, ...]
    """Reminders from earlier in the day that were never delivered."""
    coming_up: tuple[ComingUp, ...] = ()
    """Advance reminders: items due on a later day, soonest first."""


@dataclass(frozen=True)
class Preview:
    """The evening look at the next day."""

    day: date
    """The logical day the preview is given on."""
    due_tomorrow: int
    """Items due on the day after ``day``; at least one."""
    first: TimedItem | None
    """The earliest of them with a time, if any has one."""


@dataclass(frozen=True)
class Evaluation:
    """What to deliver now, and what to record as fired.

    ``reminders`` belong in one notification, however many there are.
    ``missed`` is empty whenever ``summary`` is present, because the
    summary carries them. ``summary``, ``missed`` and ``preview`` belong
    in one notification between them.

    ``held_items``, ``held_summary`` and ``held_preview`` describe what
    is waiting for quiet hours or a focus session to end. Nothing held
    is in ``fired``.
    """

    reminders: tuple[Reminder, ...] = ()
    summary: Summary | None = None
    missed: tuple[TimedItem, ...] = ()
    fired: tuple[FiredKey, ...] = ()
    held_items: tuple[TimedItem, ...] = ()
    held_summary: bool = False
    preview: Preview | None = None
    held_preview: bool = False
    snoozes_done: tuple[FiredKey, ...] = ()
    """Snoozed reminders to forget: given now in ``reminders``, or no
    longer about the item as it is."""

    @property
    def has_notifications(self) -> bool:
        return bool(self.reminders or self.summary or self.missed or self.preview)


def settings_from_config(config: AppConfig) -> PolicySettings:
    """Build the policy's settings from the application configuration."""
    notifications = config.notifications
    try:
        due_now = DueNowMode(notifications.due_now)
    except ValueError:
        due_now = DueNowMode.DEADLINES
    return PolicySettings(
        enabled=notifications.enabled,
        summary_enabled=notifications.summary_enabled,
        summary_time=notifications.summary_time,
        preview_enabled=notifications.preview_enabled,
        preview_time=notifications.preview_time,
        lead_enabled=notifications.lead_enabled,
        lead_minutes=notifications.lead_minutes,
        due_now=due_now,
        day_start_hour=config.database.day_start_hour,
        quiet_hours_enabled=notifications.quiet_hours_enabled,
        quiet_start=notifications.quiet_start,
        quiet_end=notifications.quiet_end,
        quiet_allow_timed=notifications.quiet_allow_timed,
        hold_during_focus=notifications.hold_during_focus,
    )


def logical_day(now: datetime, day_start_hour: int) -> date:
    """Return the day ``now`` belongs to, given when a day starts.

    With a day start of 04:00, 02:00 on Tuesday is still Monday.
    """
    if day_start_hour > 0 and now.hour < day_start_hour:
        return now.date() - timedelta(days=1)
    return now.date()


def in_quiet_hours(moment: time, settings: PolicySettings) -> bool:
    """Whether a time of day falls inside the quiet hours.

    The window includes its start and excludes its end. A start later
    than the end crosses midnight. Equal start and end make an empty
    window.
    """
    if not settings.quiet_hours_enabled:
        return False
    start, end = settings.quiet_start, settings.quiet_end
    if start < end:
        return start <= moment < end
    if start > end:
        return moment >= start or moment < end
    return False


def effective_preview_time(settings: PolicySettings) -> time:
    """The time of day the evening preview is given at.

    A preview set for a time inside quiet hours is given one minute
    before they start. The end of quiet hours, where a summary set
    inside them goes, is the morning: a look at tomorrow would arrive
    most of a day early.
    """
    if not in_quiet_hours(settings.preview_time, settings):
        return settings.preview_time
    before_quiet = datetime.combine(date.min + timedelta(days=1), settings.quiet_start)
    return (before_quiet - timedelta(minutes=1)).time()


def is_event(item: TodoItem) -> bool:
    """Whether an item is something attended over a span.

    An item with an end time or a recognized meeting link is an event;
    any other timed item is a deadline.
    """
    return item.due_time_end is not None or detect_meeting_link(item.reminder) is not None


def anchor_for(item: TodoItem, time_blocks: TimeBlockConfig) -> tuple[datetime, str | None] | None:
    """Return the moment an item's reminders are measured from.

    A timed item is anchored to its due time. An item with only a named
    time block is anchored to the start of that block; the block name is
    returned alongside. An explicit time takes precedence over a block.
    Date-only items, and items whose block cannot be resolved, have no
    anchor.
    """
    if item.due_date is None:
        return None
    if item.due_time is not None:
        return datetime.combine(item.due_date, item.due_time), None
    if item.due_time_block:
        block_range = time_blocks.block_range(item.due_time_block)
        if block_range is not None:
            midnight = datetime.combine(item.due_date, time.min)
            return midnight + timedelta(minutes=block_range[0]), item.due_time_block
    return None


def advance_reminder_for(item: TodoItem, day: date) -> ComingUp | None:
    """Return the advance reminder an item calls for on a given day.

    An item asks for one with ``remind_before_days`` of at least 1 and a
    cadence of once or daily-until-due. The reminder applies from that
    many days before the due date through the day before it; on the due
    date itself the item is counted as due today instead.
    """
    if item.due_date is None or item.remind_before_days < 1:
        return None
    if item.reminder_cadence not in (
        AdvanceCadence.ONCE.value,
        AdvanceCadence.DAILY_UNTIL_DUE.value,
    ):
        return None
    days_until = (item.due_date - day).days
    if not 1 <= days_until <= item.remind_before_days:
        return None
    return ComingUp(item.id, item.reminder, item.due_date, days_until)


def _to_ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def _edited_since(item: TodoItem, moment: datetime) -> bool:
    """Whether someone changed the item after ``moment``. A repeating
    item's move to today's occurrence is not such a change: a reminder
    whose time was before the move is still owed."""
    return item.updated_at > _to_ms(moment) and not has_just_moved_on(item)


def _eligible_items(lists: Iterable[TodoList]) -> Iterable[TodoItem]:
    for todo_list in lists:
        if todo_list.deleted or todo_list.private:
            continue
        for item in todo_list.active_items():
            if not item.complete and item.due_date is not None:
                yield item


def _leaves_its_day(item: TodoItem, now: datetime) -> bool:
    """Whether a repeating item is still at an earlier day's occurrence,
    which it leaves for a later one when the items are moved on. One
    repeating by the minute stays at each until the next has come, which
    has an alert of its own."""
    return (
        item.is_recurring
        and item.recurrence_type != "minutely"
        and item.due_date is not None
        and item.due_date < now.date()
    )


def _next_by_the_minute(item: TodoItem, anchor: datetime) -> datetime | None:
    """When an item repeating by the minute comes up after ``anchor``."""
    if item.recurrence_type != "minutely":
        return None
    following = anchor + timedelta(minutes=max(1, item.recurrence_interval))
    end = item.recurrence_end_date
    return None if end is not None and following.date() > end else following


def _kinds_for(item: TodoItem, block: str | None, settings: PolicySettings) -> tuple[bool, bool]:
    """Whether an item gets a lead reminder, and whether it gets a due-now
    alert. ``block`` is the named time block it is anchored to, if any."""
    # A sub-daily repeat is its own reminder; warning ahead of each
    # one would double the volume for nothing.
    lead = settings.lead_enabled and item.recurrence_type != "minutely"
    # A block is a window, not a cutoff, so it gets no due-now alert.
    due_now = block is None and (
        settings.due_now is DueNowMode.ALL
        or (settings.due_now is DueNowMode.DEADLINES and not is_event(item))
    )
    return lead, due_now


def _to_the_minute(moment: datetime) -> datetime:
    """A moment as the reminder keys give it."""
    return moment.replace(second=0, microsecond=0)


def standing_of(
    item: TodoItem,
    occurrence: datetime,
    completions: int,
    missed: int,
    time_blocks: TimeBlockConfig,
) -> Standing:
    """What has become of the occurrence a reminder was about: the one of
    its key. ``completions`` and ``missed`` are those of the reminder."""
    anchored = anchor_for(item, time_blocks)
    if anchored is None:
        return Standing.DONE if item.complete else Standing.MOVED
    at = _to_the_minute(anchored[0])
    if went_by_undone(item, occurrence, at, missed):
        return Standing.UNDONE
    if occurrences_since(item, occurrence, at) and item.recurrence_count > completions:
        return Standing.DONE
    if item.complete:
        return Standing.DONE
    if was_moved_by_hand(item, occurrence, at, missed):
        return Standing.MOVED
    return Standing.CURRENT


def _snoozed_about(
    item: TodoItem,
    key: FiredKey,
    missed: int | None,
    settings: PolicySettings,
    now: datetime,
    time_blocks: TimeBlockConfig,
) -> TimedItem | None:
    """The item and the moment a snoozed reminder is about, or None where
    it is no longer about the item as it is.

    An item that left the moment undone, moving on by itself, is still
    reminded of it, until the first reminder of the one it is at now.
    """
    anchored = anchor_for(item, time_blocks)
    if anchored is None:
        return None
    anchor, block = anchored
    lead, due_now = _kinds_for(item, block, settings)
    if not (lead if key.kind == Kind.LEAD.value else due_now):
        return None
    timed = TimedItem(item.id, item.reminder, anchor, is_event(item), block)
    if not item.complete and key.occurrence == anchor.isoformat(timespec="minutes"):
        return timed
    occurrence, at = datetime.fromisoformat(key.occurrence), _to_the_minute(anchor)
    if missed is None or not went_by_undone(item, occurrence, at, missed):
        return None
    left = occurrences_since(item, occurrence, at)
    first = anchor - timedelta(minutes=settings.lead_minutes) if lead else anchor
    if left > 1 or (left == 1 and (item.complete or now >= first)):
        return None
    return replace(timed, at=occurrence)


def _after_quiet(moment: datetime, settings: PolicySettings) -> datetime:
    """When a timed reminder of ``moment`` is given: then, or as the quiet
    hours that hold it end."""
    if settings.quiet_allow_timed or not in_quiet_hours(moment.time(), settings):
        return moment
    end = datetime.combine(moment.date(), settings.quiet_end)
    return end if end > moment else end + timedelta(days=1)


def _following_reminder(
    item: TodoItem, anchor: datetime, settings: PolicySettings, lead: bool, due_now: bool
) -> datetime | None:
    """When an open item is first reminded of the occurrence after the one
    of ``anchor``, or None where there is none."""
    if item.due_date is None or item.recurrence_type is None:
        return None
    times, end = item.recurrence_end_count, item.recurrence_end_date
    if times is not None and item.recurrence_count >= times:
        return None
    if item.recurrence_type == "minutely":
        return _next_by_the_minute(item, anchor) if due_now else None
    day = occurrence_date(
        item.due_date, item.recurrence_type, item.recurrence_interval, 1, recurrence_day_of(item)
    )
    if end is not None and day > end:
        return None
    following = datetime.combine(day, anchor.time())
    if lead:
        # The item is not at it before that day begins.
        return max(
            datetime.combine(day, time.min), following - timedelta(minutes=settings.lead_minutes)
        )
    return following if due_now else None


def _ends_by_the_minute(item: TodoItem, start: datetime, moment: datetime) -> bool:
    """Whether an item repeating by the minute, with an occurrence at
    ``start``, is closed by its end date at ``moment``: the first
    occurrence after that date has come."""
    if item.recurrence_type != "minutely" or item.recurrence_end_date is None:
        return False
    step = timedelta(minutes=max(1, item.recurrence_interval))
    latest = start + step * ((moment - start) // step)
    return latest.date() > item.recurrence_end_date


def forecast_snooze(
    item: TodoItem,
    key: FiredKey,
    snooze: Snooze,
    settings: PolicySettings,
    now: datetime,
    time_blocks: TimeBlockConfig,
) -> SnoozeForecast | None:
    """What comes of putting the reminder ``key`` off now, by the rules of
    ``evaluate``; None where it would not come back: reminders are off, or
    it is no longer about the item as it is."""
    timed = _snoozed_about(item, key, snooze.missed, settings, now, time_blocks)
    anchored = anchor_for(item, time_blocks)
    if not settings.enabled or timed is None or anchored is None:
        return None
    anchor, block = anchored
    lead, due_now = _kinds_for(item, block, settings)
    own = following = None
    if item.complete:
        pass  # Closed by its end date: nothing more comes.
    elif timed.at == anchor:
        own = anchor if due_now and now < anchor else None
        following = _following_reminder(item, anchor, settings, lead, due_now)
    else:
        following = anchor - timedelta(minutes=settings.lead_minutes) if lead else anchor
    returns = _after_quiet(snooze.until, settings)
    quiet = returns != snooze.until
    sooner = None
    if own is not None and (own := _after_quiet(own, settings)) < returns:
        sooner = own
    if following is not None and (given := _after_quiet(following, settings)) <= returns:
        if given > following and _ends_by_the_minute(item, following, given):
            given = None
        return SnoozeForecast(None, sooner or given, False)
    return SnoozeForecast(returns, sooner, quiet)


def evaluate(
    lists: Iterable[TodoList],
    settings: PolicySettings,
    now: datetime,
    fired: Collection[tuple[str, str, str]],
    time_blocks: TimeBlockConfig,
    *,
    focus_active: bool = False,
    snoozed: Mapping[tuple[str, str, str], Snooze] | None = None,
    leaving: bool = False,
) -> Evaluation:
    """Work out which notifications are due at ``now``.

    With ``leaving``, only those of the repeating items about to move on
    from an earlier day's occurrence: asked before they are moved, so that
    an alert from just before midnight is not lost. The summary, the
    preview and the snoozes are left to the evaluation after it.

    ``fired`` is the set of keys already recorded. The returned
    ``Evaluation.fired`` lists the keys this evaluation consumed; they
    must be recorded so the same notification is not produced again.

    ``snoozed`` holds the reminders put off with Snooze, by key. One whose
    moment has come is a reminder again, held by quiet hours as any
    timed reminder is. One that no longer matches its item (done,
    deleted, rescheduled, or no longer the kind of reminder it was) is
    dropped. Both are in ``Evaluation.snoozes_done``. A repeating item
    that has moved on by itself, as a daily one does at midnight, still
    matches until its next reminder is due.

    ``focus_active`` is whether a focus session is running: a focus
    timer in its work phase, or a running stopwatch. A paused session
    and a break do not count.
    """
    if not settings.enabled:
        return Evaluation()
    if leaving:
        settings = replace(settings, summary_enabled=False, preview_enabled=False)
        snoozed = None
    lists = list(lists)  # Gone through again for the snoozes

    quiet = in_quiet_hours(now.time(), settings)
    # The summary and the report of missed items wait.
    digests_held = quiet or (settings.hold_during_focus and focus_active)
    # Lead reminders and due-now alerts wait as well.
    timed_held = quiet and not settings.quiet_allow_timed

    day = logical_day(now, settings.day_start_hour)
    day_start = datetime.combine(day, time(settings.day_start_hour))
    day_end = day_start + timedelta(days=1)
    tomorrow = day + timedelta(days=1)
    lead = timedelta(minutes=settings.lead_minutes)

    reminders: list[Reminder] = []
    missed: list[TimedItem] = []
    held: list[TimedItem] = []
    coming_up: list[ComingUp] = []
    advance_keys: list[FiredKey] = []
    newly_fired: list[FiredKey] = []
    due_today = 0
    overdue = 0
    due_tomorrow = 0
    next_up: TimedItem | None = None
    first_tomorrow: TimedItem | None = None

    for item in _eligible_items(lists):
        assert item.due_date is not None  # narrowed by _eligible_items
        if leaving and not _leaves_its_day(item, now):
            continue
        if item.due_date == day:
            due_today += 1
        elif item.due_date < day:
            overdue += 1
        else:
            if item.due_date == tomorrow:
                due_tomorrow += 1
            advance = advance_reminder_for(item, day)
            if advance is not None:
                # "Once" means the first summary in the window, which is
                # not necessarily the window's first day: the summary may
                # not have been given then. The key carries the due
                # date, so a rescheduled item is reminded again.
                advance_key = FiredKey(str(item.id), Kind.ADVANCE.value, item.due_date.isoformat())
                once = item.reminder_cadence == AdvanceCadence.ONCE.value
                if not (once and advance_key in fired):
                    coming_up.append(advance)
                    if once:
                        advance_keys.append(advance_key)

        anchored = anchor_for(item, time_blocks)
        if anchored is None:
            continue
        anchor, block = anchored
        event = is_event(item)
        timed = TimedItem(item.id, item.reminder, anchor, event, block)
        if item.due_date == tomorrow and (first_tomorrow is None or anchor < first_tomorrow.at):
            first_tomorrow = timed

        occurrence = anchor.isoformat(timespec="minutes")
        lead_key = FiredKey(str(item.id), Kind.LEAD.value, occurrence)
        due_key = FiredKey(str(item.id), Kind.DUE_NOW.value, occurrence)
        lead_applies, due_applies = _kinds_for(item, block, settings)
        lead_at = anchor - lead

        if now < anchor:
            if anchor < day_end and (next_up is None or anchor < next_up.at):
                next_up = timed
            if lead_applies and lead_key not in fired and now >= lead_at:
                # An item created or edited inside its own lead window
                # was just handled; reminding about it at once is noise.
                wanted = not _edited_since(item, lead_at)
                if timed_held:
                    if wanted:
                        held.append(timed)
                    continue
                newly_fired.append(lead_key)
                if wanted:
                    minutes_until = math.ceil((anchor - now).total_seconds() / 60)
                    reminders.append(
                        Reminder(
                            item.id,
                            item.reminder,
                            Kind.LEAD,
                            anchor,
                            event,
                            block,
                            minutes_until,
                            completions=item.recurrence_count,
                            missed=item.missed_recurrences,
                        )
                    )
            continue

        # The anchor has passed.
        following = _next_by_the_minute(item, anchor)
        if (
            following is not None
            and now < following < day_end
            and (next_up is None or following < next_up.at)
        ):
            next_up = replace(timed, at=following)
        age = now - anchor
        if age > STALE_AFTER and anchor < day_start:
            # An earlier day's item: it is simply overdue, and the
            # summary's count covers it.
            continue

        if due_applies and due_key not in fired:
            # Edited after it came due: nothing to announce.
            edited_since = _edited_since(item, anchor)
            fresh = age <= STALE_AFTER
            if not edited_since and (timed_held or (digests_held and not fresh)):
                held.append(timed)
                continue
            newly_fired.append(due_key)
            if lead_applies and lead_key not in fired:
                newly_fired.append(lead_key)
            if edited_since:
                pass
            elif fresh:
                reminders.append(
                    Reminder(
                        item.id,
                        item.reminder,
                        Kind.DUE_NOW,
                        anchor,
                        event,
                        block,
                        0,
                        completions=item.recurrence_count,
                        missed=item.missed_recurrences,
                    )
                )
            else:
                missed.append(timed)
        elif not due_applies and lead_applies and lead_key not in fired:
            # No alert is due at the anchor itself, and the lead reminder
            # never went out.
            wanted = not _edited_since(item, lead_at)
            if wanted and digests_held:
                held.append(timed)
                continue
            newly_fired.append(lead_key)
            if wanted:
                missed.append(timed)

    snoozes_done: list[FiredKey] = []
    reminded = {r.item_id for r in reminders}
    # Completed ones too: one closed by its end date was left undone.
    items = {
        str(item.id): item
        for todo_list in (lists if snoozed else ())
        if not (todo_list.deleted or todo_list.private)
        for item in todo_list.active_items()
    }
    for raw_key, snooze in (snoozed or {}).items():
        key = FiredKey(*raw_key)
        item = items.get(key.item_id)
        timed = None
        if item is not None:
            timed = _snoozed_about(item, key, snooze.missed, settings, now, time_blocks)
        if item is None or timed is None or (item.id in reminded and now >= snooze.until):
            # Not about the item as it is now; or the item has a
            # reminder of its own in this very notification.
            snoozes_done.append(key)
            continue
        if now < snooze.until or timed_held:
            continue
        snoozes_done.append(key)
        reminded.add(timed.item_id)
        minutes_until = max(0, math.ceil((timed.at - now).total_seconds() / 60))
        reminders.append(
            Reminder(
                timed.item_id,
                timed.title,
                Kind(key.kind),
                timed.at,
                timed.is_event,
                timed.block,
                minutes_until,
                snoozed=True,
                completions=item.recurrence_count,
                missed=item.missed_recurrences if snooze.missed is None else snooze.missed,
            )
        )

    reminders.sort(key=lambda r: (r.at, r.title))
    missed.sort(key=lambda m: (m.at, m.title))
    held.sort(key=lambda h: (h.at, h.title))
    coming_up.sort(key=lambda c: (c.due_date, c.title))

    summary: Summary | None = None
    held_summary = False
    summary_key = FiredKey("", Kind.SUMMARY.value, day.isoformat())
    if settings.summary_enabled and summary_key not in fired:
        summary_time = settings.summary_time
        if in_quiet_hours(summary_time, settings):
            # A summary set for a time inside quiet hours is given when
            # they end, on the same logical day. Waiting out the window
            # instead would lose a late-evening summary altogether: the
            # day would be over before the window was.
            summary_time = settings.quiet_end
        summary_at = datetime.combine(day, summary_time)
        if summary_time.hour < settings.day_start_hour:
            # A summary time before the day's start falls on the next
            # calendar date of the same logical day.
            summary_at += timedelta(days=1)
        if now >= summary_at:
            if digests_held:
                held_summary = bool(due_today or overdue or held or coming_up)
            else:
                newly_fired.append(summary_key)
                if due_today or overdue or missed or coming_up:
                    summary = Summary(
                        day, due_today, overdue, next_up, tuple(missed), tuple(coming_up)
                    )
                    missed = []
                    # Recorded only now that the summary carrying them
                    # is given; a held summary leaves them unrecorded.
                    newly_fired.extend(advance_keys)

    preview: Preview | None = None
    held_preview = False
    preview_key = FiredKey("", Kind.PREVIEW.value, day.isoformat())
    if settings.preview_enabled and preview_key not in fired:
        preview_time = effective_preview_time(settings)
        preview_at = datetime.combine(day, preview_time)
        if preview_time.hour < settings.day_start_hour:
            preview_at += timedelta(days=1)
        if now >= preview_at:
            if digests_held:
                held_preview = due_tomorrow > 0
            else:
                newly_fired.append(preview_key)
                if due_tomorrow:
                    preview = Preview(day, due_tomorrow, first_tomorrow)

    return Evaluation(
        reminders=tuple(reminders),
        summary=summary,
        missed=tuple(missed),
        fired=tuple(newly_fired),
        held_items=tuple(held),
        held_summary=held_summary,
        preview=preview,
        held_preview=held_preview,
        snoozes_done=tuple(snoozes_done),
    )
