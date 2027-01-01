"""Tests for pytodo_qt.core.nlp_parser.

Pure Python tests — no Qt dependency required.
All date-dependent tests use the ``today`` parameter for deterministic results.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import pytest

from pytodo_qt.core.config import TimeBlockConfig
from pytodo_qt.core.nlp_parser import EntityKind, parse

# Fixed "today" for all tests that need deterministic dates.
# Wednesday, 2026-03-11
TODAY = date(2026, 3, 11)
NOW = datetime.combine(TODAY, time(9, 30, 45))


# ---------------------------------------------------------------------------
# TestDateParsing
# ---------------------------------------------------------------------------


class TestDateParsing:
    """Date extraction from natural language."""

    def test_today(self) -> None:
        r = parse("finish report today", today=TODAY)
        assert r.due_date == TODAY
        assert r.reminder == "finish report"

    def test_tomorrow(self) -> None:
        r = parse("call dentist tomorrow", today=TODAY)
        assert r.due_date == date(2026, 3, 12)
        assert r.reminder == "call dentist"

    def test_yesterday(self) -> None:
        r = parse("log hours yesterday", today=TODAY)
        assert r.due_date == date(2026, 3, 10)

    def test_day_name_future(self) -> None:
        # TODAY is Wednesday; Friday is 2 days ahead
        r = parse("submit PR Friday", today=TODAY)
        assert r.due_date == date(2026, 3, 13)

    def test_day_name_same_day_goes_next_week(self) -> None:
        # TODAY is Wednesday; "Wednesday" means next Wednesday
        r = parse("standup Wednesday", today=TODAY)
        assert r.due_date == date(2026, 3, 18)

    def test_day_name_abbreviation(self) -> None:
        r = parse("meeting Fri", today=TODAY)
        assert r.due_date == date(2026, 3, 13)

    @pytest.mark.parametrize(
        ("text", "reminder"),
        [
            ("we have to buy milk", "buy milk"),
            ("we need to call bob", "call bob"),
            ("we should go", "go"),
            ("Do we need milk?", "Do we need milk?"),
            ("call (We)", "call (We)"),
        ],
    )
    def test_we_is_not_wednesday(self, text: str, reminder: str) -> None:
        result = parse(text, now=NOW)
        assert result.reminder == reminder
        assert result.due_date is None
        assert not any(span.kind == EntityKind.DATE for span in result.spans)

    @pytest.mark.parametrize("word", ["mo", "tu", "we", "th", "fr", "sa", "su"])
    def test_two_letters_do_not_name_a_weekday(self, word: str) -> None:
        text = f"call {word}"
        result = parse(text, now=NOW)
        assert result.reminder == text
        assert result.due_date is None

    def test_we_beside_a_fallback_date_stays_in_the_name(self) -> None:
        text = "tickets for WE 5.4.2027"
        result = parse(text, now=NOW)
        assert result.reminder == "tickets for WE"
        assert result.due_date == date(2027, 5, 4)
        (span,) = result.spans
        assert span.kind == EntityKind.DATE
        assert text[span.start : span.end] == "5.4.2027"

    @pytest.mark.parametrize(
        ("text", "reminder", "due", "clock"),
        [
            ("we should go Wed", "go", date(2026, 3, 18), None),
            ("we meet at 3pm", "we meet", TODAY, time(15)),
            ("meet in 2 mo", "meet", date(2026, 5, 11), None),
            ("party 4 th of july", "party", date(2026, 7, 4), None),
            ("party 4 th july", "party", date(2026, 7, 4), None),
            ("dinner 25 th of december", "dinner", date(2026, 12, 25), None),
            ("rent 15 th april 2027", "rent", date(2027, 4, 15), None),
            ("party 4-th of july", "party", date(2026, 7, 4), None),
            ("party 4-th july", "party", date(2026, 7, 4), None),
            ("dinner 25-th of december", "dinner", date(2026, 12, 25), None),
            ("rent 15-th april 2027", "rent", date(2027, 4, 15), None),
            ("party 4, th of july", "party", date(2026, 7, 4), None),
            ("party 4\tth of july", "party", date(2026, 7, 4), None),
            ("party 4\nth of july", "party", date(2026, 7, 4), None),
        ],
    )
    def test_short_words_leave_real_dates_and_times_intact(
        self, text: str, reminder: str, due: date, clock: time | None
    ) -> None:
        result = parse(text, now=NOW)
        assert (result.reminder, result.due_date, result.due_time) == (reminder, due, clock)

    def test_next_day_name(self) -> None:
        # "next Friday" = Friday after the upcoming one
        r = parse("meet Sarah next Friday", today=TODAY)
        assert r.due_date == date(2026, 3, 20)

    def test_next_week(self) -> None:
        r = parse("review code next week", today=TODAY)
        assert r.due_date == date(2026, 3, 18)

    def test_next_month(self) -> None:
        r = parse("renew license next month", today=TODAY)
        assert r.due_date == date(2026, 4, 11)

    def test_in_n_days(self) -> None:
        r = parse("follow up in 3 days", today=TODAY)
        assert r.due_date == date(2026, 3, 14)

    def test_in_n_weeks(self) -> None:
        r = parse("review in 2 weeks", today=TODAY)
        assert r.due_date == date(2026, 3, 25)

    def test_in_n_months(self) -> None:
        r = parse("check back in 3 months", today=TODAY)
        assert r.due_date == date(2026, 6, 11)

    def test_month_day_current_year(self) -> None:
        # March 20 hasn't passed yet (today is March 11)
        r = parse("submit by March 20", today=TODAY)
        assert r.due_date == date(2026, 3, 20)

    def test_month_day_next_year_when_passed(self) -> None:
        # January 5 already passed
        r = parse("renew January 5", today=TODAY)
        assert r.due_date == date(2027, 1, 5)

    def test_month_day_with_year(self) -> None:
        r = parse("deadline January 1 2027", today=TODAY)
        assert r.due_date == date(2027, 1, 1)

    def test_month_abbreviation(self) -> None:
        r = parse("submit by Mar 20", today=TODAY)
        assert r.due_date == date(2026, 3, 20)

    def test_month_day_with_comma(self) -> None:
        r = parse("submit by March 20, 2027", today=TODAY)
        assert r.due_date == date(2027, 3, 20)

    def test_iso_date(self) -> None:
        r = parse("due 2026-03-15", today=TODAY)
        assert r.due_date == date(2026, 3, 15)

    def test_slash_date_mm_dd(self) -> None:
        r = parse("due 3/15", today=TODAY)
        assert r.due_date == date(2026, 3, 15)

    def test_slash_date_mm_dd_yyyy(self) -> None:
        r = parse("due 3/15/2026", today=TODAY)
        assert r.due_date == date(2026, 3, 15)

    def test_prefix_due(self) -> None:
        r = parse("finish report due tomorrow", today=TODAY)
        assert r.due_date == date(2026, 3, 12)
        assert "due" not in r.reminder.lower()

    def test_prefix_by(self) -> None:
        r = parse("finish report by Friday", today=TODAY)
        assert r.due_date == date(2026, 3, 13)
        assert "by" not in r.reminder.lower()

    def test_prefix_on(self) -> None:
        r = parse("meeting on Friday", today=TODAY)
        assert r.due_date == date(2026, 3, 13)

    def test_prefix_before(self) -> None:
        r = parse("submit before Friday", today=TODAY)
        assert r.due_date == date(2026, 3, 13)

    def test_invalid_date_feb_30_falls_through(self) -> None:
        r = parse("remember February 30", today=TODAY)
        # Feb 30 is invalid — text stays as reminder
        assert r.due_date is None
        assert "February 30" in r.reminder

    def test_last_date_wins(self) -> None:
        r = parse("schedule for tomorrow actually Friday", today=TODAY)
        assert r.due_date == date(2026, 3, 13)

    def test_leap_year_feb_29(self) -> None:
        r = parse("event February 29", today=date(2024, 1, 1))
        assert r.due_date == date(2024, 2, 29)

    def test_day_name_case_insensitive(self) -> None:
        r = parse("submit FRIDAY", today=TODAY)
        assert r.due_date == date(2026, 3, 13)

    def test_in_1_day(self) -> None:
        r = parse("do this in 1 day", today=TODAY)
        assert r.due_date == date(2026, 3, 12)


# ---------------------------------------------------------------------------
# TestTimeParsing
# ---------------------------------------------------------------------------


class TestTimeParsing:
    """Time extraction from natural language."""

    def test_at_hh_mm_24h(self) -> None:
        r = parse("meeting at 14:30", today=TODAY)
        assert r.due_time == time(14, 30)

    def test_at_hh_mm_am(self) -> None:
        r = parse("call at 9:30am", today=TODAY)
        assert r.due_time == time(9, 30)

    def test_at_hh_mm_pm(self) -> None:
        r = parse("call at 2:30pm", today=TODAY)
        assert r.due_time == time(14, 30)

    def test_at_h_pm(self) -> None:
        r = parse("lunch at 1pm", today=TODAY)
        assert r.due_time == time(13, 0)

    def test_by_hh_mm(self) -> None:
        r = parse("finish by 17:00", today=TODAY)
        assert r.due_time == time(17, 0)

    def test_noon(self) -> None:
        r = parse("lunch at noon", today=TODAY)
        assert r.due_time == time(12, 0)

    def test_midnight(self) -> None:
        r = parse("deploy at midnight", today=TODAY)
        assert r.due_time == time(0, 0)

    def test_morning(self) -> None:
        r = parse("run tomorrow morning", today=TODAY)
        assert r.due_time_block == "morning"
        assert r.due_time is None

    def test_afternoon(self) -> None:
        r = parse("meet Tuesday afternoon", today=TODAY)
        assert r.due_time_block == "afternoon"
        assert r.due_time is None

    def test_evening(self) -> None:
        r = parse("dinner Friday evening", today=TODAY)
        assert r.due_time_block == "evening"
        assert r.due_time is None

    def test_eod(self) -> None:
        r = parse("submit eod", today=TODAY)
        assert r.due_time == time(17, 0)

    def test_end_of_day(self) -> None:
        r = parse("submit end of day", today=TODAY)
        assert r.due_time == time(17, 0)

    def test_time_without_date_still_captured(self) -> None:
        r = parse("meeting at 3pm", today=TODAY)
        assert r.due_time == time(15, 0)
        # A time alone means its next occurrence; the date is marked as
        # inferred rather than written.
        assert r.due_date == TODAY
        assert r.due_date_inferred

    def test_at_the_office_not_matched(self) -> None:
        r = parse("meeting at the office", today=TODAY)
        assert r.due_time is None
        assert "at the office" in r.reminder

    def test_12pm_is_noon(self) -> None:
        r = parse("event at 12pm", today=TODAY)
        assert r.due_time == time(12, 0)

    def test_12am_is_midnight(self) -> None:
        r = parse("event at 12am", today=TODAY)
        assert r.due_time == time(0, 0)


# ---------------------------------------------------------------------------
# TestPriorityParsing
# ---------------------------------------------------------------------------


class TestPriorityParsing:
    """Priority extraction."""

    def test_p1(self) -> None:
        r = parse("fix crash p1", today=TODAY)
        assert r.priority == 1
        assert r.reminder == "fix crash"

    def test_p2(self) -> None:
        r = parse("update docs p2", today=TODAY)
        assert r.priority == 2

    def test_p3(self) -> None:
        r = parse("clean up logs p3", today=TODAY)
        assert r.priority == 3

    def test_single_exclamation(self) -> None:
        r = parse("fix crash !", today=TODAY)
        assert r.priority == 1

    def test_double_exclamation(self) -> None:
        r = parse("fix crash !!", today=TODAY)
        assert r.priority == 1

    def test_triple_exclamation(self) -> None:
        r = parse("fix crash !!!", today=TODAY)
        assert r.priority == 1

    def test_high_priority(self) -> None:
        r = parse("fix crash high priority", today=TODAY)
        assert r.priority == 1

    def test_low_priority(self) -> None:
        r = parse("refactor low priority", today=TODAY)
        assert r.priority == 3

    def test_urgent(self) -> None:
        r = parse("deploy fix urgent", today=TODAY)
        assert r.priority == 1

    def test_last_priority_wins(self) -> None:
        r = parse("fix bug p1 p3", today=TODAY)
        assert r.priority == 3

    def test_p1ckup_not_matched(self) -> None:
        r = parse("tell John p1ckup the car", today=TODAY)
        assert r.priority is None
        assert "p1ckup" in r.reminder


# ---------------------------------------------------------------------------
# TestTagParsing
# ---------------------------------------------------------------------------


class TestTagParsing:
    """Tag extraction."""

    def test_at_tag(self) -> None:
        r = parse("call plumber @home", today=TODAY)
        assert r.tags == ["@home"]
        assert r.reminder == "call plumber"

    def test_hash_tag_converted(self) -> None:
        r = parse("deploy #release", today=TODAY)
        assert r.tags == ["@release"]

    def test_multiple_tags(self) -> None:
        r = parse("fix bug @work #urgent", today=TODAY)
        assert "@work" in r.tags
        assert "@urgent" in r.tags
        assert len(r.tags) == 2

    def test_hyphenated_tag(self) -> None:
        r = parse("task @long-term", today=TODAY)
        assert r.tags == ["@long-term"]

    def test_email_not_matched(self) -> None:
        r = parse("email user@example.com", today=TODAY)
        assert r.tags == []
        assert "user@example.com" in r.reminder

    def test_tag_with_numbers(self) -> None:
        r = parse("task @sprint3", today=TODAY)
        assert r.tags == ["@sprint3"]

    def test_duplicate_tags_deduplicated(self) -> None:
        r = parse("task @work @work", today=TODAY)
        assert r.tags == ["@work"]

    def test_tag_case_preserved(self) -> None:
        r = parse("task @Work", today=TODAY)
        assert r.tags == ["@Work"]

    def test_hash_and_at_mixed(self) -> None:
        r = parse("task @home #shopping", today=TODAY)
        assert "@home" in r.tags
        assert "@shopping" in r.tags

    def test_tag_at_start(self) -> None:
        r = parse("@urgent fix the build", today=TODAY)
        assert r.tags == ["@urgent"]
        assert r.reminder == "fix the build"


# ---------------------------------------------------------------------------
# TestRecurrenceParsing
# ---------------------------------------------------------------------------


class TestRecurrenceParsing:
    """Recurrence extraction."""

    def test_every_day(self) -> None:
        r = parse("take pills every day", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.recurrence_interval == 1

    def test_daily(self) -> None:
        r = parse("standup daily", today=TODAY)
        assert r.recurrence_type == "daily"

    def test_every_n_days(self) -> None:
        r = parse("water plants every 3 days", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.recurrence_interval == 3

    def test_every_week(self) -> None:
        r = parse("review every week", today=TODAY)
        assert r.recurrence_type == "weekly"

    def test_weekly(self) -> None:
        r = parse("review weekly", today=TODAY)
        assert r.recurrence_type == "weekly"

    @pytest.mark.parametrize(
        ("when", "days"),
        [
            ("every monday", 5),
            ("every Wed", 0),
            ("every wednesday", 0),
            ("every thursday", 1),
            ("every tuesday", 6),
            ("every frday", 2),
        ],
    )
    def test_every_named_day_starts_on_or_after_today(self, when: str, days: int) -> None:
        r = parse(f"gym {when} at 6pm", today=TODAY)
        assert (r.reminder, r.due_time) == ("gym", time(18))
        assert (r.recurrence_type, r.recurrence_interval) == ("weekly", 1)
        assert r.due_date == TODAY + timedelta(days=days)

    @pytest.mark.parametrize("prefix", ["starting", "from", "starting on", "starting from"])
    @pytest.mark.parametrize("start", ["jan 5", "jan 11", "tuesday"])
    def test_first_monday_from_a_start_date(self, prefix: str, start: str) -> None:
        r = parse(f"gym every monday {prefix} {start}", today=date(2026, 12, 30))
        assert (r.reminder, r.due_date) == ("gym", date(2027, 1, 11))
        assert [s.display for s in r.spans if s.kind == EntityKind.DATE] == ["Jan 11, 2027"]

    @pytest.mark.parametrize(
        ("when", "days"),
        [("at 6pm", 7), ("morning", 7), ("at 9pm", 0), ("", 0)],
    )
    def test_named_weekday_skips_a_time_that_has_passed(self, when: str, days: int) -> None:
        now = datetime(2026, 12, 28, 20)
        r = parse(f"gym every monday {when}", now=now, time_blocks=TimeBlockConfig())
        assert r.due_date == now.date() + timedelta(days=days)

    def test_named_weekday_length_starts_on_the_first_occurrence(self) -> None:
        r = parse("gym every monday for 3 months", today=date(2026, 12, 27))
        assert (r.due_date, r.recurrence_end_date) == (date(2026, 12, 28), date(2027, 3, 27))
        assert r.recurrence_end_count is None
        assert "until 2027-03-27" in [s.display for s in r.spans]

    def test_a_later_frequency_replaces_the_weekday_too(self) -> None:
        r = parse("gym every monday daily", today=TODAY)
        assert r.recurrence_type == "daily"
        assert [s.display for s in r.spans if s.kind == EntityKind.RECURRENCE] == ["Daily"]

    @pytest.mark.parametrize(
        ("when", "name", "due_time", "end_date"),
        [
            ("Monday and Thursday", "gym and Thursday", None, None),
            ("monday, wednesday and friday", "gym, wednesday and friday", None, None),
            ("monday or friday", "gym or friday", None, None),
            ("mon and thu at 6pm", "gym and thu", time(18), None),
            ("monday and thursday for 3 months", "gym and thursday", None, date(2027, 4, 3)),
            ("monday and on thursday", "gym and on thursday", None, None),
            ("monday, on thursday at 6pm", "gym, on thursday", time(18), None),
        ],
    )
    def test_first_weekday_repeats_and_the_others_stay_in_the_name(
        self, when: str, name: str, due_time: time | None, end_date: date | None
    ) -> None:
        r = parse(f"gym every {when}", today=date(2026, 12, 30))
        assert (r.reminder, r.due_date) == (name, date(2027, 1, 4))
        assert (r.recurrence_type, r.recurrence_interval) == ("weekly", 1)
        assert (r.due_time, r.recurrence_end_date) == (due_time, end_date)

    @pytest.mark.parametrize(
        ("when", "weeks", "label"),
        [
            ("each monday", 1, "Every Monday"),
            ("on mondays", 1, "Every Monday"),
            ("weekly on mondays", 1, "Every Monday"),
            ("every 1 monday", 1, "Every Monday"),
            ("every other monday", 2, "Every 2 Mondays"),
            ("every other mon", 2, "Every 2 Mondays"),
            ("every 2 mondays", 2, "Every 2 Mondays"),
            ("every three Mondays", 3, "Every 3 Mondays"),
            ("every other week on mondays", 2, "Every 2 Mondays"),
            ("every 3 weeks on mondays", 3, "Every 3 Mondays"),
        ],
    )
    def test_other_ways_to_name_a_weekday(self, when: str, weeks: int, label: str) -> None:
        r = parse(f"gym {when} at 6pm for 3 months", today=date(2026, 12, 30))
        assert (r.reminder, r.due_date, r.due_time) == ("gym", date(2027, 1, 4), time(18))
        assert (r.recurrence_type, r.recurrence_interval) == ("weekly", weeks)
        assert r.recurrence_end_date == date(2027, 4, 3)
        assert label in [s.display for s in r.spans]

    @pytest.mark.parametrize(
        "text", ["gym mondays", "cheap mondays tickets", "gym on tues", "gym every 0 mondays"]
    )
    def test_a_weekday_that_does_not_repeat(self, text: str) -> None:
        assert parse(text, today=TODAY).recurrence_type is None

    def test_a_bare_plural_weekday_is_part_of_the_name(self) -> None:
        r = parse("cheap mondays tickets", today=TODAY)
        assert (r.reminder, r.due_date) == ("cheap mondays tickets", None)

    def test_another_weekday_in_front_stays_in_the_name(self) -> None:
        r = parse("on thursday gym every monday", today=date(2026, 12, 30))
        assert (r.reminder, r.due_date) == ("on thursday gym", date(2027, 1, 4))

    def test_on_mondays_leaves_another_repeat_as_it_is(self) -> None:
        r = parse("gym daily on mondays", today=TODAY)
        assert (r.reminder, r.recurrence_type) == ("gym on mondays", "daily")

    @pytest.mark.parametrize("prefix", ["starting", "from", "starting on", "starting from"])
    @pytest.mark.parametrize("repeat", ["daily", "every 2 weeks", "every month", "for 5 days"])
    def test_the_word_before_the_first_day_leaves_the_name(self, repeat: str, prefix: str) -> None:
        r = parse(f"gym {repeat} {prefix} jan 5", today=date(2026, 12, 30))
        assert (r.reminder, r.due_date) == ("gym", date(2027, 1, 5))

    def test_from_stays_in_the_name_of_a_task_that_does_not_repeat(self) -> None:
        r = parse("letter from jan 5", today=date(2026, 12, 30))
        assert (r.reminder, r.due_date) == ("letter from", date(2027, 1, 5))

    def test_every_n_weeks(self) -> None:
        r = parse("report every 2 weeks", today=TODAY)
        assert r.recurrence_type == "weekly"
        assert r.recurrence_interval == 2

    def test_every_month(self) -> None:
        r = parse("pay rent every month", today=TODAY)
        assert r.recurrence_type == "monthly"

    def test_monthly(self) -> None:
        r = parse("pay rent monthly", today=TODAY)
        assert r.recurrence_type == "monthly"

    def test_every_n_months(self) -> None:
        r = parse("dentist every 6 months", today=TODAY)
        assert r.recurrence_type == "monthly"
        assert r.recurrence_interval == 6

    def test_every_year(self) -> None:
        r = parse("renew license every year", today=TODAY)
        assert r.recurrence_type == "yearly"

    def test_yearly(self) -> None:
        r = parse("renew license yearly", today=TODAY)
        assert r.recurrence_type == "yearly"

    def test_annually(self) -> None:
        r = parse("review annually", today=TODAY)
        assert r.recurrence_type == "yearly"

    def test_daily_for_n_days(self) -> None:
        r = parse("take pills daily for 10 days", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.recurrence_end_count == 10

    def test_weekly_for_n_weeks(self) -> None:
        r = parse("sprint review weekly for 6 weeks", today=TODAY)
        assert r.recurrence_type == "weekly"
        assert r.recurrence_end_count == 6

    def test_recurrence_implies_due_date_today(self) -> None:
        r = parse("take pills daily", today=TODAY)
        assert r.due_date == TODAY

    def test_n_times_a_day(self) -> None:
        r = parse("stretch 3 times a day", today=TODAY)
        assert r.recurrence_type == "daily"
        assert "(3x/day)" in r.reminder

    def test_n_times_a_week(self) -> None:
        r = parse("exercise 3 times a week", today=TODAY)
        assert r.recurrence_type == "weekly"
        assert "(3x/week)" in r.reminder

    def test_recurrence_with_explicit_date(self) -> None:
        r = parse("take pills daily tomorrow", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.due_date == date(2026, 3, 12)


# ---------------------------------------------------------------------------
# TestPomodoroParsing
# ---------------------------------------------------------------------------


class TestPomodoroParsing:
    """Pomodoro estimate extraction."""

    def test_tilde_np(self) -> None:
        r = parse("write report ~3p", today=TODAY)
        assert r.pomodoro_estimate == 3

    def test_tilde_n_pomodoros(self) -> None:
        r = parse("refactor ~2 pomodoros", today=TODAY)
        assert r.pomodoro_estimate == 2

    def test_tilde_n_pom(self) -> None:
        r = parse("review PR ~1 pom", today=TODAY)
        assert r.pomodoro_estimate == 1

    def test_tilde_n_poms(self) -> None:
        r = parse("design doc ~4 poms", today=TODAY)
        assert r.pomodoro_estimate == 4

    def test_tilde_n_sessions(self) -> None:
        r = parse("debug ~2 sessions", today=TODAY)
        assert r.pomodoro_estimate == 2

    def test_pomodoro_removed_from_reminder(self) -> None:
        r = parse("write report ~3p", today=TODAY)
        assert "~3p" not in r.reminder
        assert r.reminder == "write report"


# ---------------------------------------------------------------------------
# TestCombinedParsing
# ---------------------------------------------------------------------------


class TestCombinedParsing:
    """Multi-entity inputs."""

    def test_full_example_groceries(self) -> None:
        r = parse("Buy groceries tomorrow at 3pm @errands p1", today=TODAY)
        assert r.reminder == "Buy groceries"
        assert r.due_date == date(2026, 3, 12)
        assert r.due_time == time(15, 0)
        assert r.tags == ["@errands"]
        assert r.priority == 1

    def test_recurring_with_end_count_and_priority(self) -> None:
        r = parse("Take pills every day for 10 days p2", today=TODAY)
        assert r.reminder == "Take pills"
        assert r.recurrence_type == "daily"
        assert r.recurrence_end_count == 10
        assert r.priority == 2
        assert r.due_date == TODAY

    def test_tags_and_date_and_time(self) -> None:
        r = parse("meeting @work tomorrow at 2pm", today=TODAY)
        assert r.tags == ["@work"]
        assert r.due_date == date(2026, 3, 12)
        assert r.due_time == time(14, 0)
        assert r.reminder == "meeting"

    def test_multiple_tags_with_priority(self) -> None:
        r = parse("Fix login crash @work #urgent p1", today=TODAY)
        assert r.reminder == "Fix login crash"
        assert "@work" in r.tags
        assert "@urgent" in r.tags
        assert r.priority == 1

    def test_date_with_pomodoro(self) -> None:
        r = parse("Write quarterly report by March 20 ~4p", today=TODAY)
        assert r.reminder == "Write quarterly report"
        assert r.due_date == date(2026, 3, 20)
        assert r.pomodoro_estimate == 4

    def test_all_entity_types(self) -> None:
        r = parse("Review code tomorrow at 10am @dev p2 ~2p", today=TODAY)
        assert r.reminder == "Review code"
        assert r.due_date == date(2026, 3, 12)
        assert r.due_time == time(10, 0)
        assert r.tags == ["@dev"]
        assert r.priority == 2
        assert r.pomodoro_estimate == 2

    def test_order_independence_tags_first(self) -> None:
        r = parse("@work Fix bug tomorrow p1", today=TODAY)
        assert r.tags == ["@work"]
        assert r.due_date == date(2026, 3, 12)
        assert r.priority == 1
        assert r.reminder == "Fix bug"

    def test_order_independence_priority_first(self) -> None:
        r = parse("p1 Fix bug tomorrow @work", today=TODAY)
        assert r.priority == 1
        assert r.due_date == date(2026, 3, 12)
        assert r.tags == ["@work"]

    def test_relative_date_example(self) -> None:
        r = parse("Follow up with client in 3 days", today=TODAY)
        assert r.reminder == "Follow up with client"
        assert r.due_date == date(2026, 3, 14)

    def test_no_entities_just_reminder(self) -> None:
        r = parse("Remember to call mom", today=TODAY)
        assert r.reminder == "Remember to call mom"
        assert r.due_date is None
        assert r.due_time is None
        assert r.priority is None
        assert r.tags == []

    def test_date_and_recurrence_together(self) -> None:
        r = parse("Team standup daily tomorrow at 9am", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.due_date == date(2026, 3, 12)
        assert r.due_time == time(9, 0)

    def test_iso_date_with_priority(self) -> None:
        r = parse("deadline 2026-04-01 p1", today=TODAY)
        assert r.due_date == date(2026, 4, 1)
        assert r.priority == 1

    def test_slash_date_with_tags(self) -> None:
        r = parse("submit report 3/20 @work", today=TODAY)
        assert r.due_date == date(2026, 3, 20)
        assert r.tags == ["@work"]


# ---------------------------------------------------------------------------
# TestRemainderExtraction
# ---------------------------------------------------------------------------


class TestRemainderExtraction:
    """Remainder text after entity removal."""

    def test_entities_at_end(self) -> None:
        r = parse("Buy groceries tomorrow p1", today=TODAY)
        assert r.reminder == "Buy groceries"

    def test_entities_at_start(self) -> None:
        r = parse("@work Fix the database", today=TODAY)
        assert r.reminder == "Fix the database"

    def test_entities_in_middle(self) -> None:
        r = parse("call @home plumber tomorrow", today=TODAY)
        assert "call" in r.reminder
        assert "plumber" in r.reminder

    def test_double_spaces_collapsed(self) -> None:
        r = parse("Buy  groceries  tomorrow", today=TODAY)
        assert "  " not in r.reminder

    def test_prefix_words_consumed(self) -> None:
        r = parse("report due tomorrow", today=TODAY)
        assert r.reminder == "report"

    def test_empty_input(self) -> None:
        r = parse("", today=TODAY)
        assert r.reminder == ""

    def test_whitespace_only(self) -> None:
        r = parse("   ", today=TODAY)
        assert r.reminder == ""

    def test_only_entities_empty_remainder(self) -> None:
        r = parse("tomorrow p1 @work", today=TODAY)
        assert r.reminder == ""

    def test_unicode_text_preserved(self) -> None:
        r = parse("Buy croissants tomorrow", today=TODAY)
        assert "croissants" in r.reminder

    def test_special_characters_preserved(self) -> None:
        r = parse("Fix bug #123 (critical)", today=TODAY)
        assert "(critical)" in r.reminder


# ---------------------------------------------------------------------------
# TestEdgeCases
# ---------------------------------------------------------------------------


class TestEdgeCases:
    """Edge cases and unusual inputs."""

    def test_empty_string(self) -> None:
        r = parse("", today=TODAY)
        assert r.reminder == ""
        assert r.due_date is None
        assert r.spans == []

    def test_no_entities(self) -> None:
        r = parse("just a plain reminder", today=TODAY)
        assert r.reminder == "just a plain reminder"
        assert r.due_date is None
        assert r.priority is None
        assert r.tags == []

    def test_very_long_input(self) -> None:
        text = "do something " * 100 + "tomorrow"
        r = parse(text, today=TODAY)
        assert r.due_date == date(2026, 3, 12)
        assert len(r.reminder) > 0

    def test_numeric_only(self) -> None:
        r = parse("12345", today=TODAY)
        # Should not crash, numbers alone don't match priority (no p prefix)
        assert r.priority is None

    def test_buy_3_apples_no_priority(self) -> None:
        r = parse("Buy 3 apples", today=TODAY)
        assert r.priority is None
        assert "3 apples" in r.reminder

    def test_priority_seating_no_extraction(self) -> None:
        # "Priority" alone doesn't trigger — only "high priority" / "low priority"
        r = parse("Priority seating at restaurant", today=TODAY)
        assert r.priority is None

    def test_parse_result_default_values(self) -> None:
        r = parse("simple task", today=TODAY)
        assert r.recurrence_type is None
        assert r.recurrence_interval == 1
        assert r.recurrence_end_date is None
        assert r.recurrence_end_count is None
        assert r.pomodoro_estimate is None

    def test_multiple_entity_types_dont_interfere(self) -> None:
        r = parse("@tag1 @tag2 p1 tomorrow ~2p", today=TODAY)
        assert len(r.tags) == 2
        assert r.priority == 1
        assert r.due_date == date(2026, 3, 12)
        assert r.pomodoro_estimate == 2

    def test_today_parameter_overrides_default(self) -> None:
        custom = date(2025, 6, 15)
        r = parse("task tomorrow", today=custom)
        assert r.due_date == date(2025, 6, 16)


# ---------------------------------------------------------------------------
# TestSpanAccuracy
# ---------------------------------------------------------------------------


class TestSpanAccuracy:
    """Verify EntitySpan offsets are correct for highlighting."""

    def test_tag_span(self) -> None:
        r = parse("task @work", today=TODAY)
        tag_spans = [s for s in r.spans if s.kind == EntityKind.TAG]
        assert len(tag_spans) == 1
        assert tag_spans[0].start == 5
        assert tag_spans[0].end == 10

    def test_date_span(self) -> None:
        r = parse("task tomorrow", today=TODAY)
        date_spans = [s for s in r.spans if s.kind == EntityKind.DATE]
        assert len(date_spans) == 1
        assert date_spans[0].start == 5
        assert date_spans[0].end == 13

    def test_priority_span(self) -> None:
        r = parse("fix bug p1", today=TODAY)
        prio_spans = [s for s in r.spans if s.kind == EntityKind.PRIORITY]
        assert len(prio_spans) == 1
        assert prio_spans[0].start == 8
        assert prio_spans[0].end == 10

    def test_time_span_includes_prefix(self) -> None:
        r = parse("meeting at 3pm", today=TODAY)
        time_spans = [s for s in r.spans if s.kind == EntityKind.TIME]
        assert len(time_spans) == 1
        # "at 3pm" should be the span
        assert time_spans[0].start == 8
        assert time_spans[0].end == 14

    def test_multiple_spans_non_overlapping(self) -> None:
        r = parse("task @work tomorrow p1", today=TODAY)
        for i in range(len(r.spans)):
            for j in range(i + 1, len(r.spans)):
                a, b = r.spans[i], r.spans[j]
                assert a.end <= b.start or b.end <= a.start, f"Spans overlap: {a} and {b}"

    def test_spans_sorted_by_start(self) -> None:
        r = parse("@work task tomorrow p1", today=TODAY)
        starts = [s.start for s in r.spans]
        assert starts == sorted(starts)

    def test_span_display_for_tag(self) -> None:
        r = parse("task @errands", today=TODAY)
        tag_spans = [s for s in r.spans if s.kind == EntityKind.TAG]
        assert tag_spans[0].display == "@errands"

    def test_span_display_for_priority(self) -> None:
        r = parse("fix bug p1", today=TODAY)
        prio_spans = [s for s in r.spans if s.kind == EntityKind.PRIORITY]
        assert prio_spans[0].display == "High"

    def test_pomodoro_span(self) -> None:
        r = parse("task ~3p", today=TODAY)
        pom_spans = [s for s in r.spans if s.kind == EntityKind.POMODORO]
        assert len(pom_spans) == 1
        assert pom_spans[0].display == "~3 pom"

    def test_recurrence_span(self) -> None:
        r = parse("task every day", today=TODAY)
        rec_spans = [s for s in r.spans if s.kind == EntityKind.RECURRENCE]
        assert len(rec_spans) == 1


# ===========================================================================
# Voice dictation date phrases
# ===========================================================================


class TestVoiceDatePhrases:
    """Date patterns commonly produced by voice dictation."""

    def test_this_friday(self) -> None:
        # TODAY is Wednesday 2026-03-11 → this Friday = 2026-03-13
        r = parse("Meeting this Friday", today=TODAY)
        assert r.due_date == date(2026, 3, 13)

    def test_this_coming_monday(self) -> None:
        # TODAY is Wednesday → this coming Monday = 2026-03-16
        r = parse("Call dentist this coming Monday", today=TODAY)
        assert r.due_date == date(2026, 3, 16)

    def test_this_weekend(self) -> None:
        # TODAY is Wednesday → this weekend = Saturday 2026-03-14
        r = parse("Clean house this weekend", today=TODAY)
        assert r.due_date == date(2026, 3, 14)

    def test_day_after_tomorrow(self) -> None:
        r = parse("Submit report day after tomorrow", today=TODAY)
        assert r.due_date == date(2026, 3, 13)

    def test_end_of_week(self) -> None:
        # TODAY is Wednesday → end of week = Friday 2026-03-13
        r = parse("Finish docs end of week", today=TODAY)
        assert r.due_date == date(2026, 3, 13)

    def test_end_of_the_week(self) -> None:
        r = parse("Review PR end of the week", today=TODAY)
        assert r.due_date == date(2026, 3, 13)

    def test_end_of_month(self) -> None:
        r = parse("Pay rent end of month", today=TODAY)
        assert r.due_date == date(2026, 3, 31)

    def test_end_of_the_month(self) -> None:
        r = parse("File taxes end of the month", today=TODAY)
        assert r.due_date == date(2026, 3, 31)

    def test_in_a_day(self) -> None:
        r = parse("Reply to email in a day", today=TODAY)
        assert r.due_date == date(2026, 3, 12)

    def test_in_a_week(self) -> None:
        r = parse("Follow up in a week", today=TODAY)
        assert r.due_date == date(2026, 3, 18)

    def test_in_a_month(self) -> None:
        r = parse("Renew subscription in a month", today=TODAY)
        assert r.due_date == date(2026, 4, 11)

    def test_in_a_couple_days(self) -> None:
        r = parse("Buy gift in a couple days", today=TODAY)
        assert r.due_date == date(2026, 3, 13)

    def test_in_a_few_days(self) -> None:
        r = parse("Schedule call in a few days", today=TODAY)
        assert r.due_date == date(2026, 3, 14)

    def test_the_15th(self) -> None:
        r = parse("Meeting the 15th", today=TODAY)
        assert r.due_date == date(2026, 3, 15)

    def test_the_15th_past(self) -> None:
        # If the 10th has passed, should go to next month
        r = parse("Meeting the 10th", today=TODAY)
        assert r.due_date == date(2026, 4, 10)

    def test_the_3rd_of_april(self) -> None:
        r = parse("Conference the 3rd of April", today=TODAY)
        assert r.due_date == date(2026, 4, 3)


# ===========================================================================
# Voice dictation time phrases
# ===========================================================================


class TestVoiceTimePhrases:
    """Time patterns commonly produced by voice dictation."""

    def test_bare_3_pm(self) -> None:
        r = parse("Meeting 3 PM", today=TODAY)
        assert r.due_time == time(15, 0)

    def test_bare_10_am(self) -> None:
        r = parse("Call at 10 AM", today=TODAY)
        assert r.due_time == time(10, 0)

    def test_bare_330_pm(self) -> None:
        r = parse("Dentist 3:30 PM", today=TODAY)
        assert r.due_time == time(15, 30)

    def test_tonight(self) -> None:
        r = parse("Take out trash tonight", today=TODAY)
        assert r.due_time_block == "evening"
        assert r.due_time is None
        assert r.due_date == TODAY

    def test_this_morning(self) -> None:
        r = parse("Review emails this morning", today=TODAY)
        assert r.due_time_block == "morning"
        assert r.due_time is None
        assert r.due_date == TODAY

    def test_this_afternoon(self) -> None:
        r = parse("Pick up groceries this afternoon", today=TODAY)
        assert r.due_time_block == "afternoon"
        assert r.due_time is None
        assert r.due_date == TODAY

    def test_this_evening(self) -> None:
        r = parse("Cook dinner this evening", today=TODAY)
        assert r.due_time_block == "evening"
        assert r.due_time is None
        assert r.due_date == TODAY

    def test_before_5(self) -> None:
        r = parse("Submit form before 5 PM", today=TODAY)
        assert r.due_time == time(17, 0)

    def test_in_30_minutes(self) -> None:
        r = parse("Check oven in 30 minutes", now=NOW)
        assert r.due_time == time(10)

    def test_in_2_hours(self) -> None:
        r = parse("Call back in 2 hours", now=NOW)
        assert r.due_time == time(11, 30)

    def test_in_an_hour(self) -> None:
        r = parse("Review document in an hour", now=NOW)
        assert r.due_time == time(10, 30)

    @pytest.mark.parametrize(
        ("when", "days", "clock"),
        [
            ("in a quarter of an hour", 0, time(23, 45)),
            ("in half an hour", 1, time(0)),
            ("in 30 minutes", 1, time(0)),
            ("in an hour", 1, time(0, 30)),
            ("in 2 hours", 1, time(1, 30)),
            ("in 48 hours", 2, time(23, 30)),
        ],
    )
    def test_relative_times_near_midnight(self, when, days, clock):
        r = parse(f"Call back {when}", now=datetime.combine(TODAY, time(23, 30)))
        assert (r.due_date, r.due_time) == (TODAY + timedelta(days=days), clock)
        assert not r.due_date_inferred

    def test_explicit_date_beats_relative_time(self) -> None:
        r = parse("Call back tomorrow in half an hour", now=NOW)
        assert (r.due_date, r.due_time) == (TODAY + timedelta(days=1), time(10))
        assert not r.due_date_inferred


# ===========================================================================
# Number word conversion
# ===========================================================================


class TestNumberWordConversion:
    """Voice dictation often spells out numbers."""

    def test_in_two_days(self) -> None:
        r = parse("Buy present in two days", today=TODAY)
        assert r.due_date == date(2026, 3, 13)

    def test_every_three_weeks(self) -> None:
        r = parse("Review accounts every three weeks", today=TODAY)
        assert r.recurrence_type == "weekly"
        assert r.recurrence_interval == 3

    def test_in_five_days(self) -> None:
        r = parse("Follow up in five days", today=TODAY)
        assert r.due_date == date(2026, 3, 16)

    def test_a_couple_of_days(self) -> None:
        r = parse("Fix bug in a couple of days", today=TODAY)
        assert r.due_date == date(2026, 3, 13)

    def test_buy_two_apples_not_converted(self) -> None:
        """Number words in non-pattern contexts stay as text."""
        r = parse("Buy two apples", today=TODAY)
        assert "two" in r.reminder.lower() or "2" not in r.reminder

    def test_priority_one(self) -> None:
        r = parse("Fix server priority one", today=TODAY)
        assert r.priority == 1

    def test_priority_three(self) -> None:
        r = parse("Clean desk priority three", today=TODAY)
        assert r.priority == 3


# ===========================================================================
# Compound recurrence patterns
# ===========================================================================


class TestCompoundRecurrence:
    """Complex recurrence patterns for voice dictation."""

    def test_every_other_day(self) -> None:
        r = parse("Water plants every other day", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.recurrence_interval == 2

    def test_every_other_week(self) -> None:
        r = parse("Team sync every other week", today=TODAY)
        assert r.recurrence_type == "weekly"
        assert r.recurrence_interval == 2

    def test_every_other_month(self) -> None:
        r = parse("Haircut every other month", today=TODAY)
        assert r.recurrence_type == "monthly"
        assert r.recurrence_interval == 2

    def test_biweekly(self) -> None:
        r = parse("Payroll biweekly", today=TODAY)
        assert r.recurrence_type == "weekly"
        assert r.recurrence_interval == 2

    def test_bi_weekly_hyphen(self) -> None:
        r = parse("Review bi-weekly", today=TODAY)
        assert r.recurrence_type == "weekly"
        assert r.recurrence_interval == 2

    def test_bimonthly(self) -> None:
        r = parse("Newsletter bimonthly", today=TODAY)
        assert r.recurrence_type == "monthly"
        assert r.recurrence_interval == 2

    def test_twice_a_day(self) -> None:
        r = parse("Take medicine twice a day", today=TODAY)
        assert r.recurrence_type == "daily"
        assert "(2x/day)" in r.reminder

    def test_twice_a_week(self) -> None:
        r = parse("Exercise twice a week", today=TODAY)
        assert r.recurrence_type == "weekly"
        assert "(2x/week)" in r.reminder

    def test_every_weekday(self) -> None:
        r = parse("Check email every weekday", today=TODAY)
        assert r.recurrence_type == "daily"

    def test_every_morning(self) -> None:
        r = parse("Meditate every morning", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.due_time == time(9, 0)

    def test_every_night(self) -> None:
        r = parse("Journal every night", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.due_time == time(21, 0)

    def test_every_evening(self) -> None:
        r = parse("Walk dog every evening", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.due_time == time(18, 0)


# ===========================================================================
# Voice priority phrases
# ===========================================================================


class TestVoicePriority:
    """Priority patterns commonly produced by voice dictation."""

    def test_important(self) -> None:
        r = parse("Fix login bug important", today=TODAY)
        assert r.priority == 1

    def test_not_important(self) -> None:
        r = parse("Organize bookmarks not important", today=TODAY)
        assert r.priority == 3

    def test_asap(self) -> None:
        r = parse("Deploy hotfix asap", today=TODAY)
        assert r.priority == 1

    def test_high_importance(self) -> None:
        r = parse("Client meeting high importance", today=TODAY)
        assert r.priority == 1


# ===========================================================================
# Full voice dictation sentences
# ===========================================================================


class TestVoiceDictationIntegration:
    """Full sentences as they might come from voice dictation."""

    def test_pick_up_groceries_this_afternoon(self) -> None:
        r = parse("Pick up groceries this afternoon", today=TODAY)
        assert r.reminder == "Pick up groceries"
        assert r.due_time_block == "afternoon"
        assert r.due_time is None

    def test_call_dentist_tomorrow_morning(self) -> None:
        r = parse("Call dentist tomorrow morning", today=TODAY)
        assert r.reminder == "Call dentist"
        assert r.due_date == date(2026, 3, 12)
        assert r.due_time_block == "morning"
        assert r.due_time is None

    def test_submit_report_end_of_week_important(self) -> None:
        r = parse("Submit report by end of week important", today=TODAY)
        assert "Submit report" in r.reminder
        assert r.due_date == date(2026, 3, 13)
        assert r.priority == 1

    def test_take_medicine_every_other_day_8am(self) -> None:
        r = parse("Take medicine every other day at 8 AM", today=TODAY)
        assert "Take medicine" in r.reminder
        assert r.recurrence_type == "daily"
        assert r.recurrence_interval == 2
        assert r.due_time == time(8, 0)

    def test_review_pull_requests_twice_a_week(self) -> None:
        r = parse("Review pull requests twice a week", today=TODAY)
        assert r.recurrence_type == "weekly"

    def test_buy_birthday_present_couple_days(self) -> None:
        r = parse("Buy birthday present in a couple days", today=TODAY)
        assert r.due_date == date(2026, 3, 13)

    def test_schedule_meeting_the_15th_3pm(self) -> None:
        r = parse("Schedule meeting the 15th 3 PM", today=TODAY)
        assert r.due_date == date(2026, 3, 15)
        assert r.due_time == time(15, 0)

    def test_water_plants_every_morning(self) -> None:
        r = parse("Water plants every morning", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.due_time == time(9, 0)

    def test_finish_presentation_this_friday_asap(self) -> None:
        r = parse("Finish presentation this Friday asap", today=TODAY)
        assert r.due_date == date(2026, 3, 13)
        assert r.priority == 1

    def test_every_three_days_for_two_weeks(self) -> None:
        r = parse("Check plants every three days", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.recurrence_interval == 3


# ---------------------------------------------------------------------------
# TestFuzzyMatching — typos, misspellings, abbreviations
# ---------------------------------------------------------------------------


class TestFuzzyMatching:
    """Tests for fuzzy matching capabilities (new in intent-based parser)."""

    def test_importnt_matches_important(self) -> None:
        r = parse("Fix bug importnt", today=TODAY)
        assert r.priority == 1

    def test_urgnt_matches_urgent(self) -> None:
        r = parse("Deploy patch urgnt", today=TODAY)
        assert r.priority == 1

    def test_daly_matches_daily(self) -> None:
        r = parse("Stand up daly", today=TODAY)
        assert r.recurrence_type == "daily"

    def test_weeky_matches_weekly(self) -> None:
        r = parse("Sync meeting weeky", today=TODAY)
        assert r.recurrence_type == "weekly"

    def test_montly_matches_monthly(self) -> None:
        r = parse("Review budget montly", today=TODAY)
        assert r.recurrence_type == "monthly"

    def test_sesions_matches_sessions(self) -> None:
        r = parse("Study math ~3 sesions", today=TODAY)
        assert r.pomodoro_estimate == 3

    def test_pomdoro_matches_pomodoro(self) -> None:
        r = parse("Deep work ~2 pomdoro", today=TODAY)
        assert r.pomodoro_estimate == 2

    def test_fuzzy_no_false_positive_short_word(self) -> None:
        """Short tokens (< 4 chars) should never fuzzy match."""
        r = parse("Do the big task", today=TODAY)
        assert r.priority is None  # "big" should not match anything

    def test_fuzzy_no_false_positive_parenthetical(self) -> None:
        """Tokens with non-alpha chars should not fuzzy match."""
        r = parse("Fix (critical) bug", today=TODAY)
        assert r.priority is None
        assert "(critical)" in r.reminder


# ---------------------------------------------------------------------------
# TestConfidenceScoring
# ---------------------------------------------------------------------------


class TestConfidenceScoring:
    """Tests for confidence values on fuzzy-matched EntitySpans."""

    def test_exact_match_confidence_1(self) -> None:
        r = parse("Task important", today=TODAY)
        priority_spans = [s for s in r.spans if s.kind == EntityKind.PRIORITY]
        assert len(priority_spans) == 1
        assert priority_spans[0].confidence == 1.0

    def test_fuzzy_match_confidence_below_1(self) -> None:
        r = parse("Task importnt", today=TODAY)
        priority_spans = [s for s in r.spans if s.kind == EntityKind.PRIORITY]
        assert len(priority_spans) == 1
        assert 0.80 <= priority_spans[0].confidence < 1.0

    def test_fuzzy_match_has_matched_field(self) -> None:
        r = parse("Task importnt", today=TODAY)
        priority_spans = [s for s in r.spans if s.kind == EntityKind.PRIORITY]
        assert len(priority_spans) == 1
        assert priority_spans[0].matched == "important"

    def test_exact_match_matched_field_empty(self) -> None:
        r = parse("Task important", today=TODAY)
        priority_spans = [s for s in r.spans if s.kind == EntityKind.PRIORITY]
        assert len(priority_spans) == 1
        assert priority_spans[0].matched == ""

    def test_fuzzy_recurrence_confidence(self) -> None:
        r = parse("Do task weeky", today=TODAY)
        rec_spans = [s for s in r.spans if s.kind == EntityKind.RECURRENCE]
        assert len(rec_spans) == 1
        assert 0.80 <= rec_spans[0].confidence < 1.0
        assert rec_spans[0].matched == "weekly"


# ---------------------------------------------------------------------------
# TestEstimatedMinutes — ~90m, ~2h, ~1h30m
# ---------------------------------------------------------------------------


class TestEstimatedMinutes:
    """Tests for estimated time parsing (~Nm, ~Nh patterns)."""

    def test_tilde_90m(self) -> None:
        r = parse("Write report ~90m", today=TODAY)
        assert r.estimated_minutes == 90

    def test_tilde_2h(self) -> None:
        r = parse("Code review ~2h", today=TODAY)
        assert r.estimated_minutes == 120

    def test_tilde_1h30m(self) -> None:
        r = parse("Workshop ~1h30m", today=TODAY)
        assert r.estimated_minutes == 90

    def test_estimate_span_kind(self) -> None:
        r = parse("Task ~45m", today=TODAY)
        est_spans = [s for s in r.spans if s.kind == EntityKind.ESTIMATE]
        assert len(est_spans) == 1
        assert "45" in est_spans[0].display

    def test_estimate_with_other_entities(self) -> None:
        r = parse("Fix bug tomorrow ~2h p1", today=TODAY)
        assert r.estimated_minutes == 120
        assert r.priority == 1
        assert r.due_date == date(2026, 3, 12)

    def test_tilde_pomodoro_not_estimate(self) -> None:
        """~N sessions should be pomodoro, not estimate."""
        r = parse("Study ~3 sessions", today=TODAY)
        assert r.pomodoro_estimate == 3
        assert r.estimated_minutes is None or r.estimated_minutes == 0

    # -- Extended duration units (days, weeks, months, years) --

    def test_about_three_days(self) -> None:
        r = parse("task about three days", today=TODAY)
        assert r.estimated_minutes == 3 * 1440

    def test_roughly_two_weeks(self) -> None:
        r = parse("project roughly two weeks", today=TODAY)
        assert r.estimated_minutes == 2 * 10080

    def test_approximately_four_months(self) -> None:
        r = parse("task approximately four months", today=TODAY)
        assert r.estimated_minutes == 4 * 43200

    def test_will_take_a_year(self) -> None:
        r = parse("this will take a year", today=TODAY)
        assert r.estimated_minutes == 525600

    def test_tilde_3d(self) -> None:
        r = parse("task ~3d", today=TODAY)
        assert r.estimated_minutes == 3 * 1440

    def test_tilde_2w(self) -> None:
        r = parse("project ~2w", today=TODAY)
        assert r.estimated_minutes == 2 * 10080

    def test_display_natural_scale_days(self) -> None:
        r = parse("task about three days", today=TODAY)
        est_spans = [s for s in r.spans if s.kind == EntityKind.ESTIMATE]
        assert len(est_spans) == 1
        assert "3d" in est_spans[0].display

    def test_display_natural_scale_weeks(self) -> None:
        r = parse("project roughly two weeks", today=TODAY)
        est_spans = [s for s in r.spans if s.kind == EntityKind.ESTIMATE]
        assert len(est_spans) == 1
        assert "2w" in est_spans[0].display

    def test_display_natural_scale_months(self) -> None:
        r = parse("task approximately four months", today=TODAY)
        est_spans = [s for s in r.spans if s.kind == EntityKind.ESTIMATE]
        assert len(est_spans) == 1
        assert "4mo" in est_spans[0].display


# ---------------------------------------------------------------------------
# TestFormatDuration
# ---------------------------------------------------------------------------


class TestFormatDuration:
    """Unit tests for format_duration utility."""

    def test_minutes(self) -> None:
        from pytodo_qt.core.models import format_duration

        assert format_duration(30) == "~30m"

    def test_hours(self) -> None:
        from pytodo_qt.core.models import format_duration

        assert format_duration(120) == "~2h"

    def test_hours_and_minutes(self) -> None:
        from pytodo_qt.core.models import format_duration

        assert format_duration(90) == "~1h 30m"

    def test_days(self) -> None:
        from pytodo_qt.core.models import format_duration

        assert format_duration(1440) == "~1d"

    def test_days_and_hours(self) -> None:
        from pytodo_qt.core.models import format_duration

        assert format_duration(1440 + 120) == "~1d 2h"

    def test_weeks(self) -> None:
        from pytodo_qt.core.models import format_duration

        assert format_duration(10080) == "~1w"

    def test_months(self) -> None:
        from pytodo_qt.core.models import format_duration

        assert format_duration(43200) == "~1mo"

    def test_years(self) -> None:
        from pytodo_qt.core.models import format_duration

        assert format_duration(525600) == "~1y"


# ---------------------------------------------------------------------------
# TestWorkDuration — "session length N minutes"
# ---------------------------------------------------------------------------


class TestWorkDuration:
    """Tests for per-task work duration parsing."""

    def test_session_length_50_minutes(self) -> None:
        r = parse("Deep focus session length 50 minutes", today=TODAY)
        assert r.work_duration == 50

    def test_session_length_45_min(self) -> None:
        r = parse("Study session length 45 min", today=TODAY)
        assert r.work_duration == 45

    def test_work_duration_span_kind(self) -> None:
        r = parse("Task session length 30 minutes", today=TODAY)
        wd_spans = [s for s in r.spans if s.kind == EntityKind.WORK_DURATION]
        assert len(wd_spans) == 1


# ---------------------------------------------------------------------------
# TestAbbreviations — common shorthand
# ---------------------------------------------------------------------------


class TestAbbreviations:
    """Tests for abbreviation handling."""

    def test_tmrw_tomorrow(self) -> None:
        r = parse("Call dentist tmrw", today=TODAY)
        assert r.due_date == date(2026, 3, 12)

    def test_tom_tomorrow(self) -> None:
        r = parse("Buy groceries tom", today=TODAY)
        assert r.due_date == date(2026, 3, 12)

    def test_p1_priority(self) -> None:
        r = parse("Fix crash p1", today=TODAY)
        assert r.priority == 1

    def test_p2_priority(self) -> None:
        r = parse("Update docs p2", today=TODAY)
        assert r.priority == 2

    def test_p3_priority(self) -> None:
        r = parse("Clean up code p3", today=TODAY)
        assert r.priority == 3


# ---------------------------------------------------------------------------
# TestDurationRecurrence — "over/for the next N days/weeks"
# ---------------------------------------------------------------------------


class TestDurationRecurrence:
    """Tests for duration-based recurrence: 'over the next N days'."""

    def test_over_the_next_10_days(self) -> None:
        r = parse("Practice piano over the next 10 days", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.recurrence_interval == 1
        assert r.recurrence_end_count == 10

    def test_for_the_next_2_weeks(self) -> None:
        r = parse("Take medicine for the next 2 weeks", today=TODAY)
        assert r.recurrence_type == "weekly"
        assert r.recurrence_interval == 1
        assert r.recurrence_end_count == 2

    def test_over_the_next_3_months(self) -> None:
        r = parse("Review budget over the next 3 months", today=TODAY)
        assert r.recurrence_type == "monthly"
        assert r.recurrence_end_count == 3

    def test_duration_recurrence_implies_today(self) -> None:
        r = parse("Study over the next 5 days", today=TODAY)
        assert r.due_date == TODAY

    def test_duration_with_priority(self) -> None:
        r = parse("Test NLP over the next 10 days as high priority", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.recurrence_end_count == 10
        assert r.priority == 1

    def test_duration_with_tags(self) -> None:
        r = parse("Study @math over the next 5 days", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.recurrence_end_count == 5
        assert "@math" in r.tags

    def test_for_5_days_standalone(self) -> None:
        """'for N days' without explicit recurrence type implies daily."""
        r = parse("Practice piano for 5 days", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.recurrence_end_count == 5
        assert r.due_date == TODAY

    def test_for_3_weeks_standalone(self) -> None:
        r = parse("Take medicine for 3 weeks", today=TODAY)
        assert r.recurrence_type == "weekly"
        assert r.recurrence_end_count == 3

    def test_for_2_months_standalone(self) -> None:
        r = parse("Review budget for 2 months", today=TODAY)
        assert r.recurrence_type == "monthly"
        assert r.recurrence_end_count == 2

    def test_daily_for_5_days_suffix(self) -> None:
        """'daily for 5 days' — explicit type + suffix."""
        r = parse("Study daily for 5 days", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.recurrence_end_count == 5

    def test_over_a_few_days(self) -> None:
        r = parse("Test nlp over a few days", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.recurrence_end_count == 3

    def test_for_a_few_days(self) -> None:
        r = parse("Practice piano for a few days", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.recurrence_end_count == 3

    def test_for_a_couple_of_weeks(self) -> None:
        r = parse("Take medicine for a couple of weeks", today=TODAY)
        assert r.recurrence_type == "weekly"
        assert r.recurrence_end_count == 2

    def test_for_a_period_of_a_few_days(self) -> None:
        r = parse("Study for a period of a few days", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.recurrence_end_count == 3

    def test_for_several_months(self) -> None:
        r = parse("Review budget for several months", today=TODAY)
        assert r.recurrence_type == "monthly"
        assert r.recurrence_end_count == 5

    def test_over_the_next_couple_days(self) -> None:
        r = parse("Clean house over the next couple days", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.recurrence_end_count == 2

    def test_until_3_days_is_over(self) -> None:
        r = parse("Practice until 3 days is over", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.recurrence_end_count == 3

    def test_until_five_days_is_done(self) -> None:
        r = parse("Study until five days is done", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.recurrence_end_count == 5


class TestHoursAndMinutesAfterFor:
    """ "for 2 hours" says how long a task takes. It does not make the task
    repeat by the minute (#203)."""

    @pytest.mark.parametrize(
        ("length", "minutes"),
        [
            ("for 2 hours", 120),
            ("for 45 minutes", 45),
            ("for 45 min", 45),
            ("for 45m", 45),
            ("for 2h", 120),
            ("for 2h30", 150),
            ("for 2h 30m", 150),
            ("for 1h30m", 90),
            ("for an hour", 60),
            ("for an hour and a half", 90),
            ("for half an hour", 30),
            ("for three quarters of an hour", 45),
            ("for 1.5 hours", 90),
            ("for 1,5 hours", 90),
            ("for two and a half hours", 150),
            ("for 2 hours 30 minutes", 150),
            ("for 2 hours and 30 minutes", 150),
            ("for forty five minutes", 45),
            ("for a couple of hours", 120),
            ("for about 2 hours", 120),
            ("for the next 2 hours", 120),
            ("for a period of 2 hours", 120),
            ("over the next 3 hours", 180),
            ("until 2 hours are up", 120),
            ("until an hour is up", 60),
            ("until half an hour is over", 30),
        ],
    )
    def test_it_is_the_estimate(self, length: str, minutes: int) -> None:
        for text in (f"study {length}", f"{length} study"):
            r = parse(text, today=TODAY)
            assert (r.reminder, r.estimated_minutes) == ("study", minutes)
            assert (r.recurrence_type, r.recurrence_end_count) == (None, None)
            assert (r.due_date, r.due_time, r.recurrence_end_date) == (None, None, None)

    def test_an_appointment(self) -> None:
        r = parse("meeting tomorrow at 3pm for 2 hours", today=TODAY)
        assert (r.reminder, r.estimated_minutes, r.recurrence_type) == ("meeting", 120, None)
        assert (r.due_date, r.due_time) == (TODAY + timedelta(days=1), time(15, 0))

    @pytest.mark.parametrize("when", ["in the evening", "in 3 days"])
    def test_an_in_before_it_belongs_to_something_else(self, when: str) -> None:
        r = parse(f"meeting {when} for 2 hours", today=TODAY)
        assert (r.reminder, r.estimated_minutes) == ("meeting", 120)

    @pytest.mark.parametrize(
        ("frequency", "kind"),
        [("every day", "daily"), ("every monday", "weekly"), ("monthly", "monthly")],
    )
    def test_a_repeating_task_takes_so_long_each_time(self, frequency: str, kind: str) -> None:
        for text in (f"study {frequency} for 2 hours", f"study for 2 hours {frequency}"):
            r = parse(text, today=TODAY)
            assert (r.reminder, r.recurrence_type, r.estimated_minutes) == ("study", kind, 120)
            assert (r.recurrence_end_count, r.recurrence_end_date) == (None, None)

    @pytest.mark.parametrize(
        ("frequency", "length", "times"),
        [
            ("every 30 minutes", "for 8 hours", 16),
            ("every hour", "for 8 hours", 8),
            ("every 5 minutes", "for half an hour", 6),
            ("every 5 minutes", "for 1h30m", 18),
            ("every 45 minutes", "for 2 hours", 3),  # At 0:00, 0:45 and 1:30
            ("every hour", "for an hour", 1),
        ],
    )
    def test_it_says_how_long_a_task_repeats_within_it(
        self, frequency: str, length: str, times: int
    ) -> None:
        for text in (f"stretch {frequency} {length}", f"stretch {length} {frequency}"):
            r = parse(text, today=TODAY)
            assert (r.reminder, r.recurrence_type) == ("stretch", "minutely")
            assert (r.recurrence_end_count, r.estimated_minutes) == (times, None)

    def test_a_length_shorter_than_the_interval_is_that_of_each_time(self) -> None:
        r = parse("take a break every hour for 10 minutes", today=TODAY)
        assert (r.recurrence_interval, r.recurrence_end_count) == (60, None)
        assert (r.reminder, r.estimated_minutes) == ("take a break", 10)
        r = parse("stretch every hour for 5 minutes for 8 hours", today=TODAY)
        assert (r.reminder, r.estimated_minutes, r.recurrence_end_count) == ("stretch", 5, 8)

    def test_it_comes_before_an_amount_without_for(self) -> None:
        r = parse("remind me 10 minutes before meeting for 2 hours", today=TODAY)
        assert (r.reminder, r.estimated_minutes) == ("10 minutes before meeting", 120)
        assert (r.due_date, r.due_time) == (None, None)

    @pytest.mark.parametrize(
        ("text", "name", "minutes"),
        [
            ("read ~30m for 2 hours", "read for 2 hours", 30),
            ("gym for 2 hours and run for 30 minutes", "gym and run for 30 minutes", 120),
            ("swim for 400m", "swim for 400m", None),
        ],
    )
    def test_what_is_left_in_the_name_is_no_time_of_day(
        self, text: str, name: str, minutes: int | None
    ) -> None:
        r = parse(text, today=TODAY)
        assert (r.reminder, r.estimated_minutes) == (name, minutes)
        assert (r.due_date, r.due_time, r.recurrence_type) == (None, None, None)

    def test_until_and_hours_name_no_end_date(self) -> None:
        r = parse("wait until 2 hours", today=TODAY)
        assert (r.recurrence_type, r.recurrence_end_date) == (None, None)

    def test_other_things_after_for_are_left(self) -> None:
        for text in ("buy food for 2 people", "ride for 100 km", "gift for mom"):
            r = parse(text, today=TODAY)
            assert (r.reminder, r.estimated_minutes, r.recurrence_type) == (text, None, None)


class TestHowLongARepeatingTaskGoesOn:
    """ "daily for 2 weeks" goes on for 14 days, and not 2 times (#204)."""

    FIRST = date(2026, 12, 27)

    @pytest.mark.parametrize(
        ("text", "last"),
        [
            ("daily for 2 weeks", date(2027, 1, 9)),
            ("daily for one week", date(2027, 1, 2)),
            ("daily for a month", date(2027, 1, 26)),
            ("daily for a month and a half", date(2027, 2, 10)),
            ("daily for two and a half weeks", date(2027, 1, 13)),
            ("daily for a few weeks", date(2027, 1, 16)),
            ("daily for the next 3 weeks", date(2027, 1, 16)),
            ("daily over the next 3 weeks", date(2027, 1, 16)),
            ("daily until 3 weeks are up", date(2027, 1, 16)),
            ("weekly for 3 months", date(2027, 3, 26)),
            ("weekly for 2 years", date(2028, 12, 26)),
            ("monthly for a year", date(2027, 12, 26)),
            ("monthly for a year and a half", date(2028, 6, 26)),
            ("twice a week for 2 months", date(2027, 2, 26)),
            # The unit is that of the frequency, but it is not every one
            ("every 2 days for 10 days", date(2027, 1, 5)),
            ("every other week for 6 weeks", date(2027, 2, 6)),
            ("every 8 hours for 3 days", date(2026, 12, 29)),
        ],
    )
    def test_it_ends_on_a_day(self, text: str, last: date) -> None:
        r = parse(f"exercise {text}", today=self.FIRST)
        assert r.reminder.startswith("exercise") and " for" not in r.reminder
        assert (r.due_date, r.recurrence_end_date) == (self.FIRST, last)
        assert (r.recurrence_end_count, r.estimated_minutes) == (None, None)
        assert f"until {last}" in [span.display for span in r.spans]

    @pytest.mark.parametrize(
        ("text", "times"),
        [
            ("daily for 5 days", 5),
            ("every monday for 6 weeks", 6),
            ("monthly for 3 months", 3),
            ("every year on mar 15 for 3 years", 3),
            ("for 3 weeks", 3),
        ],
    )
    def test_the_unit_of_the_frequency_counts_times(self, text: str, times: int) -> None:
        r = parse(f"exercise {text}", today=self.FIRST)
        assert (r.reminder, r.recurrence_end_count) == ("exercise", times)
        assert r.recurrence_end_date is None

    def test_it_is_counted_from_the_first_day(self) -> None:
        r = parse("take pills daily for 2 weeks starting jan 5", today=self.FIRST)
        assert (r.due_date, r.recurrence_end_date) == (date(2027, 1, 5), date(2027, 1, 18))

    @pytest.mark.parametrize(
        ("text", "kind", "days"),
        [
            ("trip every year on mar 15 for 3 days", "yearly", 3),
            ("trip every month for 2 days", "monthly", 2),
            ("trip every year for two and a half days", "yearly", 2.5),
        ],
    )
    def test_less_than_the_interval_is_how_long_each_takes(
        self, text: str, kind: str, days: float
    ) -> None:
        r = parse(text, today=self.FIRST)
        assert (r.reminder, r.recurrence_type) == ("trip", kind)
        assert r.estimated_minutes == days * 24 * 60
        assert (r.recurrence_end_count, r.recurrence_end_date) == (None, None)

    def test_a_day_beside_it_wins(self) -> None:
        r = parse("take pills daily for 2 weeks until jan 3", today=self.FIRST)
        assert (r.reminder, r.recurrence_end_date) == ("take pills", date(2027, 1, 3))

    def test_until_and_an_amount_before_something_is_no_length(self) -> None:
        r = parse("take pills daily until 2 days before the trip", today=self.FIRST)
        assert (r.recurrence_end_count, r.recurrence_end_date) == (None, None)

    @pytest.mark.parametrize("length", ["99999999999 weeks", "99999999999 days", "99999 years"])
    def test_one_past_the_calendar_ends_with_it(self, length: str) -> None:
        r = parse(f"exercise every 2 days for {length}", today=self.FIRST)
        assert r.recurrence_end_date is not None and r.recurrence_end_date.year == 9999
        assert parse(f"trip every {length} for 3 days").recurrence_end_date is None


# ---------------------------------------------------------------------------
# TestApproximationSynonyms
# ---------------------------------------------------------------------------


class TestApproximationSynonyms:
    """Approximation prefixes work as synonyms for ~ in estimates and pomodoro."""

    def test_approximately_4_hours(self) -> None:
        r = parse("Task approximately 4 hours", today=TODAY)
        assert r.estimated_minutes == 240

    def test_about_2_hours(self) -> None:
        r = parse("Task about 2 hours", today=TODAY)
        assert r.estimated_minutes == 120

    def test_around_90_minutes(self) -> None:
        r = parse("Task around 90 minutes", today=TODAY)
        assert r.estimated_minutes == 90

    def test_roughly_two_hours(self) -> None:
        r = parse("Task roughly two hours", today=TODAY)
        assert r.estimated_minutes == 120

    def test_tilde_two_token_estimate(self) -> None:
        """~2 hr (space between number and unit) is estimated_minutes, not pomodoro."""
        r = parse("Task ~2 hr", today=TODAY)
        assert r.estimated_minutes == 120
        assert r.pomodoro_estimate is None

    def test_approx_3_sessions(self) -> None:
        r = parse("Task approx 3 sessions", today=TODAY)
        assert r.pomodoro_estimate == 3

    def test_about_two_pom(self) -> None:
        r = parse("Task about two pom", today=TODAY)
        assert r.pomodoro_estimate == 2

    def test_number_word_parity_estimate(self) -> None:
        """'approximately two hours' == 'approximately 2 hours'."""
        r1 = parse("Task approximately two hours", today=TODAY)
        r2 = parse("Task approximately 2 hours", today=TODAY)
        assert r1.estimated_minutes == r2.estimated_minutes == 120

    def test_number_word_parity_pomodoro(self) -> None:
        """'about three sessions' == 'about 3 sessions'."""
        r1 = parse("Task about three sessions", today=TODAY)
        r2 = parse("Task about 3 sessions", today=TODAY)
        assert r1.pomodoro_estimate == r2.pomodoro_estimate == 3

    def test_about_hours_not_recurrence(self) -> None:
        """'about 4 hours' is a time estimate, not minutely recurrence."""
        r = parse("Task about 4 hours", today=TODAY)
        assert r.estimated_minutes == 240
        assert r.recurrence_type is None


# ---------------------------------------------------------------------------
# TestTimeRanges
# ---------------------------------------------------------------------------


class TestTimeRanges:
    """Ad-hoc time range extraction — due_time + due_time_end."""

    # -- Opener patterns --

    def test_between_and_with_pm(self) -> None:
        r = parse("call between three and five pm", today=TODAY)
        assert r.due_time == time(15, 0)
        assert r.due_time_end == time(17, 0)
        assert "call" in r.reminder.lower()

    def test_between_and_with_am(self) -> None:
        r = parse("jog between six and seven am", today=TODAY)
        assert r.due_time == time(6, 0)
        assert r.due_time_end == time(7, 0)

    def test_from_to_with_pm(self) -> None:
        r = parse("meeting from 2 to 4 pm", today=TODAY)
        assert r.due_time == time(14, 0)
        assert r.due_time_end == time(16, 0)

    def test_from_through(self) -> None:
        r = parse("study from nine through eleven", today=TODAY)
        assert r.due_time == time(9, 0)
        assert r.due_time_end == time(11, 0)

    def test_from_till(self) -> None:
        r = parse("practice from two till four pm", today=TODAY)
        assert r.due_time == time(14, 0)
        assert r.due_time_end == time(16, 0)

    def test_from_to_crossing_noon(self) -> None:
        """Range crossing AM→PM with explicit PM on end."""
        r = parse("work from 10 to 2 pm", today=TODAY)
        assert r.due_time == time(10, 0)
        assert r.due_time_end == time(14, 0)

    # -- Bare connector patterns --

    def test_bare_to_digits(self) -> None:
        r = parse("call 3 to 5", today=TODAY)
        assert r.due_time == time(15, 0)
        assert r.due_time_end == time(17, 0)

    def test_bare_till_words_with_pm(self) -> None:
        r = parse("focus block six till eight pm", today=TODAY)
        assert r.due_time == time(18, 0)
        assert r.due_time_end == time(20, 0)

    def test_bare_through_words(self) -> None:
        r = parse("read ten through twelve", today=TODAY)
        assert r.due_time == time(10, 0)
        assert r.due_time_end == time(12, 0)

    # -- Dash pattern --

    def test_dash_with_pm(self) -> None:
        r = parse("meeting 2-4 pm", today=TODAY)
        assert r.due_time == time(14, 0)
        assert r.due_time_end == time(16, 0)

    def test_dash_with_am(self) -> None:
        r = parse("run 6-7 am", today=TODAY)
        assert r.due_time == time(6, 0)
        assert r.due_time_end == time(7, 0)

    def test_dash_no_ampm(self) -> None:
        r = parse("meeting 9-11", today=TODAY)
        assert r.due_time == time(9, 0)
        assert r.due_time_end == time(11, 0)

    # -- AM/PM propagation --

    def test_ampm_propagates_to_both(self) -> None:
        """Single am/pm after end time applies to both endpoints."""
        r = parse("between 1 and 3 pm", today=TODAY)
        assert r.due_time == time(13, 0)
        assert r.due_time_end == time(15, 0)

    def test_no_ampm_small_numbers_assume_pm(self) -> None:
        """Numbers 1-6 without am/pm context default to PM."""
        r = parse("available 2 to 4", today=TODAY)
        assert r.due_time == time(14, 0)
        assert r.due_time_end == time(16, 0)

    def test_no_ampm_large_numbers_stay_am(self) -> None:
        """Numbers 7-12 without context stay as-is (AM)."""
        r = parse("available 9 to 11", today=TODAY)
        assert r.due_time == time(9, 0)
        assert r.due_time_end == time(11, 0)

    # -- Context from time-of-day words --

    def test_morning_context_forces_am(self) -> None:
        r = parse("morning between nine and eleven", today=TODAY)
        assert r.due_time == time(9, 0)
        assert r.due_time_end == time(11, 0)

    def test_evening_context_forces_pm(self) -> None:
        r = parse("evening from five to seven", today=TODAY)
        assert r.due_time == time(17, 0)
        assert r.due_time_end == time(19, 0)

    # -- Colon-form endpoints --

    def test_colon_form_range(self) -> None:
        r = parse("from 9:30 to 11:00", today=TODAY)
        assert r.due_time == time(9, 30)
        assert r.due_time_end == time(11, 0)

    # -- No range → due_time_end stays None --

    def test_single_time_no_range(self) -> None:
        r = parse("call at 3pm", today=TODAY)
        assert r.due_time == time(15, 0)
        assert r.due_time_end is None

    # -- Reminder preservation --

    def test_reminder_preserved_with_range(self) -> None:
        r = parse("dentist appointment from 2 to 4 pm", today=TODAY)
        assert "dentist appointment" in r.reminder.lower()
        assert r.due_time == time(14, 0)
        assert r.due_time_end == time(16, 0)

    # -- "after" as time prefix --

    def test_after_time_prefix(self) -> None:
        r = parse("clean up after 5pm", today=TODAY)
        assert r.due_time == time(17, 0)
        assert r.due_time_end is None
        assert "clean up" in r.reminder.lower()


# ---------------------------------------------------------------------------
# TestNow
# ---------------------------------------------------------------------------


class TestNow:
    """'now' and 'right now' as dynamic current-time values."""

    def test_now_standalone(self) -> None:
        r = parse("start working now", now=NOW)
        assert r.due_time == time(9, 30)
        assert r.due_date == TODAY
        assert "start working" in r.reminder.lower()

    def test_right_now(self) -> None:
        r = parse("call boss right now", now=NOW)
        assert r.due_time == time(9, 30)
        assert r.due_date == TODAY
        assert "call boss" in r.reminder.lower()

    def test_now_in_range(self) -> None:
        """'from now to 5 pm' sets both due_time and due_time_end."""
        r = parse("from now to 5 pm", now=NOW)
        assert r.due_time == time(9, 30)
        assert r.due_time_end == time(17, 0)

    def test_now_in_range_at_night(self) -> None:
        r = parse("from now to 5 pm", now=datetime.combine(TODAY, time(23, 30)))
        assert (r.due_date, r.due_time, r.due_time_end) == (TODAY, time(23, 30), time(17))

    @pytest.mark.parametrize(
        ("text", "start", "day"),
        [
            ("from 8 am to now", time(8), TODAY),
            ("11pm to now", time(23), TODAY - timedelta(days=1)),
        ],
    )
    def test_range_ending_now(self, text, start, day):
        r = parse(text, now=NOW)
        assert (r.due_date, r.due_time, r.due_time_end) == (day, start, time(9, 30))

    def test_today_without_now_starts_at_midnight(self) -> None:
        r = parse("call in 30 minutes", today=TODAY)
        assert (r.due_date, r.due_time) == (TODAY, time(0, 30))

    def test_now_does_not_override_explicit_time(self) -> None:
        """Explicit time takes precedence — 'now' is ignored."""
        r = parse("call at 3pm now", today=TODAY)
        assert r.due_time == time(15, 0)

    def test_no_now_means_no_time(self) -> None:
        r = parse("buy groceries", today=TODAY)
        assert r.due_time is None


# ---------------------------------------------------------------------------
# TestEventDate
# ---------------------------------------------------------------------------


class TestEventDate:
    """Event date extraction from scheduling verb + 'for' + date."""

    def test_schedule_for_next_month(self) -> None:
        r = parse("schedule dentist for next month", today=TODAY)
        assert r.event_date is not None
        assert r.event_date.month == (TODAY.month % 12) + 1
        assert "dentist" in r.reminder.lower()

    def test_book_for_friday(self) -> None:
        r = parse("book appointment for friday", today=TODAY)
        assert r.event_date is not None
        assert "appointment" in r.reminder.lower()

    def test_reserve_for_next_week(self) -> None:
        r = parse("reserve table for next week", today=TODAY)
        assert r.event_date is not None
        assert "table" in r.reminder.lower()

    def test_plan_for_tomorrow(self) -> None:
        r = parse("plan meeting for tomorrow", today=TODAY)
        assert r.event_date is not None
        assert r.event_date == TODAY + __import__("datetime").timedelta(days=1)

    def test_no_scheduling_verb_no_event_date(self) -> None:
        """'for' without a scheduling verb is not an event date trigger."""
        r = parse("study for the exam", today=TODAY)
        assert r.event_date is None

    def test_event_date_with_separate_due_date(self) -> None:
        """Scheduling verb claims 'for' as event_date; other dates become due_date."""
        r = parse("schedule dentist for next month before the twentieth", today=TODAY)
        assert r.event_date is not None
        assert r.due_date is not None
        assert r.due_date.day == 20


# ---------------------------------------------------------------------------
# TestConditions
# ---------------------------------------------------------------------------


class TestConditions:
    """Conditional expression extraction."""

    @pytest.mark.parametrize(
        ("keyword", "expression", "name"),
        [
            ("when", "i get home", "call mom"),
            ("if", "it rains", "take the bus"),
            ("unless", "it rains", "water the garden"),
        ],
    )
    def test_leading_condition(self, keyword: str, expression: str, name: str) -> None:
        clause = f"{keyword} {expression}"
        r = parse(f"{clause}, {name}", today=TODAY)
        assert r.reminder == name
        assert r.conditions == [{"type": keyword, "expression": expression}]
        assert [s.text for s in r.spans if s.kind == EntityKind.CONDITION] == [clause]

    @pytest.mark.parametrize("separator", [",", " , "])
    def test_condition_comma_spacing(self, separator: str) -> None:
        r = parse(f"If sales reach 1,000{separator}call Bob.", today=TODAY)
        assert r.reminder == "call Bob."
        assert r.conditions == [{"type": "if", "expression": "sales reach 1,000"}]
        assert [s.text for s in r.spans if s.kind == EntityKind.CONDITION] == [
            "If sales reach 1,000"
        ]

    @pytest.mark.parametrize("number", ["1,000", "1,000,000"])
    @pytest.mark.parametrize("separator", [",", ", "])
    @pytest.mark.parametrize("name", ["2 calls", "1234 calls", "call Bob"])
    def test_task_after_grouped_number(self, number: str, separator: str, name: str) -> None:
        clause = f"if sales reach {number}"
        r = parse(f"{clause}{separator}{name}", today=TODAY)
        assert r.reminder == name
        assert r.conditions == [{"type": "if", "expression": f"sales reach {number}"}]
        assert [s.text for s in r.spans if s.kind == EntityKind.CONDITION] == [clause]

    def test_year_attached_to_day_in_leading_condition(self) -> None:
        r = parse("if free June 5,2027,call tomorrow", today=TODAY)
        assert r.reminder == "call"
        assert r.conditions == [{"type": "if", "expression": "free June 5,2027"}]
        assert r.due_date == TODAY + timedelta(days=1)

    @pytest.mark.parametrize("keyword", ["when", "if", "unless"])
    @pytest.mark.parametrize("details", ["", " at 3pm p1"])
    def test_year_comma_in_leading_condition(self, keyword: str, details: str) -> None:
        clause = f"{keyword} free June 5, 2027"
        r = parse(f"{clause}, call tomorrow{details}", today=TODAY)
        assert r.reminder == "call"
        assert r.conditions == [{"type": keyword, "expression": "free June 5, 2027"}]
        assert [s.text for s in r.spans if s.kind == EntityKind.CONDITION] == [clause]
        assert r.due_date == TODAY + timedelta(days=1)
        assert r.due_time == (time(15) if details else None)
        assert r.priority == (1 if details else None)

    @pytest.mark.parametrize("keyword", ["when", "if", "unless"])
    @pytest.mark.parametrize("day", ["June 5", "June the 5th"])
    @pytest.mark.parametrize("separator", [",", ", "])
    def test_leading_condition_date(self, keyword: str, day: str, separator: str) -> None:
        expression = f"free {day}, 2027"
        clause = f"{keyword} {expression}"
        r = parse(f"{clause}{separator}call tomorrow", today=TODAY)
        assert r.reminder == "call"
        assert r.conditions == [{"type": keyword, "expression": expression}]
        assert [s.text for s in r.spans if s.kind == EntityKind.CONDITION] == [clause]
        assert r.due_date == TODAY + timedelta(days=1)

    def test_if_not_remains_a_fallback(self) -> None:
        r = parse("if not ready, wait", today=TODAY)
        assert r.reminder == ""
        assert r.conditions == [{"type": "fallback", "expression": "ready wait"}]

    def test_leading_condition_with_task_details(self) -> None:
        r = parse("When Bob calls, buy milk, eggs and bread tomorrow p1", today=TODAY)
        assert r.reminder == "buy milk, eggs and bread"
        assert r.conditions == [{"type": "when", "expression": "Bob calls"}]
        assert r.due_date == TODAY + timedelta(days=1)
        assert r.priority == 1

    @pytest.mark.parametrize("keyword", ["when", "if", "unless"])
    def test_condition_alone_keeps_its_name(self, keyword: str) -> None:
        text = f"{keyword} Bob calls."
        r = parse(text, today=TODAY)
        assert r.reminder == text
        assert r.conditions == [{"type": keyword, "expression": "Bob calls"}]

    def test_trailing_condition_keeps_its_full_expression(self) -> None:
        r = parse("call mom when I get home, after work", today=TODAY)
        assert r.reminder == "call mom"
        assert r.conditions == [{"type": "when", "expression": "I get home after work"}]

    def test_if_condition(self) -> None:
        r = parse("book hotel if calendar is open", today=TODAY)
        assert len(r.conditions) >= 1
        assert r.conditions[0]["type"] == "if"
        assert "calendar" in r.conditions[0]["expression"]

    def test_unless_condition(self) -> None:
        r = parse("go running unless it rains", today=TODAY)
        assert len(r.conditions) >= 1
        assert r.conditions[0]["type"] == "unless"
        assert "rains" in r.conditions[0]["expression"]

    def test_otherwise_fallback(self) -> None:
        r = parse("eat lunch at the cafe otherwise at home", today=TODAY)
        assert len(r.conditions) >= 1
        assert r.conditions[0]["type"] == "fallback"
        assert "home" in r.conditions[0]["expression"]

    def test_when_condition(self) -> None:
        r = parse("deploy when tests pass", today=TODAY)
        assert len(r.conditions) >= 1
        assert r.conditions[0]["type"] == "when"
        assert "tests pass" in r.conditions[0]["expression"]

    def test_no_condition_no_keyword(self) -> None:
        r = parse("buy groceries tomorrow", today=TODAY)
        assert len(r.conditions) == 0

    def test_condition_removed_from_reminder(self) -> None:
        """Condition keyword + expression should not appear in reminder."""
        r = parse("submit report otherwise email it", today=TODAY)
        assert "otherwise" not in r.reminder.lower()
        assert "email" not in r.reminder.lower()


# ---------------------------------------------------------------------------
# TestSubtaskExtraction
# ---------------------------------------------------------------------------


class TestSubtaskExtraction:
    """Inline subtask creation from delimiter patterns."""

    # -- Colon delimiter --

    def test_colon_basic(self) -> None:
        r = parse("buy groceries: milk, bread, eggs", today=TODAY)
        assert r.reminder == "buy groceries"
        assert r.subtask_reminders == ["milk", "bread", "eggs"]

    def test_colon_oxford_comma(self) -> None:
        r = parse("buy groceries: milk, bread, and eggs", today=TODAY)
        assert r.subtask_reminders == ["milk", "bread", "eggs"]

    def test_colon_and_connector(self) -> None:
        r = parse("pack: clothes, charger and passport", today=TODAY)
        assert r.subtask_reminders == ["clothes", "charger", "passport"]

    def test_colon_single_item(self) -> None:
        r = parse("errand: pick up dry cleaning", today=TODAY)
        assert r.reminder == "errand"
        assert r.subtask_reminders == ["pick up dry cleaning"]

    # -- "with tasks" / "with subtasks" delimiter --

    def test_with_tasks(self) -> None:
        r = parse("project X with tasks design, implement, test", today=TODAY)
        assert r.reminder == "project X"
        assert r.subtask_reminders == ["design", "implement", "test"]

    def test_with_subtasks(self) -> None:
        r = parse("launch plan with subtasks research, draft, review", today=TODAY)
        assert r.reminder == "launch plan"
        assert r.subtask_reminders == ["research", "draft", "review"]

    # -- "including" delimiter --

    def test_including(self) -> None:
        r = parse("meeting prep including slides, handouts, agenda", today=TODAY)
        assert r.reminder == "meeting prep"
        assert r.subtask_reminders == ["slides", "handouts", "agenda"]

    # -- No subtasks --

    def test_no_delimiter_no_subtasks(self) -> None:
        r = parse("buy groceries tomorrow", today=TODAY)
        assert r.subtask_reminders == []

    def test_colon_no_items(self) -> None:
        """Colon at end with no items should not create empty subtasks."""
        r = parse("note:", today=TODAY)
        assert r.subtask_reminders == []

    # -- Metadata preserved alongside subtasks --

    def test_metadata_with_subtasks(self) -> None:
        r = parse("buy groceries tomorrow : milk, bread, eggs", today=TODAY)
        assert r.due_date is not None
        assert "groceries" in r.reminder.lower()
        assert r.subtask_reminders == ["milk", "bread", "eggs"]

    # -- Two-word "and" only (no commas) --

    def test_and_only(self) -> None:
        r = parse("errands: laundry and dishes", today=TODAY)
        assert r.subtask_reminders == ["laundry", "dishes"]


# ---------------------------------------------------------------------------
# replace_or_append_category helper — used by smart-add quick action buttons
# ---------------------------------------------------------------------------


class TestReplaceOrAppendCategory:
    """Pure text-mutation helper that replaces a span in the input
    with a new token, or appends if no such span exists. Exercised
    by AddTodoDialog's Priority / Date / Tag / Recurrence trigger
    buttons so the smart-add text stays in sync with the user's
    click-driven preset selections.
    """

    def test_replaces_existing_priority(self) -> None:
        from pytodo_qt.core.nlp_parser import replace_or_append_category

        text = "fix bug low priority tomorrow"
        result = parse(text, today=TODAY)
        new_text = replace_or_append_category(
            text, result.spans, EntityKind.PRIORITY, "high priority"
        )
        assert new_text == "fix bug high priority tomorrow"

    def test_appends_when_no_existing_priority(self) -> None:
        from pytodo_qt.core.nlp_parser import replace_or_append_category

        text = "fix bug"
        result = parse(text, today=TODAY)
        new_text = replace_or_append_category(
            text, result.spans, EntityKind.PRIORITY, "high priority"
        )
        assert new_text == "fix bug high priority"

    def test_replaces_existing_date(self) -> None:
        from pytodo_qt.core.nlp_parser import replace_or_append_category

        text = "call mom tomorrow"
        result = parse(text, today=TODAY)
        new_text = replace_or_append_category(text, result.spans, EntityKind.DATE, "next monday")
        assert new_text == "call mom next monday"

    def test_replaces_existing_recurrence(self) -> None:
        from pytodo_qt.core.nlp_parser import replace_or_append_category

        text = "standup daily"
        result = parse(text, today=TODAY)
        new_text = replace_or_append_category(text, result.spans, EntityKind.RECURRENCE, "weekly")
        assert new_text == "standup weekly"

    def test_append_only_mode_does_not_replace(self) -> None:
        """Tag mode: must append, not replace existing tags,
        because a task can have multiple tags."""
        from pytodo_qt.core.nlp_parser import replace_or_append_category

        text = "fix bug @work"
        result = parse(text, today=TODAY)
        new_text = replace_or_append_category(
            text, result.spans, EntityKind.TAG, "@urgent", append_only=True
        )
        assert new_text == "fix bug @work @urgent"

    def test_preserves_surrounding_reminder_text(self) -> None:
        from pytodo_qt.core.nlp_parser import replace_or_append_category

        text = "urgent fix report high priority friday"
        result = parse(text, today=TODAY)
        new_text = replace_or_append_category(
            text, result.spans, EntityKind.PRIORITY, "low priority"
        )
        assert "urgent" in new_text
        assert "low priority" in new_text
        assert "friday" in new_text
        assert "high priority" not in new_text

    def test_empty_text_append(self) -> None:
        from pytodo_qt.core.nlp_parser import replace_or_append_category

        new_text = replace_or_append_category("", [], EntityKind.PRIORITY, "high priority")
        assert new_text == "high priority"

    def test_trailing_space_append_does_not_double_space(self) -> None:
        from pytodo_qt.core.nlp_parser import replace_or_append_category

        new_text = replace_or_append_category("fix bug ", [], EntityKind.PRIORITY, "high priority")
        assert new_text == "fix bug high priority"


# ---------------------------------------------------------------------------
# TestFillerExtraction — connective / filler phrases removed from reminder
# ---------------------------------------------------------------------------


class TestFillerExtraction:
    """Filler phrases must be excluded from the reminder, with no false
    positives on legitimate reminder content (notably single particles
    like 'the', 'a', 'an' which are deliberately not in the dictionary).
    """

    def test_its_a_priority_pattern(self) -> None:
        # The case that motivated the redesign.
        result = parse("buy groceries @errands it's a high priority", today=TODAY)
        assert "it's a" not in result.reminder.lower()
        assert "buy groceries" in result.reminder.lower()
        assert result.priority == 1
        assert "@errands" in result.tags
        # Filler span emitted so the smart-input chip can render.
        filler_spans = [s for s in result.spans if s.kind == EntityKind.FILLER]
        assert any(s.display.lower() == "it's a" for s in filler_spans)

    def test_remind_me_to_prefix(self) -> None:
        result = parse("remind me to call mom tomorrow", today=TODAY)
        assert result.reminder == "call mom"
        assert any(
            s.kind == EntityKind.FILLER and s.display.lower() == "remind me to"
            for s in result.spans
        )

    def test_first_person_modal(self) -> None:
        result = parse("i need to pick up dry cleaning friday", today=TODAY)
        assert result.reminder == "pick up dry cleaning"
        assert any(
            s.kind == EntityKind.FILLER and s.display.lower() == "i need to" for s in result.spans
        )

    def test_dont_forget_to(self) -> None:
        result = parse("don't forget to feed the dog daily", today=TODAY)
        assert result.reminder == "feed the dog"
        assert result.recurrence_type == "daily"
        assert any(
            s.kind == EntityKind.FILLER and s.display.lower() == "don't forget to"
            for s in result.spans
        )

    def test_lets_prefix(self) -> None:
        result = parse("let's schedule a review next monday", today=TODAY)
        assert "let's" not in result.reminder.lower()
        # Verify the rest of the reminder survived.
        assert "schedule" in result.reminder
        assert "review" in result.reminder

    def test_we_need_to(self) -> None:
        result = parse("we need to plan vacation next month", today=TODAY)
        assert result.reminder == "plan vacation"

    def test_no_false_positive_on_the(self) -> None:
        # 'the' is intentionally NOT a filler — it's part of the reminder.
        result = parse("feed the dog", today=TODAY)
        assert result.reminder == "feed the dog"
        assert not any(s.kind == EntityKind.FILLER for s in result.spans)

    def test_no_false_positive_on_a(self) -> None:
        # 'a' alone is not a filler — single-particle handling is deferred.
        result = parse("buy a book", today=TODAY)
        assert "buy" in result.reminder
        assert "book" in result.reminder
        assert not any(s.kind == EntityKind.FILLER for s in result.spans)

    def test_no_filler_means_no_filler_span(self) -> None:
        result = parse("buy groceries tomorrow at 3pm", today=TODAY)
        assert not any(s.kind == EntityKind.FILLER for s in result.spans)

    def test_filler_inside_word_does_not_match(self) -> None:
        # A phrase like "i should" should not match inside 'fishing' or similar
        # word boundaries. Whole-word matching only.
        result = parse("go fishing tomorrow", today=TODAY)
        assert "fishing" in result.reminder
        assert not any(s.kind == EntityKind.FILLER for s in result.spans)

    def test_make_sure_to(self) -> None:
        result = parse("make sure to lock the door tonight", today=TODAY)
        assert "make sure to" not in result.reminder.lower()
        assert "lock the door" in result.reminder

    def test_filler_does_not_affect_other_extraction(self) -> None:
        # Adding filler in the middle of an entity-rich sentence must not
        # disturb date / time / priority / tag extraction.
        result = parse(
            "i need to finish the report by 5pm tomorrow @work p1",
            today=TODAY,
        )
        assert result.priority == 1
        assert result.due_time == time(17, 0)
        assert result.due_date is not None
        assert "@work" in result.tags
        assert "i need to" not in result.reminder.lower()


# ---------------------------------------------------------------------------
# TestSubtaskSpan — SUBTASK EntityKind span is emitted when subtasks recognized
# ---------------------------------------------------------------------------


class TestSubtaskSpan:
    """Recognized inline subtask syntax must emit a SUBTASK span so the
    smart input can render parse-time visual confirmation, alongside the
    parsed subtask_reminders list."""

    def test_colon_emits_subtask_span(self) -> None:
        result = parse("Buy groceries: milk, bread, eggs", today=TODAY)
        assert result.subtask_reminders == ["milk", "bread", "eggs"]
        sub_spans = [s for s in result.spans if s.kind == EntityKind.SUBTASK]
        assert len(sub_spans) == 1
        assert "Subtasks" in sub_spans[0].display
        assert "(3)" in sub_spans[0].display

    def test_with_tasks_emits_span(self) -> None:
        result = parse("Pack with tasks charger, passport", today=TODAY)
        assert result.subtask_reminders == ["charger", "passport"]
        sub_spans = [s for s in result.spans if s.kind == EntityKind.SUBTASK]
        assert len(sub_spans) == 1

    def test_no_delimiter_no_subtask_span(self) -> None:
        result = parse("Buy groceries", today=TODAY)
        assert result.subtask_reminders == []
        sub_spans = [s for s in result.spans if s.kind == EntityKind.SUBTASK]
        assert sub_spans == []

    def test_subtask_span_excluded_from_reminder(self) -> None:
        # The span covers the delimiter+items tail, so _build_reminder
        # produces only the parent text.
        result = parse("Plan trip: book flight, pack, set OOO", today=TODAY)
        assert result.reminder == "Plan trip"

    def test_subtask_span_position_in_original_text(self) -> None:
        text = "Buy groceries: milk, bread, eggs"
        result = parse(text, today=TODAY)
        sub_spans = [s for s in result.spans if s.kind == EntityKind.SUBTASK]
        assert len(sub_spans) == 1
        span = sub_spans[0]
        # Span starts at the colon and runs to end of text.
        assert text[span.start] == ":"
        assert span.end == len(text)


# ---------------------------------------------------------------------------
# TestPartOfDayPhrasing
# ---------------------------------------------------------------------------


class TestPartOfDayPhrasing:
    """The words around a part-of-day word: "this", early/late in either
    position, and connectives that carry no task content."""

    def test_this_before_a_narrowed_block(self) -> None:
        r = parse("walk this late afternoon", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "late_afternoon"
        assert r.due_date == TODAY

    def test_this_before_an_early_block(self) -> None:
        r = parse("walk this early afternoon", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "early_afternoon"
        assert r.due_date == TODAY

    def test_this_night(self) -> None:
        r = parse("walk this night", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "night"
        assert r.due_date == TODAY

    def test_early_before_this(self) -> None:
        r = parse("walk early this afternoon", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "early_afternoon"
        assert r.due_date == TODAY

    def test_late_before_this(self) -> None:
        r = parse("walk late this afternoon", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "late_afternoon"
        assert r.due_date == TODAY

    def test_a_part_of_day_carries_no_clock_time(self) -> None:
        for text in (
            "walk this afternoon",
            "walk afternoon",
            "walk in the morning",
            "walk tonight",
            "walk late this afternoon",
            "walk late afternoon",
        ):
            r = parse(text, today=TODAY)
            assert r.due_time is None, text
            assert r.due_time_block is not None, text

    def test_a_named_moment_keeps_its_clock_time(self) -> None:
        assert parse("walk at noon", today=TODAY).due_time == time(12, 0)
        assert parse("submit end of day", today=TODAY).due_time == time(17, 0)

    def test_explicit_time_with_a_part_of_day(self) -> None:
        r = parse("walk this afternoon at 3", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time == time(15, 0)
        assert r.due_time_block == "afternoon"
        assert r.due_date == TODAY

    def test_part_of_day_after_the_time_says_am_or_pm(self) -> None:
        assert parse("walk at 7 this evening", today=TODAY).due_time == time(19, 0)
        assert parse("walk at 9 tonight", today=TODAY).due_time == time(21, 0)
        assert parse("call at 11 this morning", today=TODAY).due_time == time(11, 0)
        assert parse("walk late night at 2", today=TODAY).due_time == time(2, 0)

    def test_part_of_day_before_the_time_says_am_or_pm(self) -> None:
        assert parse("walk tonight at 9", today=TODAY).due_time == time(21, 0)
        assert parse("walk morning at 9", today=TODAY).due_time == time(9, 0)

    def test_second_part_of_day_word_is_consumed(self) -> None:
        r = parse("walk first thing tomorrow morning", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "early_morning"
        assert r.due_date == date(2026, 3, 12)

    def test_tonight_is_today(self) -> None:
        r = parse("dinner with sam tonight", today=TODAY)
        assert r.reminder == "dinner with sam"
        assert r.due_time_block == "evening"
        assert r.due_date == TODAY

    def test_later_is_consumed_without_narrowing(self) -> None:
        r = parse("call back later this afternoon", today=TODAY)
        assert r.reminder == "call back"
        assert r.due_time_block == "afternoon"
        assert r.due_date == TODAY

    def test_late_tonight(self) -> None:
        r = parse("walk late tonight", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "late_evening"
        assert r.due_date == TODAY

    def test_early_tonight(self) -> None:
        r = parse("walk early tonight", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "early_evening"

    def test_modifier_before_a_date(self) -> None:
        r = parse("walk early tomorrow morning", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "early_morning"
        assert r.due_date == date(2026, 3, 12)
        assert r.due_time is None

    def test_modifier_before_a_day_name(self) -> None:
        r = parse("walk late friday afternoon", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "late_afternoon"
        assert r.due_date == date(2026, 3, 13)

    def test_in_the_afternoon(self) -> None:
        r = parse("walk in the afternoon", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "afternoon"

    def test_in_the_late_afternoon(self) -> None:
        r = parse("walk in the late afternoon", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "late_afternoon"

    def test_during_the_evening(self) -> None:
        r = parse("walk during the evening", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "evening"

    def test_early_in_the_morning(self) -> None:
        r = parse("walk early in the morning", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "early_morning"

    def test_first_thing_in_the_morning(self) -> None:
        r = parse("walk first thing in the morning", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "early_morning"

    def test_at_night(self) -> None:
        r = parse("walk at night", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "night"

    def test_late_at_night(self) -> None:
        r = parse("walk late at night", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "late_night"

    def test_at_noon(self) -> None:
        r = parse("walk at noon", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time == time(12, 0)

    def test_midday(self) -> None:
        r = parse("walk midday", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time == time(12, 0)

    def test_mid_afternoon(self) -> None:
        r = parse("walk mid afternoon", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "afternoon"

    def test_hyphenated_mid_morning(self) -> None:
        r = parse("walk mid-morning", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time_block == "morning"

    def test_one_span_covers_a_contiguous_phrase(self) -> None:
        text = "walk early this afternoon"
        r = parse(text, today=TODAY)
        blocks = [s for s in r.spans if s.kind == EntityKind.TIME_BLOCK]
        assert [text[s.start : s.end] for s in blocks] == ["early this afternoon"]
        assert blocks[0].display == "Early Afternoon"

    def test_modifier_that_is_task_content_is_left_alone(self) -> None:
        r = parse("pay late fee this afternoon", today=TODAY)
        assert r.reminder == "pay late fee"
        assert r.due_time_block == "afternoon"

    def test_modifier_not_next_to_the_phrase_is_left_alone(self) -> None:
        r = parse("early bird special tomorrow morning", today=TODAY)
        assert r.reminder == "early bird special"
        assert r.due_time_block == "morning"

    def test_modifier_without_a_matching_block_is_left_alone(self) -> None:
        # There is no "early night" block.
        r = parse("walk early at night", today=TODAY)
        assert r.reminder == "walk early"
        assert r.due_time_block == "night"

    def test_modifier_without_a_part_of_day_is_left_alone(self) -> None:
        r = parse("be early tomorrow", today=TODAY)
        assert r.reminder == "be early"
        assert r.due_time_block is None


# ---------------------------------------------------------------------------
# TestMomentPrepositions
# ---------------------------------------------------------------------------


class TestTimeWordsInReminderNames:
    @pytest.mark.parametrize(
        "text",
        [
            "set up morning routine",
            "buy morning coffee",
            "book the night train",
            "plan evening gown fitting",
            "good morning card for mom",
            "read the midnight library",
            "buy night light",
            "plan the noon meeting",
            "schedule early morning swim lessons",
        ],
    )
    def test_a_time_word_before_its_noun_is_not_a_schedule(self, text: str) -> None:
        result = parse(text, today=TODAY)
        assert result.reminder == text
        assert result.due_date is None
        assert result.due_time is None
        assert result.due_time_block is None
        assert result.priority is None

    @pytest.mark.parametrize(
        ("text", "name", "day", "clock", "block", "recurrence", "inferred"),
        [
            ("morning meeting", "meeting", TODAY, None, "morning", None, True),
            ("early evening walk", "walk", TODAY, None, "early_evening", None, True),
            ("end of day report", "report", TODAY, time(17), "evening", None, True),
            ("late afternoon snack daily", "snack", TODAY, None, "late_afternoon", "daily", False),
            ("afternoon snack daily", "snack", TODAY, None, "afternoon", "daily", False),
            ("midnight deadline sunday", "deadline", date(2026, 3, 15), time(0), None, None, False),
            ("evening meeting at 9", "meeting", TODAY, time(21), "evening", None, True),
            ("night shift at 11", "shift", TODAY, time(23), "night", None, True),
            (
                "attend evening meeting at 9",
                "attend evening meeting",
                TODAY,
                time(9),
                None,
                None,
                True,
            ),
        ],
    )
    def test_corpus_part_of_day_schedules(
        self,
        text: str,
        name: str,
        day: date,
        clock: time | None,
        block: str | None,
        recurrence: str | None,
        inferred: bool,
    ) -> None:
        result = parse(text, today=TODAY)
        assert result.reminder == name
        assert result.due_date == day
        assert result.due_time == clock
        assert result.due_time_block == block
        assert result.recurrence_type == recurrence
        assert result.due_date_inferred == inferred

    @pytest.mark.parametrize(
        ("text", "name", "block"),
        [
            ("morning call with Bob", "call with Bob", "morning"),
            ("afternoon tea with Ann", "tea with Ann", "afternoon"),
        ],
    )
    def test_a_leading_time_word_schedules_even_before_a_noun(
        self, text: str, name: str, block: str
    ) -> None:
        result = parse(text, today=TODAY)
        assert result.reminder == name
        assert result.due_date == TODAY
        assert result.due_time is None
        assert result.due_time_block == block

    @pytest.mark.parametrize(
        ("text", "name", "clock", "block", "priority", "tags"),
        [
            ("p1 evening meeting at 9", "meeting", time(21), "evening", 1, []),
            ("high priority morning pages", "pages", None, "morning", 1, []),
            ("#home night shift at 11", "shift", time(23), "night", None, ["@home"]),
            ("p1 tonight show Sam the photos", "show Sam the photos", None, "evening", 1, []),
            ("p1 #home early evening walk", "walk", None, "early_evening", 1, ["@home"]),
        ],
    )
    def test_leading_metadata_does_not_hide_a_scheduling_phrase(
        self,
        text: str,
        name: str,
        clock: time | None,
        block: str,
        priority: int | None,
        tags: list[str],
    ) -> None:
        result = parse(text, now=datetime.combine(TODAY, time(6)))
        assert result.reminder == name
        assert result.due_date == TODAY
        assert result.due_time == clock
        assert result.due_time_block == block
        assert result.priority == priority
        assert result.tags == tags

    @pytest.mark.parametrize(
        ("text", "name", "start", "end", "block"),
        [
            ("at 8 tonight show Sam the photos", "show Sam the photos", time(20), None, "evening"),
            ("at 8 evening meeting", "meeting", time(20), None, "evening"),
            ("by 8 morning pages", "pages", time(8), None, "morning"),
            ("around eight night shift", "shift", time(20), None, "night"),
            ("at eight thirty evening meeting", "meeting", time(20, 30), None, "evening"),
            ("8 pm early evening walk", "walk", time(20), None, "early_evening"),
            ("p1 at 8 p.m. evening meeting", "meeting", time(20), None, "evening"),
            ("20:00 evening meeting", "meeting", time(20), None, "evening"),
            ("from 8 to 9 evening meeting", "meeting", time(20), time(21), "evening"),
            ("between 8 and 9 evening meeting", "meeting", time(20), time(21), "evening"),
            ("8-9 evening meeting", "meeting", time(20), time(21), "evening"),
            ("8 to 9 evening meeting", "meeting", time(20), time(21), "evening"),
        ],
    )
    def test_a_leading_clock_time_does_not_hide_a_scheduling_phrase(
        self, text: str, name: str, start: time, end: time | None, block: str
    ) -> None:
        result = parse(text, now=datetime.combine(TODAY, time(6)))
        assert result.reminder == name
        assert result.due_date == TODAY
        assert result.due_time == start
        assert result.due_time_end == end
        assert result.due_time_block == block

    @pytest.mark.parametrize(
        "text",
        [
            "8 morning pages",
            "1 to 1 evening meeting",
            "2-1 evening win",
            "4 and 5 night shifts",
            "12 to 14 evening gowns",
            "2 4 6 morning drill",
            "at home evening meeting",
            "after evening meeting",
        ],
    )
    def test_a_number_that_is_no_time_is_part_of_the_name(self, text: str) -> None:
        result = parse(text, today=TODAY)
        assert result.reminder == text
        assert result.due_date is None
        assert result.due_time is None
        assert result.due_time_block is None

    @pytest.mark.parametrize(
        ("text", "name", "clock"),
        [
            ("at 8 buy morning coffee", "buy morning coffee", time(8)),
            ("at 8:30 2 evening pills", "2 evening pills", time(8, 30)),
            ("at eight thirty 2 evening pills", "2 evening pills", time(8, 30)),
            ("watch at 8 Tonight Show", "watch Tonight Show", time(8)),
        ],
    )
    def test_a_word_of_the_name_beside_a_leading_clock_time_still_counts(
        self, text: str, name: str, clock: time
    ) -> None:
        result = parse(text, now=datetime.combine(TODAY, time(6)))
        assert result.reminder == name
        assert result.due_time == clock
        assert result.due_time_block is None

    @pytest.mark.parametrize(
        ("text", "name", "tags"),
        [
            ("#home buy morning coffee", "buy morning coffee", ["@home"]),
            ("I need a night light", "night light", []),
        ],
    )
    def test_words_before_a_time_word_still_count(
        self, text: str, name: str, tags: list[str]
    ) -> None:
        result = parse(text, today=TODAY)
        assert result.reminder == name
        assert result.due_date is None
        assert result.due_time is None
        assert result.due_time_block is None
        assert result.tags == tags

    def test_an_explicit_block_does_not_consume_a_time_word_in_the_name(self) -> None:
        result = parse("buy morning coffee tomorrow evening", today=TODAY)
        assert result.reminder == "buy morning coffee"
        assert result.due_date == TODAY + timedelta(days=1)
        assert result.due_time_block == "evening"

    @pytest.mark.parametrize(
        ("text", "name", "clock"),
        [
            ("tonight show Sam the photos", "show Sam the photos", None),
            ("tonight show mom the garden at 8", "show mom the garden", time(20)),
            ("tonight show at 9", "show", time(21)),
            ("Tonight Show", "Show", None),
        ],
    )
    def test_leading_tonight_schedules_show(self, text: str, name: str, clock: time | None) -> None:
        result = parse(text, now=datetime.combine(TODAY, time(12)))
        assert result.reminder == name
        assert result.due_date == TODAY
        assert not result.due_date_inferred
        assert result.due_time == clock
        assert result.due_time_block == "evening"

    @pytest.mark.parametrize(
        "name", ["buy morning coffee", "watch late night show", "watch Tonight Show"]
    )
    def test_a_time_word_in_a_name_sets_no_time(self, name: str) -> None:
        result = parse(name, today=TODAY)
        assert result.reminder == name
        assert result.due_date is None
        assert result.due_time is None
        assert result.due_time_block is None

    @pytest.mark.parametrize(
        "name", ["buy morning coffee", "watch late night show", "watch Tonight Show"]
    )
    def test_an_adjective_does_not_change_a_separate_clock_time(self, name: str) -> None:
        result = parse(f"{name} at 3:30", today=TODAY)
        assert result.reminder == name
        assert result.due_time == time(15, 30)
        assert result.due_time_block is None

    @pytest.mark.parametrize(
        ("text", "name", "date_offset", "block"),
        [
            ("call mom in the morning", "call mom", 0, "morning"),
            ("call mom tomorrow morning", "call mom", 1, "morning"),
            ("gym morning", "gym", 0, "morning"),
        ],
    )
    def test_a_separate_time_word_still_schedules_the_reminder(
        self, text: str, name: str, date_offset: int, block: str
    ) -> None:
        result = parse(text, today=TODAY)
        assert result.reminder == name
        assert result.due_date == TODAY + timedelta(days=date_offset)
        assert result.due_time_block == block

    @pytest.mark.parametrize(
        ("text", "name", "block", "priority"),
        [
            ("tonight call mom", "call mom", "evening", None),
            ("call mom tonight about dinner", "call mom about dinner", "evening", None),
            ("morning call mom", "call mom", "morning", None),
            ("evening: water the plants", "water the plants", "evening", None),
            ("call bob morning urgent", "call bob", "morning", 1),
            ("call bob morning p1", "call bob", "morning", 1),
        ],
    )
    def test_time_words_that_read_as_schedules(
        self, text: str, name: str, block: str, priority: int | None
    ) -> None:
        result = parse(text, today=TODAY)
        assert result.reminder == name
        assert result.due_date == TODAY
        assert result.due_time is None
        assert result.due_time_block == block
        assert result.priority == priority
        assert not result.subtask_reminders


class TestMomentPrepositions:
    """A preposition directly before a word that names a moment is
    consumed with it, as it is before a numeric time."""

    def test_by_noon(self) -> None:
        r = parse("finish report by noon", today=TODAY)
        assert r.reminder == "finish report"
        assert r.due_time == time(12, 0)

    def test_before_noon(self) -> None:
        r = parse("walk before noon", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time == time(12, 0)

    def test_around_noon(self) -> None:
        assert parse("walk around noon", today=TODAY).reminder == "walk"

    def test_before_lunch(self) -> None:
        r = parse("walk before lunch", today=TODAY)
        assert r.reminder == "walk"
        assert r.due_time == time(12, 0)

    def test_after_lunch(self) -> None:
        assert parse("walk after lunch", today=TODAY).reminder == "walk"

    def test_for_lunch(self) -> None:
        r = parse("meet sam for lunch", today=TODAY)
        assert r.reminder == "meet sam"
        assert r.due_time == time(12, 0)

    def test_by_midnight(self) -> None:
        r = parse("submit by midnight", today=TODAY)
        assert r.reminder == "submit"
        assert r.due_time == time(0, 0)

    def test_by_eod(self) -> None:
        r = parse("send invoice by eod", today=TODAY)
        assert r.reminder == "send invoice"
        assert r.due_time == time(17, 0)

    def test_by_end_of_day(self) -> None:
        r = parse("send invoice by end of day", today=TODAY)
        assert r.reminder == "send invoice"
        assert r.due_time == time(17, 0)

    def test_one_span_covers_preposition_and_word(self) -> None:
        text = "finish report by noon"
        r = parse(text, today=TODAY)
        times = [text[s.start : s.end] for s in r.spans if s.kind == EntityKind.TIME]
        assert times == ["by noon"]

    def test_condition_after_the_moment_is_kept(self) -> None:
        r = parse("walk before noon if sunny", today=TODAY)
        assert r.reminder == "walk"
        assert r.conditions == [{"type": "if", "expression": "sunny"}]

    def test_meal_that_is_not_a_moment_keeps_its_phrase(self) -> None:
        # "dinner" names no clock time; the phrase is task content.
        r = parse("walk before dinner", today=TODAY)
        assert r.reminder == "walk before dinner"

    def test_preposition_before_other_words_is_left_alone(self) -> None:
        assert parse("call mom after work", today=TODAY).reminder == "call mom after work"


# ---------------------------------------------------------------------------
# TestBlockDateInference
# ---------------------------------------------------------------------------


class TestBlockDateInference:
    """A time block named without a date means its next occurrence."""

    BLOCKS = TimeBlockConfig()  # afternoon 12-17, late afternoon 14:30-17, night 21-06

    def _parse(self, text: str, hour: int, minute: int = 0):
        return parse(text, now=datetime.combine(TODAY, time(hour, minute)), time_blocks=self.BLOCKS)

    def test_block_still_to_come_is_today(self) -> None:
        r = self._parse("walk late afternoon", 9)
        assert r.due_time_block == "late_afternoon"
        assert r.due_date == TODAY

    def test_block_under_way_is_today(self) -> None:
        assert self._parse("walk late afternoon", 16).due_date == TODAY

    def test_block_that_has_ended_is_tomorrow(self) -> None:
        assert self._parse("walk late afternoon", 17).due_date == date(2026, 3, 12)
        assert self._parse("walk late afternoon", 20).due_date == date(2026, 3, 12)

    def test_block_crossing_midnight_is_today_all_day(self) -> None:
        assert self._parse("walk at night", 23, 30).due_date == TODAY
        assert self._parse("walk at night", 2).due_date == TODAY

    def test_explicit_date_is_kept(self) -> None:
        r = self._parse("walk friday late afternoon", 20)
        assert r.due_date == date(2026, 3, 13)

    def test_this_means_today_even_after_the_block(self) -> None:
        assert self._parse("walk this late afternoon", 20).due_date == TODAY

    def test_plain_block_follows_the_block_window(self) -> None:
        # Afternoon is 12:00-17:00.
        assert self._parse("walk in the afternoon", 16).due_date == TODAY
        assert self._parse("walk in the afternoon", 17).due_date == date(2026, 3, 12)

    def test_explicit_time_with_a_block_decides(self) -> None:
        assert self._parse("call mom late afternoon at 4pm", 15).due_date == TODAY
        assert self._parse("call mom late afternoon at 4pm", 16, 30).due_date == date(2026, 3, 12)

    def test_fixed_today_without_now_gives_that_date(self) -> None:
        assert parse("walk late afternoon", today=TODAY).due_date == TODAY

    def test_nothing_to_date_means_no_date(self) -> None:
        r = self._parse("walk", 9)
        assert r.due_date is None
        assert not r.due_date_inferred

    def test_clock_time_still_to_come_is_today(self) -> None:
        r = self._parse("walk at 3pm", 9)
        assert r.due_date == TODAY
        assert r.due_date_inferred

    def test_clock_time_that_has_passed_is_tomorrow(self) -> None:
        assert self._parse("walk at 3pm", 15).due_date == date(2026, 3, 12)
        assert self._parse("walk at 3pm", 18).due_date == date(2026, 3, 12)

    def test_time_range_follows_its_start(self) -> None:
        assert self._parse("walk between 2 and 4", 13).due_date == TODAY
        assert self._parse("walk between 2 and 4", 15).due_date == date(2026, 3, 12)

    def test_midnight_is_the_end_of_today(self) -> None:
        # 00:00 today has always passed, so "by midnight" is 00:00 tomorrow.
        r = self._parse("submit by midnight", 15)
        assert r.due_time == time(0, 0)
        assert r.due_date == date(2026, 3, 12)

    def test_written_date_is_not_marked_inferred(self) -> None:
        r = self._parse("walk tomorrow at 3pm", 9)
        assert r.due_date == date(2026, 3, 12)
        assert not r.due_date_inferred

    def test_this_is_a_written_date(self) -> None:
        assert not self._parse("walk this afternoon", 9).due_date_inferred

    def test_block_alone_is_marked_inferred(self) -> None:
        assert self._parse("walk late afternoon", 9).due_date_inferred

    def test_recurrence_date_is_not_marked_inferred(self) -> None:
        r = self._parse("walk every day at 9am", 12)
        assert r.due_date == TODAY
        assert not r.due_date_inferred


# ---------------------------------------------------------------------------
# TestDigitsDoNotCombine
# ---------------------------------------------------------------------------


class TestDigitsDoNotCombine:
    """Number words combine ("forty five"); digits side by side do not."""

    def test_date_then_duration(self) -> None:
        r = parse("tax return nov 20 3 days", today=TODAY)
        assert r.due_date == date(2026, 11, 20)
        assert r.estimated_minutes == 3 * 24 * 60
        assert r.reminder == "tax return"

    def test_date_then_hours(self) -> None:
        r = parse("meeting dec 31 2 hours", today=TODAY)
        assert r.due_date == date(2026, 12, 31)
        assert r.estimated_minutes == 120
        assert r.reminder == "meeting"

    def test_two_digit_tokens_are_two_numbers(self) -> None:
        r = parse("run 30 5 minutes", today=TODAY)
        assert r.estimated_minutes == 5
        assert r.reminder == "run 30"

    def test_number_words_still_combine(self) -> None:
        r = parse("read forty five minutes", today=TODAY)
        assert r.estimated_minutes == 45
        assert r.reminder == "read"

    def test_a_word_and_a_digit_do_not_combine(self) -> None:
        r = parse("read twenty 5 minutes", today=TODAY)
        assert r.estimated_minutes == 5

    def test_a_digit_and_a_word_do_not_combine(self) -> None:
        r = parse("read 20 five minutes", today=TODAY)
        assert r.estimated_minutes == 5


# ---------------------------------------------------------------------------
# TestTimeRangeEnds
# ---------------------------------------------------------------------------


class TestTimeRangeEnds:
    """Either end of a range may carry its own am/pm or be a 24-hour time."""

    @staticmethod
    def _range(text: str) -> tuple[time | None, time | None, str]:
        r = parse(text, today=TODAY)
        return r.due_time, r.due_time_end, r.reminder

    def test_am_pm_on_both_ends(self) -> None:
        assert self._range("standup 9am to 10am") == (time(9, 0), time(10, 0), "standup")

    def test_pm_on_both_ends(self) -> None:
        assert self._range("review 2pm to 4pm") == (time(14, 0), time(16, 0), "review")

    def test_across_noon(self) -> None:
        assert self._range("workshop 11am to 1pm") == (time(11, 0), time(13, 0), "workshop")

    def test_minutes_on_both_ends(self) -> None:
        assert self._range("standup 9:30am to 10:15am") == (time(9, 30), time(10, 15), "standup")

    def test_separate_am_pm_on_both_ends(self) -> None:
        assert self._range("standup 9 am to 10 am") == (time(9, 0), time(10, 0), "standup")

    def test_dotted_am_pm_on_both_ends(self) -> None:
        assert self._range("standup 9 a.m. to 10 a.m.") == (time(9, 0), time(10, 0), "standup")

    def test_from_to_with_attached_am_pm(self) -> None:
        assert self._range("review from 2pm to 4pm") == (time(14, 0), time(16, 0), "review")

    def test_between_and_with_attached_am_pm(self) -> None:
        assert self._range("review between 2pm and 4pm") == (time(14, 0), time(16, 0), "review")

    def test_am_pm_on_the_end_only(self) -> None:
        assert self._range("review 2 to 4pm") == (time(14, 0), time(16, 0), "review")

    def test_start_takes_the_half_that_runs_forward(self) -> None:
        assert self._range("brunch 10 to 2pm") == (time(10, 0), time(14, 0), "brunch")

    def test_am_pm_on_the_start_only(self) -> None:
        assert self._range("standup 9am to 11") == (time(9, 0), time(11, 0), "standup")

    def test_end_takes_the_half_that_runs_forward(self) -> None:
        assert self._range("workshop 11am to 1") == (time(11, 0), time(13, 0), "workshop")

    def test_dash_with_am_pm_on_the_end(self) -> None:
        assert self._range("review 2-4pm") == (time(14, 0), time(16, 0), "review")

    def test_dash_with_am_pm_on_both_ends(self) -> None:
        assert self._range("standup 9am-10am") == (time(9, 0), time(10, 0), "standup")

    def test_dash_with_minutes(self) -> None:
        assert self._range("standup 9:30-10:15") == (time(9, 30), time(10, 15), "standup")

    def test_dash_with_24_hour_times(self) -> None:
        assert self._range("review 14:00-15:00") == (time(14, 0), time(15, 0), "review")

    def test_en_dash(self) -> None:
        assert self._range("review 2–4pm") == (time(14, 0), time(16, 0), "review")

    def test_dash_with_separate_am_pm_still_works(self) -> None:
        assert self._range("review 2-4 pm") == (time(14, 0), time(16, 0), "review")

    def test_at_before_a_range_goes_with_it(self) -> None:
        assert self._range("standup at 9am to 10am") == (time(9, 0), time(10, 0), "standup")
        assert self._range("review at 2-4pm") == (time(14, 0), time(16, 0), "review")

    def test_range_chip_text(self) -> None:
        r = parse("standup 9am to 10am", today=TODAY)
        (span,) = [s for s in r.spans if s.kind is EntityKind.TIME]
        assert span.display == "9:00 AM–10:00 AM"

    def test_a_time_then_to_and_a_verb_is_not_a_range(self) -> None:
        r = parse("call at 3pm to discuss budget", today=TODAY)
        assert r.due_time == time(15, 0)
        assert r.due_time_end is None
        assert r.reminder == "call to discuss budget"

    def test_numbers_out_of_clock_range_are_not_a_range(self) -> None:
        r = parse("read pages 10-15", today=TODAY)
        assert r.due_time is None
        assert r.due_time_end is None

    def test_a_date_with_hyphens_is_not_a_range(self) -> None:
        r = parse("meeting 2026-11-20", today=TODAY)
        assert r.due_date == date(2026, 11, 20)
        assert r.due_time is None


# ---------------------------------------------------------------------------
# TestClausePunctuation
# ---------------------------------------------------------------------------


class TestClausePunctuation:
    """A comma, semicolon or sentence-ending full stop after a word does
    not stop the word being recognized, and is not left behind alone."""

    def test_comma_after_a_date(self) -> None:
        r = parse("submit report friday, p1", today=TODAY)
        assert r.due_date == date(2026, 3, 13)
        assert r.priority == 1
        assert r.reminder == "submit report"

    def test_comma_between_a_date_and_a_time(self) -> None:
        r = parse("submit report friday, at 3pm", today=TODAY)
        assert r.due_date == date(2026, 3, 13)
        assert r.due_time == time(15, 0)
        assert r.reminder == "submit report"

    def test_comma_after_a_time(self) -> None:
        r = parse("dentist at 3pm, bring forms", today=TODAY)
        assert r.due_time == time(15, 0)
        assert r.reminder == "dentist, bring forms"

    def test_comma_rejoins_the_word_before_it(self) -> None:
        r = parse("submit report tomorrow, then rest", today=TODAY)
        assert r.reminder == "submit report, then rest"

    def test_semicolon_after_a_date(self) -> None:
        r = parse("call mom friday; p1", today=TODAY)
        assert r.due_date == date(2026, 3, 13)
        assert r.reminder == "call mom"

    def test_full_stop_ending_the_text(self) -> None:
        r = parse("call mom friday.", today=TODAY)
        assert r.due_date == date(2026, 3, 13)
        assert r.reminder == "call mom"

    def test_full_stop_between_sentences_is_kept(self) -> None:
        r = parse("finish report friday. then rest", today=TODAY)
        assert r.reminder == "finish report. then rest"

    def test_date_first_leaves_no_leading_comma(self) -> None:
        r = parse("friday, call mom", today=TODAY)
        assert r.reminder == "call mom"

    def test_two_commas_do_not_double_up(self) -> None:
        r = parse("buy milk, friday, eggs", today=TODAY)
        assert r.reminder == "buy milk, eggs"

    def test_comma_in_the_title_is_untouched(self) -> None:
        r = parse("buy milk, eggs friday", today=TODAY)
        assert r.reminder == "buy milk, eggs"

    def test_span_stops_before_the_comma(self) -> None:
        text = "submit report friday, p1"
        r = parse(text, today=TODAY)
        (span,) = [s for s in r.spans if s.kind is EntityKind.DATE]
        assert text[span.start : span.end] == "friday"

    def test_dotted_am_pm_keeps_its_dots(self) -> None:
        r = parse("dentist tomorrow at 3 p.m., bring forms", today=TODAY)
        assert r.due_time == time(15, 0)
        assert r.reminder == "dentist, bring forms"

    def test_comma_inside_a_number_is_untouched(self) -> None:
        r = parse("pay 1,000 to bob friday", today=TODAY)
        assert r.reminder == "pay 1,000 to bob"

    def test_full_stop_inside_a_word_is_untouched(self) -> None:
        r = parse("review v2.5 friday", today=TODAY)
        assert r.reminder == "review v2.5"

    def test_date_with_a_comma_before_the_year(self) -> None:
        r = parse("meeting nov 20, 2026 at 3pm", today=TODAY)
        assert r.due_date == date(2026, 11, 20)
        assert r.reminder == "meeting"

    def test_exclamation_mark_still_sets_the_priority(self) -> None:
        r = parse("call mom tomorrow!", today=TODAY)
        assert r.priority == 1
        assert r.due_date == date(2026, 3, 12)
        assert r.reminder == "call mom"

    def test_punctuation_alone_stays_in_the_title(self) -> None:
        r = parse("wait ... friday", today=TODAY)
        assert r.reminder == "wait ..."

    def test_text_without_entities_is_returned_as_typed(self) -> None:
        assert parse("milk, eggs; bread.", today=TODAY).reminder == "milk, eggs; bread."


# ---------------------------------------------------------------------------
# TestRelativeDates
# ---------------------------------------------------------------------------


class TestRelativeDates:
    """An amount before "before" or "after" and a date moves the date.

    TODAY is Wednesday 2026-03-11, so "friday" is 2026-03-13.
    """

    def test_days_before_a_date(self) -> None:
        r = parse("send invoice 3 days before mar 20", today=TODAY)
        assert r.due_date == date(2026, 3, 17)
        assert r.reminder == "send invoice"

    def test_days_after_a_date(self) -> None:
        r = parse("send invoice 3 days after mar 20", today=TODAY)
        assert r.due_date == date(2026, 3, 23)
        assert r.reminder == "send invoice"

    def test_the_day_before_a_weekday(self) -> None:
        r = parse("send invoice the day before friday", today=TODAY)
        assert r.due_date == date(2026, 3, 12)
        assert r.reminder == "send invoice"

    def test_days_after_a_weekday(self) -> None:
        r = parse("send invoice 3 days after friday", today=TODAY)
        assert r.due_date == date(2026, 3, 16)

    def test_weeks(self) -> None:
        r = parse("send cards 2 weeks before dec 25", today=TODAY)
        assert r.due_date == date(2026, 12, 11)

    def test_a_week_after(self) -> None:
        r = parse("follow up a week after dec 1", today=TODAY)
        assert r.due_date == date(2026, 12, 8)

    def test_number_words(self) -> None:
        r = parse("send cards two weeks before dec 25", today=TODAY)
        assert r.due_date == date(2026, 12, 11)

    def test_a_month_is_a_calendar_month(self) -> None:
        r = parse("book venue a month before dec 25", today=TODAY)
        assert r.due_date == date(2026, 11, 25)

    def test_months_after_keep_to_the_end_of_a_shorter_month(self) -> None:
        r = parse("review 1 month after jan 31", today=TODAY)
        assert r.due_date == date(2027, 2, 28)

    def test_no_estimate_is_set(self) -> None:
        r = parse("send invoice 3 days before mar 20", today=TODAY)
        assert r.estimated_minutes is None
        assert [s.kind for s in r.spans] == [EntityKind.DATE]

    def test_span_covers_the_amount_and_the_date(self) -> None:
        text = "send invoice 3 days before mar 20"
        r = parse(text, today=TODAY)
        (span,) = r.spans
        assert text[span.start : span.end] == "3 days before mar 20"
        assert span.display == "Mar 17, 2026"

    def test_another_estimate_in_the_text_is_kept(self) -> None:
        r = parse("send invoice 3 days before mar 20 2 hours", today=TODAY)
        assert r.due_date == date(2026, 3, 17)
        assert r.estimated_minutes == 120
        assert r.reminder == "send invoice"

    def test_time_beside_it(self) -> None:
        r = parse("send invoice 3 days before mar 20 at 3pm", today=TODAY)
        assert r.due_date == date(2026, 3, 17)
        assert r.due_time == time(15, 0)

    def test_weekday_a_few_days_back_into_the_past_means_the_one_after(self) -> None:
        # Friday is in two days; three days before it was yesterday.
        r = parse("send invoice 3 days before friday", today=TODAY)
        assert r.due_date == date(2026, 3, 17)

    def test_weekday_a_week_or_more_back_is_left_as_written(self) -> None:
        r = parse("send invoice two weeks before friday", today=TODAY)
        assert r.due_date == date(2026, 2, 27)

    def test_written_date_in_the_past_is_left_as_written(self) -> None:
        r = parse("send invoice 3 days before mar 13", today=TODAY)
        assert r.due_date == date(2026, 3, 10)

    def test_before_without_an_amount_is_the_date_itself(self) -> None:
        r = parse("send invoice before friday", today=TODAY)
        assert r.due_date == date(2026, 3, 13)
        assert r.reminder == "send invoice"

    def test_hours_before_a_date_are_an_estimate(self) -> None:
        r = parse("prep 2 hours before friday", today=TODAY)
        assert r.due_date == date(2026, 3, 13)
        assert r.estimated_minutes == 120

    def test_amount_not_next_to_the_direction_is_an_estimate(self) -> None:
        r = parse("study 3 days friday", today=TODAY)
        assert r.due_date == date(2026, 3, 13)
        assert r.estimated_minutes == 3 * 24 * 60

    def test_reminder_phrase_is_not_a_relative_date(self) -> None:
        r = parse("send invoice remind me 3 days before friday", today=TODAY)
        assert r.due_date == date(2026, 3, 13)
        assert (r.remind_before_days, r.reminder_cadence) == (3, "once")

    def test_relative_date_and_a_reminder_together(self) -> None:
        r = parse("send invoice 3 days before mar 20 remind me the day before", today=TODAY)
        assert r.due_date == date(2026, 3, 17)
        assert (r.remind_before_days, r.reminder_cadence) == (1, "once")
        assert r.reminder == "send invoice"


# ---------------------------------------------------------------------------
# TestQuantityWordsAreNotClockTimes
# ---------------------------------------------------------------------------


class TestQuantityWordsAreNotClockTimes:
    """ "a", "an", "couple", "few" and "several" count things. A
    spelled-out clock time is not read from them."""

    def test_a_couple(self) -> None:
        r = parse("buy a couple apples", today=TODAY)
        assert r.due_time is None
        assert r.due_date is None
        assert r.reminder == "buy a couple apples"

    def test_a_few(self) -> None:
        r = parse("call a few people friday", today=TODAY)
        assert r.due_time is None
        assert r.due_date == date(2026, 3, 13)
        assert r.reminder == "call a few people"

    def test_several(self) -> None:
        r = parse("email several clients", today=TODAY)
        assert r.due_time is None
        assert r.reminder == "email several clients"

    def test_quantity_word_is_not_a_minute(self) -> None:
        # "two" is an hour; "few" after it is not its minutes.
        r = parse("pick two few-day trips", today=TODAY)
        assert r.due_time is None

    def test_a_couple_of_days_before_a_date(self) -> None:
        r = parse("send invoice a couple of days before mar 20", today=TODAY)
        assert r.due_date == date(2026, 3, 18)
        assert r.due_time is None
        assert r.reminder == "send invoice"

    def test_a_few_days_after_a_date(self) -> None:
        r = parse("send invoice a few days after mar 20", today=TODAY)
        assert r.due_date == date(2026, 3, 23)
        assert r.due_time is None

    def test_in_a_couple_days_is_still_a_date(self) -> None:
        r = parse("call bob in a couple days", today=TODAY)
        assert r.due_date == date(2026, 3, 13)
        assert r.due_time is None

    def test_several_hours_is_still_an_estimate(self) -> None:
        r = parse("wait several hours friday", today=TODAY)
        assert r.estimated_minutes == 5 * 60
        assert r.due_time is None

    def test_spelled_out_time_still_works(self) -> None:
        assert parse("call at two thirty", today=TODAY).due_time == time(14, 30)
        assert parse("meet at half past three", today=TODAY).due_time == time(15, 30)
        assert parse("standup nine a m", today=TODAY).due_time == time(9, 0)
        assert parse("meet at one", today=TODAY).due_time == time(13, 0)

    def test_a_quarter_past(self) -> None:
        r = parse("meet at a quarter past three", today=TODAY)
        assert r.due_time == time(15, 15)
        assert r.reminder == "meet"

    def test_a_quarter_to(self) -> None:
        r = parse("meet at a quarter to four", today=TODAY)
        assert r.due_time == time(15, 45)
        assert r.reminder == "meet"


# ---------------------------------------------------------------------------
# TestWordBeforeTheSubtaskColon
# ---------------------------------------------------------------------------


class TestWordBeforeTheSubtaskColon:
    """The word directly before an inline subtask list is still read:
    its colon belongs to the list, not to the word."""

    def test_the_input_fields_own_example(self) -> None:
        r = parse("Plan trip tomorrow at 3pm @errands p1: book flight, pack", today=TODAY)
        assert r.reminder == "Plan trip"
        assert r.priority == 1
        assert r.due_date == date(2026, 3, 12)
        assert r.due_time == time(15, 0)
        assert r.tags == ["@errands"]
        assert r.subtask_reminders == ["book flight", "pack"]

    def test_priority_before_the_colon(self) -> None:
        r = parse("Pack p1: socks, charger", today=TODAY)
        assert r.priority == 1
        assert r.reminder == "Pack"
        assert r.subtask_reminders == ["socks", "charger"]

    def test_date_before_the_colon(self) -> None:
        r = parse("Pack tomorrow: socks, charger", today=TODAY)
        assert r.due_date == date(2026, 3, 12)
        assert r.reminder == "Pack"

    def test_time_before_the_colon(self) -> None:
        r = parse("Pack tomorrow at 3pm: socks, charger", today=TODAY)
        assert r.due_time == time(15, 0)
        assert r.reminder == "Pack"

    def test_estimate_before_the_colon(self) -> None:
        r = parse("Pack 30 minutes: socks, charger", today=TODAY)
        assert r.estimated_minutes == 30
        assert r.reminder == "Pack"

    def test_plain_word_before_the_colon_is_unchanged(self) -> None:
        r = parse("Pack: socks, charger", today=TODAY)
        assert r.reminder == "Pack"
        assert r.subtask_reminders == ["socks", "charger"]

    def test_colon_ending_the_text_is_dropped_from_the_title(self) -> None:
        r = parse("Call mom tomorrow:", today=TODAY)
        assert r.due_date == date(2026, 3, 12)
        assert r.reminder == "Call mom"

    def test_colon_inside_a_clock_time_is_untouched(self) -> None:
        r = parse("Meeting at 3:30pm friday", today=TODAY)
        assert r.due_time == time(15, 30)
        assert r.reminder == "Meeting"

    def test_colon_inside_a_url_is_untouched(self) -> None:
        r = parse("see https://example.com/a:b friday", today=TODAY)
        assert r.reminder == "see https://example.com/a:b"

    def test_text_without_entities_keeps_its_colon(self) -> None:
        assert parse("watch dune:part two", today=TODAY).reminder == "watch dune:part two"


# ---------------------------------------------------------------------------
# TestBareNumberRanges
# ---------------------------------------------------------------------------


class TestBareNumberRanges:
    """Two numbers written without am/pm are a time range only when that
    reading holds up, and a date only after a word that says so."""

    @staticmethod
    def _read(text: str) -> tuple[str, date | None, time | None, time | None]:
        r = parse(text, today=TODAY)
        return r.reminder, r.due_date, r.due_time, r.due_time_end

    def test_range_after_a_counting_word_stays_in_the_title(self) -> None:
        assert self._read("read chapters 3-5") == ("read chapters 3-5", None, None, None)

    def test_spelled_range_after_a_counting_word(self) -> None:
        assert self._read("read chapters 3 to 5") == ("read chapters 3 to 5", None, None, None)

    def test_counting_word_with_a_date_elsewhere(self) -> None:
        reminder, due, start, end = self._read("exercises 1 to 3 friday")
        assert (reminder, due) == ("exercises 1 to 3", date(2026, 3, 13))
        assert (start, end) == (None, None)

    def test_range_that_runs_backwards_is_not_a_time(self) -> None:
        reminder, due, start, end = self._read("final 2-1 friday")
        assert (reminder, due) == ("final 2-1", date(2026, 3, 13))
        assert (start, end) == (None, None)

    def test_range_backwards_past_noon_is_not_a_time(self) -> None:
        # 6 would be read as 6 PM, before which 12 cannot come.
        assert self._read("party 6-12")[2:] == (None, None)

    def test_pages_are_not_a_date(self) -> None:
        assert self._read("read pages 10-15") == ("read pages 10-15", None, None, None)

    def test_two_numbers_are_not_a_date_without_a_date_word(self) -> None:
        reminder, due, _, _ = self._read("order 10-15 boxes")
        assert due is None
        assert reminder == "order 10-15 boxes"

    def test_two_numbers_after_a_date_word_are_a_date(self) -> None:
        assert self._read("report by 3-15")[:2] == ("report", date(2026, 3, 15))
        assert self._read("taxes due 10-15")[:2] == ("taxes", date(2026, 10, 15))

    def test_slash_date_is_unaffected(self) -> None:
        assert self._read("review 10/15")[:2] == ("review", date(2026, 10, 15))

    def test_iso_date_is_unaffected(self) -> None:
        assert self._read("meeting 2026-11-20")[:2] == ("meeting", date(2026, 11, 20))

    def test_plain_bare_range_is_still_a_time_range(self) -> None:
        assert self._read("meeting 2-4")[2:] == (time(14, 0), time(16, 0))
        assert self._read("meeting 9-11")[2:] == (time(9, 0), time(11, 0))
        assert self._read("call 9-5 friday")[2:] == (time(9, 0), time(17, 0))
        assert self._read("study 3 to 5")[2:] == (time(15, 0), time(17, 0))

    def test_range_followed_by_other_words_is_still_a_time_range(self) -> None:
        reminder, _, start, end = self._read("meeting 2-4 with bob")
        assert (reminder, start, end) == ("meeting with bob", time(14, 0), time(16, 0))

    def test_am_pm_makes_it_a_time_range_after_a_counting_word(self) -> None:
        reminder, _, start, end = self._read("chapters 3-5pm")
        assert (reminder, start, end) == ("chapters", time(15, 0), time(17, 0))

    def test_range_across_midnight_with_am_pm_is_kept(self) -> None:
        assert self._read("shift 10pm-2am")[2:] == (time(22, 0), time(2, 0))


# ---------------------------------------------------------------------------
# TestCoupleAndFewEstimates
# ---------------------------------------------------------------------------


class TestCoupleAndFewEstimates:
    """ "a couple of hours" and "a few minutes" are duration estimates,
    read whole so that no "a" or "of" is left in the title."""

    def test_a_couple_of_hours(self) -> None:
        r = parse("study a couple of hours", today=TODAY)
        assert r.estimated_minutes == 120
        assert r.reminder == "study"

    def test_a_couple_hours(self) -> None:
        r = parse("study a couple hours", today=TODAY)
        assert r.estimated_minutes == 120
        assert r.reminder == "study"

    def test_couple_of_hours_without_the_article(self) -> None:
        r = parse("study couple of hours friday", today=TODAY)
        assert r.estimated_minutes == 120
        assert r.due_date == date(2026, 3, 13)
        assert r.reminder == "study"

    def test_a_few_hours(self) -> None:
        r = parse("read a few hours tomorrow", today=TODAY)
        assert r.estimated_minutes == 180
        assert r.reminder == "read"

    def test_a_few_minutes_beside_a_time(self) -> None:
        r = parse("nap a few minutes at 3pm", today=TODAY)
        assert r.estimated_minutes == 3
        assert r.due_time == time(15, 0)
        assert r.reminder == "nap"

    def test_a_couple_of_days(self) -> None:
        r = parse("work a couple of days", today=TODAY)
        assert r.estimated_minutes == 2 * 24 * 60
        assert r.reminder == "work"

    def test_span_covers_the_article_and_the_of(self) -> None:
        text = "study a couple of hours"
        r = parse(text, today=TODAY)
        (span,) = [s for s in r.spans if s.kind is EntityKind.ESTIMATE]
        assert text[span.start : span.end] == "a couple of hours"

    def test_in_a_couple_of_days_is_still_a_date(self) -> None:
        r = parse("call bob in a couple of days", today=TODAY)
        assert r.due_date == date(2026, 3, 13)
        assert r.estimated_minutes is None
        assert r.reminder == "call bob"

    def test_a_couple_of_things_is_not_an_estimate(self) -> None:
        r = parse("buy a couple of apples", today=TODAY)
        assert r.estimated_minutes is None
        assert r.reminder == "buy a couple of apples"

    def test_relative_date_and_reminder_still_take_the_amount(self) -> None:
        r = parse("send invoice a couple of days before mar 20", today=TODAY)
        assert r.due_date == date(2026, 3, 18)
        assert r.estimated_minutes is None
        r = parse("pay rent friday remind me a couple of days before", today=TODAY)
        assert r.remind_before_days == 2
        assert r.estimated_minutes is None


# ---------------------------------------------------------------------------
# TestFuzzyPhrasesMatchWordByWord
# ---------------------------------------------------------------------------


class TestFuzzyPhrasesMatchWordByWord:
    """A mistyped priority phrase is recognized only when each typed
    word is one of the phrase's words, allowing for typos."""

    def test_wait_a_is_not_can_wait(self) -> None:
        r = parse("wait a couple of days", today=TODAY)
        assert r.priority is None
        assert r.reminder == "wait"
        assert r.estimated_minutes == 2 * 24 * 60

    def test_a_shared_word_is_not_enough(self) -> None:
        for text in ("call a wait list", "not a priority", "wait a minute"):
            r = parse(text, today=TODAY)
            assert r.priority is None, text
            assert not [s for s in r.spans if s.kind is EntityKind.PRIORITY], text

    def test_exact_phrase_still_matches(self) -> None:
        r = parse("this can wait", today=TODAY)
        assert r.priority == 3
        assert r.reminder == "this"

    def test_typo_in_one_word_still_matches(self) -> None:
        for text, level in (
            ("report hihg priority", 1),
            ("report high prioirty", 1),
            ("report cant wait", 3),
            ("report can wiat", 3),
            ("report low priorty", 3),
            ("report not importnt", 3),
        ):
            r = parse(text, today=TODAY)
            assert r.priority == level, text
            assert r.reminder == "report", text

    def test_words_in_another_order_still_match(self) -> None:
        r = parse("report priority high", today=TODAY)
        assert r.priority == 1
        assert r.reminder == "report"

    def test_fuzzy_match_is_still_marked_uncertain(self) -> None:
        r = parse("report hihg priority", today=TODAY)
        (span,) = [s for s in r.spans if s.kind is EntityKind.PRIORITY]
        assert span.confidence < 1.0
        assert span.matched == "high priority"


# ---------------------------------------------------------------------------
# TestFrequencyWordTypos
# ---------------------------------------------------------------------------


class TestFrequencyWordTypos:
    """A word is read as a mistyped frequency word only when it has the
    shape of a typo: the same first letter, and a length within one."""

    def test_minute_is_not_minutely(self) -> None:
        r = parse("nap one minute", today=TODAY)
        assert r.recurrence_type is None
        assert r.estimated_minutes == 1
        assert r.reminder == "nap"

    def test_wait_a_minute(self) -> None:
        r = parse("wait a minute", today=TODAY)
        assert r.recurrence_type is None
        assert r.reminder == "wait"

    def test_minute_as_an_ordinary_word(self) -> None:
        r = parse("minute meeting notes", today=TODAY)
        assert r.recurrence_type is None
        assert r.reminder == "minute meeting notes"

    def test_real_words_that_look_like_frequency_words(self) -> None:
        for text in ("finish annual report", "update manually", "pack lightly", "hold tightly"):
            r = parse(text, today=TODAY)
            assert r.recurrence_type is None, text
            assert r.reminder == text, text
            assert not [s for s in r.spans if s.kind is EntityKind.RECURRENCE], text

    def test_typos_are_still_read(self) -> None:
        for text, kind, interval in (
            ("stand up daly", "daily", 1),
            ("sync weeky", "weekly", 1),
            ("review budget montly", "monthly", 1),
            ("check minutly", "minutely", 1),
            ("backup houly", "minutely", 60),
            ("backup nighty", "daily", 1),
        ):
            r = parse(text, today=TODAY)
            assert (r.recurrence_type, r.recurrence_interval) == (kind, interval), text

    def test_typo_is_still_marked_uncertain(self) -> None:
        r = parse("stand up daly", today=TODAY)
        (span,) = [s for s in r.spans if s.kind is EntityKind.RECURRENCE]
        assert span.confidence < 1.0
        assert span.matched == "daily"

    def test_exact_forms_are_unchanged(self) -> None:
        assert parse("check email minutely", today=TODAY).recurrence_type == "minutely"
        assert parse("review annually", today=TODAY).recurrence_type == "yearly"
        r = parse("check every 5 minutes", today=TODAY)
        assert (r.recurrence_type, r.recurrence_interval) == ("minutely", 5)
        assert parse("check every minute", today=TODAY).recurrence_type == "minutely"


# ---------------------------------------------------------------------------
# TestColonTimesFollowTheBareHourRule
# ---------------------------------------------------------------------------


class TestColonTimesFollowTheBareHourRule:
    """A time written with a colon and no am/pm gets the half of the day
    a bare hour gets: "at 8:30" follows "at 8"."""

    @staticmethod
    def _time(text: str) -> time | None:
        return parse(text, today=TODAY).due_time

    def test_tonight(self) -> None:
        assert self._time("meet tonight at 8") == time(20, 0)
        assert self._time("meet tonight at 8:30") == time(20, 30)

    def test_this_evening(self) -> None:
        assert self._time("meet this evening at 7:15") == time(19, 15)

    def test_this_afternoon_before_or_after_the_time(self) -> None:
        assert self._time("meet this afternoon at 2:30") == time(14, 30)
        assert self._time("meet at 2:30 this afternoon") == time(14, 30)

    def test_a_block_word_gives_the_half(self) -> None:
        assert self._time("dinner at 7") == time(19, 0)
        assert self._time("dinner at 7:30") == time(19, 30)

    def test_morning(self) -> None:
        assert self._time("meet tomorrow morning at 3:30") == time(3, 30)
        assert self._time("meet tomorrow morning at 12:30") == time(0, 30)

    def test_without_context_one_to_six_is_the_afternoon(self) -> None:
        assert self._time("meet at 3") == time(15, 0)
        assert self._time("meet at 3:30") == time(15, 30)
        assert self._time("meet at 1:00") == time(13, 0)
        assert self._time("meet at 6:45") == time(18, 45)

    def test_without_context_seven_to_twelve_is_as_written(self) -> None:
        assert self._time("meet at 7:30") == time(7, 30)
        assert self._time("meet at 11:45") == time(11, 45)
        assert self._time("meet at 12:30") == time(12, 30)

    def test_without_a_lead_in(self) -> None:
        assert self._time("meet 3:30") == time(15, 30)

    def test_am_pm_written_out_wins(self) -> None:
        assert self._time("flight at 5:10am") == time(5, 10)
        assert self._time("flight at 5:10 am") == time(5, 10)
        assert self._time("meet tonight at 3:30am") == time(3, 30)
        assert self._time("meet at 3:30pm") == time(15, 30)
        assert self._time("meet at 3:30 pm") == time(15, 30)

    def test_leading_zero_is_a_24_hour_time(self) -> None:
        assert self._time("flight at 05:10") == time(5, 10)
        assert self._time("meet at 03:30") == time(3, 30)
        assert self._time("meet tonight at 08:30") == time(8, 30)

    def test_24_hour_times_are_as_written(self) -> None:
        assert self._time("meet at 15:30") == time(15, 30)
        assert self._time("meet at 0:30") == time(0, 30)

    def test_title_and_span_are_unchanged(self) -> None:
        text = "meet tonight at 8:30"
        r = parse(text, today=TODAY)
        assert r.reminder == "meet"
        (span,) = [s for s in r.spans if s.kind is EntityKind.TIME]
        assert text[span.start : span.end] == "at 8:30"
        assert span.display == "8:30 PM"


# ---------------------------------------------------------------------------
# TestColonPairsThatAreNotTimes
# ---------------------------------------------------------------------------


class TestColonPairsThatAreNotTimes:
    """Two numbers with a colon are a clock time only with two digits of
    minutes, and not directly after a word for something counted."""

    @staticmethod
    def _read(text: str) -> tuple[str, date | None, time | None]:
        r = parse(text, today=TODAY)
        return r.reminder, r.due_date, r.due_time

    def test_single_digit_after_the_colon(self) -> None:
        assert self._read("mix paint 3:1") == ("mix paint 3:1", None, None)

    def test_single_digit_after_a_lead_in(self) -> None:
        assert self._read("meet at 3:5") == ("meet at 3:5", None, None)

    def test_after_a_counting_word(self) -> None:
        assert self._read("verse 3:16") == ("verse 3:16", None, None)
        assert self._read("ratio 4:30") == ("ratio 4:30", None, None)

    def test_after_a_counting_word_with_a_date_elsewhere(self) -> None:
        assert self._read("score 21:15 friday") == ("score 21:15", date(2026, 3, 13), None)

    def test_date_beside_a_ratio_is_still_read(self) -> None:
        reminder, due, due_time = self._read("mix paint 3:1 tomorrow")
        assert (reminder, due, due_time) == ("mix paint 3:1", date(2026, 3, 12), None)

    def test_am_pm_makes_it_a_time_after_a_counting_word(self) -> None:
        reminder, _, due_time = self._read("chapter 4:30pm")
        assert (reminder, due_time) == ("chapter", time(16, 30))

    def test_two_digit_minutes_are_still_a_time(self) -> None:
        assert self._read("meet at 3:05")[2] == time(15, 5)
        assert self._read("call bob 3:30")[2] == time(15, 30)
        assert self._read("meet at 14:00")[2] == time(14, 0)

    def test_range_needs_two_digit_minutes_too(self) -> None:
        r = parse("standup 9:3-10:15", today=TODAY)
        assert r.due_time is None
        assert r.due_time_end is None

    def test_range_with_minutes_is_still_read(self) -> None:
        r = parse("standup 9:30-10:15", today=TODAY)
        assert (r.due_time, r.due_time_end) == (time(9, 30), time(10, 15))
        r = parse("meet from 9:30 to 10:15", today=TODAY)
        assert (r.due_time, r.due_time_end) == (time(9, 30), time(10, 15))


# ---------------------------------------------------------------------------
# TestLabelsAreNotSubtaskLists
# ---------------------------------------------------------------------------


class TestLabelsAreNotSubtaskLists:
    """A colon after a label word says what the text is about. It does
    not start a list of subtasks."""

    @pytest.mark.parametrize("prefix", ["remind me", "remind me to", "don't forget"])
    def test_filler_alone_before_a_colon(self, prefix: str) -> None:
        r = parse(f"{prefix}: call bob at 9", now=datetime(2026, 3, 11, 9, 30))
        assert r.reminder == "call bob"
        assert r.due_date == TODAY + timedelta(days=1)
        assert r.due_time == time(9)
        assert not r.subtask_reminders
        assert not any(span.kind is EntityKind.SUBTASK for span in r.spans)

    def test_list_after_a_filler_colon(self) -> None:
        r = parse("p1 remind me: groceries: milk, bread", today=TODAY)
        assert r.reminder == "groceries"
        assert r.priority == 1
        assert r.subtask_reminders == ["milk", "bread"]

    def test_re(self) -> None:
        r = parse("email re: budget", today=TODAY)
        assert r.reminder == "email re: budget"
        assert r.subtask_reminders == []

    def test_re_with_commas_after_it(self) -> None:
        r = parse("email re: budget, hiring", today=TODAY)
        assert r.reminder == "email re: budget, hiring"
        assert r.subtask_reminders == []

    def test_other_labels(self) -> None:
        for text in (
            "fwd: invoice from bob",
            "note: call bob",
            "todo: buy milk",
            "fyi: server down",
        ):
            r = parse(text, today=TODAY)
            assert r.reminder == text, text
            assert r.subtask_reminders == [], text
            assert not [s for s in r.spans if s.kind is EntityKind.SUBTASK], text

    def test_label_in_capitals(self) -> None:
        r = parse("RE: budget review tomorrow", today=TODAY)
        assert r.reminder == "RE: budget review"
        assert r.due_date == date(2026, 3, 12)

    def test_the_rest_of_the_text_is_still_read(self) -> None:
        r = parse("Note: call bob friday p1", today=TODAY)
        assert r.reminder == "Note: call bob"
        assert r.due_date == date(2026, 3, 13)
        assert r.priority == 1

    def test_a_list_after_a_label_is_still_a_list(self) -> None:
        r = parse("email bob re: trip: tickets, hotel", today=TODAY)
        assert r.reminder == "email bob re: trip"
        assert r.subtask_reminders == ["tickets", "hotel"]

    def test_any_other_word_still_starts_a_list(self) -> None:
        r = parse("Pack: socks", today=TODAY)
        assert r.reminder == "Pack"
        assert r.subtask_reminders == ["socks"]
        r = parse("prepare notes: agenda, minutes", today=TODAY)
        assert r.reminder == "prepare notes"
        assert r.subtask_reminders == ["agenda", "minutes"]


# ---------------------------------------------------------------------------
# TestBareNumbersAreNotTimesOrDates
# ---------------------------------------------------------------------------


class TestBareNumbersAreNotTimesOrDates:
    """Numbers said one after another are not a clock time unless they
    are said the way a time is, and are not a date on their own."""

    @staticmethod
    def _read(text: str) -> tuple[str, date | None, time | None]:
        r = parse(text, today=TODAY)
        return r.reminder, r.due_date, r.due_time

    def test_counting_aloud(self) -> None:
        assert self._read("read one two three") == ("read one two three", None, None)

    def test_two_small_numbers(self) -> None:
        assert self._read("pick two three items") == ("pick two three items", None, None)
        assert self._read("call five nine times") == ("call five nine times", None, None)

    def test_two_digit_numbers_alone(self) -> None:
        assert self._read("buy 5 9 volt batteries") == ("buy 5 9 volt batteries", None, None)

    def test_minute_under_ten_with_oh(self) -> None:
        assert self._read("meet at nine oh five") == ("meet", TODAY, time(9, 5))

    def test_minute_under_ten_written_with_two_digits(self) -> None:
        assert self._read("meet at 9 05") == ("meet", TODAY, time(9, 5))

    def test_minutes_of_ten_or_more_are_unchanged(self) -> None:
        assert self._read("meet at two thirty")[2] == time(14, 30)
        assert self._read("meet eleven fifteen")[2] == time(11, 15)
        assert self._read("meet at three forty five")[2] == time(15, 45)
        assert self._read("meet at ten ten")[2] == time(10, 10)
        assert self._read("meet at 9 30")[2] == time(9, 30)

    def test_hour_with_am_pm_is_unchanged(self) -> None:
        assert self._read("six thirty pm run") == ("run", TODAY, time(18, 30))
        assert self._read("standup nine a m")[2] == time(9, 0)

    def test_hour_followed_by_a_small_number_is_the_hour_alone(self) -> None:
        assert self._read("meet at nine five") == ("meet five", TODAY, time(9, 0))

    def test_named_dates_are_unchanged(self) -> None:
        assert self._read("party on the 5th")[1] == date(2026, 4, 5)
        assert self._read("party march 20")[1] == date(2026, 3, 20)


# ---------------------------------------------------------------------------
# TestNamedMomentsInRanges
# ---------------------------------------------------------------------------


class TestNamedMomentsInRanges:
    """ "noon" and "midnight" can be either end of a time range, and
    "until" before a time of day is a time, not a recurrence end."""

    @staticmethod
    def _range(text: str) -> tuple[str, time | None, time | None]:
        r = parse(text, today=TODAY)
        return r.reminder, r.due_time, r.due_time_end

    def test_moment_as_the_end(self) -> None:
        assert self._range("work 9am to noon") == ("work", time(9, 0), time(12, 0))
        assert self._range("shift 8pm to midnight") == ("shift", time(20, 0), time(0, 0))

    def test_moment_as_the_start(self) -> None:
        assert self._range("lunch noon to 1pm") == ("lunch", time(12, 0), time(13, 0))

    def test_both_ends(self) -> None:
        assert self._range("work from noon to midnight") == ("work", time(12, 0), time(0, 0))

    def test_bare_hour_before_a_moment_runs_up_to_it(self) -> None:
        assert self._range("work from 10 to noon") == ("work", time(10, 0), time(12, 0))
        assert self._range("work 10 to noon") == ("work", time(10, 0), time(12, 0))
        assert self._range("shift 8 to midnight") == ("shift", time(20, 0), time(0, 0))

    def test_bare_hour_after_a_moment_follows_it(self) -> None:
        assert self._range("lunch noon to 1") == ("lunch", time(12, 0), time(13, 0))
        assert self._range("shift from midnight to 6") == ("shift", time(0, 0), time(6, 0))

    def test_minutes_after_a_moment(self) -> None:
        assert self._range("nap noon to 12:30") == ("nap", time(12, 0), time(12, 30))

    def test_until_as_the_connector(self) -> None:
        r = parse("standup from 9am until noon tomorrow", today=TODAY)
        assert (r.due_time, r.due_time_end) == (time(9, 0), time(12, 0))
        assert r.due_date == date(2026, 3, 12)
        assert r.reminder == "standup"
        assert r.recurrence_end_date is None

    def test_range_chip_text(self) -> None:
        r = parse("work 9am to noon", today=TODAY)
        (span,) = [s for s in r.spans if s.kind is EntityKind.TIME]
        assert span.display == "9:00 AM–12:00 PM"

    def test_until_a_clock_time_is_a_time(self) -> None:
        r = parse("study until 5pm", today=TODAY)
        assert r.due_time == time(17, 0)
        assert r.recurrence_end_date is None
        assert r.reminder == "study"

    def test_till_a_clock_time_is_a_time(self) -> None:
        r = parse("study till 5pm", today=TODAY)
        assert r.due_time == time(17, 0)
        assert r.reminder == "study"

    def test_until_a_moment_is_a_time(self) -> None:
        r = parse("open until noon", today=TODAY)
        assert r.due_time == time(12, 0)
        assert r.recurrence_end_date is None
        assert r.reminder == "open"

    def test_until_a_day_is_still_a_recurrence_end(self) -> None:
        r = parse("walk until friday", today=TODAY)
        assert r.recurrence_end_date == date(2026, 3, 13)
        assert r.due_time is None
        r = parse("run every day until dec 1", today=TODAY)
        assert r.recurrence_type == "daily"
        assert r.recurrence_end_date == date(2026, 12, 1)

    def test_a_moment_alone_is_unchanged(self) -> None:
        assert self._range("meet at noon") == ("meet", time(12, 0), None)
        assert self._range("meet by noon") == ("meet", time(12, 0), None)

    def test_ranges_without_a_moment_are_unchanged(self) -> None:
        assert self._range("work 9 to 5") == ("work", time(9, 0), time(17, 0))
        assert self._range("meeting 2-4") == ("meeting", time(14, 0), time(16, 0))
        assert self._range("review from 2pm to 4pm") == ("review", time(14, 0), time(16, 0))


# ---------------------------------------------------------------------------
# TestUntilABareHour
# ---------------------------------------------------------------------------


class TestUntilABareHour:
    """ "until 5" is a time of day, like "until 5pm". A day after "until"
    is still the end of a recurrence."""

    @staticmethod
    def _parse(text: str):
        return parse(text, now=datetime(2026, 3, 11, 9, 0))

    def test_until_a_bare_hour_is_a_time(self) -> None:
        r = self._parse("study until 5")
        assert r.due_time == time(17, 0)
        assert r.recurrence_end_date is None
        assert r.reminder == "study"

    def test_until_a_spelled_hour(self) -> None:
        r = self._parse("study until five")
        assert r.due_time == time(17, 0)
        assert r.recurrence_end_date is None

    def test_hour_with_a_day_after_it(self) -> None:
        r = self._parse("open until 9 friday")
        assert r.due_time == time(9, 0)
        assert r.due_date == date(2026, 3, 13)
        assert r.recurrence_end_date is None
        assert r.reminder == "open"

    def test_range_closed_by_until(self) -> None:
        r = self._parse("study from 2 until 5")
        assert (r.due_time, r.due_time_end) == (time(14, 0), time(17, 0))
        assert r.reminder == "study"

    def test_number_with_a_month_is_still_an_end_date(self) -> None:
        assert self._parse("walk until 5 dec").recurrence_end_date == date(2026, 12, 5)
        assert self._parse("walk until dec 5").recurrence_end_date == date(2026, 12, 5)

    def test_number_past_twelve_is_still_an_end_date(self) -> None:
        r = self._parse("walk until 15")
        assert r.recurrence_end_date == date(2026, 3, 15)
        assert r.due_time is None

    def test_duration_after_until_is_unchanged(self) -> None:
        r = self._parse("diet until 3 weeks are up")
        assert r.recurrence_type == "weekly"
        assert r.due_time is None

    def test_until_a_weekday_is_unchanged(self) -> None:
        assert self._parse("walk until friday").recurrence_end_date == date(2026, 3, 13)

    def test_until_the_fifth_is_a_day_of_the_month(self) -> None:
        # The 5th of March has passed; the next one is in April.
        assert self._parse("walk until the 5th").recurrence_end_date == date(2026, 4, 5)
        assert self._parse("walk until the fifth").recurrence_end_date == date(2026, 4, 5)

    def test_until_a_day_still_to_come_this_month(self) -> None:
        assert self._parse("walk until the 20th").recurrence_end_date == date(2026, 3, 20)

    def test_until_the_fifth_of_a_month_is_unchanged(self) -> None:
        assert self._parse("walk until the 5th of may").recurrence_end_date == date(2026, 5, 5)

    def test_ordinal_end_leaves_the_rest_of_the_text(self) -> None:
        r = self._parse("walk daily until the 20th p1")
        assert r.recurrence_type == "daily"
        assert r.recurrence_end_date == date(2026, 3, 20)
        assert r.priority == 1
        assert r.reminder == "walk"


# ---------------------------------------------------------------------------
# TestClockTimesAtNight
# ---------------------------------------------------------------------------


class TestClockTimesAtNight:
    """Placed at night, twelve is midnight and one to four are the small
    hours, on the calendar day after the night named.

    It is 3 PM on Wednesday 2026-03-11.
    """

    @staticmethod
    def _parse(text: str):
        return parse(text, now=datetime(2026, 3, 11, 15, 0))

    def _when(self, text: str) -> tuple[date | None, time | None]:
        r = self._parse(text)
        return r.due_date, r.due_time

    def test_tonight_at_twelve_is_midnight(self) -> None:
        assert self._when("call tonight at 12") == (date(2026, 3, 12), time(0, 0))
        assert self._when("call tonight at twelve") == (date(2026, 3, 12), time(0, 0))

    def test_tonight_at_half_past_twelve(self) -> None:
        assert self._when("call tonight at 12:30") == (date(2026, 3, 12), time(0, 30))
        assert self._when("call tonight at twelve thirty") == (date(2026, 3, 12), time(0, 30))

    def test_tonight_at_midnight_is_the_night_ahead(self) -> None:
        assert self._when("call tonight at midnight") == (date(2026, 3, 12), time(0, 0))

    def test_am_written_out_after_tonight(self) -> None:
        assert self._when("call tonight at 12:30am") == (date(2026, 3, 12), time(0, 30))
        assert self._when("call tonight at 1am") == (date(2026, 3, 12), time(1, 0))

    def test_one_to_four_are_the_small_hours(self) -> None:
        assert self._when("call tonight at 1") == (date(2026, 3, 12), time(1, 0))
        assert self._when("call tonight at 1:30") == (date(2026, 3, 12), time(1, 30))
        assert self._when("call tonight at 4:45") == (date(2026, 3, 12), time(4, 45))

    def test_five_onward_is_the_evening_of_the_same_day(self) -> None:
        assert self._when("call tonight at 5") == (date(2026, 3, 11), time(17, 0))
        assert self._when("call tonight at 8") == (date(2026, 3, 11), time(20, 0))
        assert self._when("call tonight at 11:30") == (date(2026, 3, 11), time(23, 30))

    def test_pm_written_out_is_kept(self) -> None:
        assert self._when("call tonight at 2pm") == (date(2026, 3, 11), time(14, 0))
        assert self._when("call tonight at 12pm") == (date(2026, 3, 11), time(12, 0))

    def test_a_named_night(self) -> None:
        assert self._when("call tomorrow night at 12:30") == (date(2026, 3, 13), time(0, 30))
        assert self._when("call friday night at 1") == (date(2026, 3, 14), time(1, 0))

    def test_at_night_without_a_day(self) -> None:
        # No day is named, so the next 2 AM is meant: tomorrow's.
        assert self._when("call at night at 2") == (date(2026, 3, 12), time(2, 0))

    def test_night_as_part_of_a_name_changes_nothing(self) -> None:
        assert self._when("movie night friday at 1") == (date(2026, 3, 13), time(13, 0))

    def test_evening_is_not_night(self) -> None:
        assert self._when("call this evening at 12") == (date(2026, 3, 11), time(12, 0))

    def test_without_night_twelve_and_one_are_as_before(self) -> None:
        assert self._when("call tomorrow at 12:30") == (date(2026, 3, 12), time(12, 30))
        assert self._when("call tomorrow at 1") == (date(2026, 3, 12), time(13, 0))
        assert self._when("call tomorrow morning at 12:30") == (date(2026, 3, 12), time(0, 30))

    def test_the_night_block_is_not_kept(self) -> None:
        r = self._parse("call tonight at 12:30")
        assert r.due_time_block is None
        assert r.reminder == "call"
        assert not [s for s in r.spans if s.kind is EntityKind.TIME_BLOCK]

    def test_tonight_shows_the_date_it_lands_on(self) -> None:
        text = "call tonight at 12:30"
        r = self._parse(text)
        (span,) = [s for s in r.spans if s.kind is EntityKind.DATE]
        assert text[span.start : span.end] == "tonight"
        assert span.display == "Mar 12, 2026"

    def test_a_date_already_shown_is_moved(self) -> None:
        r = self._parse("call tomorrow night at 12:30")
        (span,) = [s for s in r.spans if s.kind is EntityKind.DATE]
        assert span.display == "Mar 13, 2026"
        assert r.reminder == "call"

    def test_tonight_at_a_normal_hour_keeps_its_block(self) -> None:
        r = self._parse("call tonight at 8")
        assert r.due_time_block == "evening"

    def test_tonight_without_a_time_is_unchanged(self) -> None:
        r = self._parse("call tonight")
        assert (r.due_date, r.due_time, r.due_time_block) == (date(2026, 3, 11), None, "evening")


# ---------------------------------------------------------------------------
# TestTimeRangesAtNight
# ---------------------------------------------------------------------------


class TestTimeRangesAtNight:
    """A range placed at night follows the rule for a single time at
    night, and may run past midnight.

    It is 3 PM on Wednesday 2026-03-11.
    """

    @staticmethod
    def _parse(text: str):
        return parse(text, now=datetime(2026, 3, 11, 15, 0))

    def _range(self, text: str) -> tuple[str, date | None, time | None, time | None]:
        r = self._parse(text)
        return r.reminder, r.due_date, r.due_time, r.due_time_end

    def test_past_midnight_from_an_evening_start(self) -> None:
        expected = ("study", date(2026, 3, 11), time(23, 0), time(1, 0))
        assert self._range("study tonight 11 to 1") == expected
        assert self._range("study tonight from 11 to 1") == expected
        assert self._range("study tonight 11-1") == expected

    def test_ending_at_twelve_is_midnight(self) -> None:
        assert self._range("study tonight 10 to 12")[2:] == (time(22, 0), time(0, 0))

    def test_ending_in_the_morning(self) -> None:
        assert self._range("shift tonight 10 to 6")[2:] == (time(22, 0), time(6, 0))

    def test_within_the_evening_is_unchanged(self) -> None:
        assert self._range("study tonight 9 to 11")[1:] == (
            date(2026, 3, 11),
            time(21, 0),
            time(23, 0),
        )
        assert self._range("study tonight 8-10")[2:] == (time(20, 0), time(22, 0))
        assert self._range("study tonight 7 to 9")[2:] == (time(19, 0), time(21, 0))

    def test_a_named_night(self) -> None:
        assert self._range("party friday night 10 to 2") == (
            "party",
            date(2026, 3, 13),
            time(22, 0),
            time(2, 0),
        )

    def test_minutes_decide_which_reading_comes_first(self) -> None:
        assert self._range("study tomorrow night from 11:30 to 12:30")[2:] == (
            time(23, 30),
            time(0, 30),
        )

    def test_one_end_with_am_pm(self) -> None:
        assert self._range("study tonight 11 to 1am")[2:] == (time(23, 0), time(1, 0))
        assert self._range("study tonight 11pm to 1")[2:] == (time(23, 0), time(1, 0))

    def test_starting_at_twelve_is_after_midnight_on_the_next_day(self) -> None:
        assert self._range("study tonight from 12 to 2")[1:] == (
            date(2026, 3, 12),
            time(0, 0),
            time(2, 0),
        )
        assert self._range("study tonight from 12 to 12:30")[2:] == (time(0, 0), time(0, 30))

    def test_starting_in_the_small_hours_is_the_next_day(self) -> None:
        assert self._range("study tonight 1 to 3")[1:] == (
            date(2026, 3, 12),
            time(1, 0),
            time(3, 0),
        )
        assert self._range("study tonight 1am to 3am")[1] == date(2026, 3, 12)
        assert self._range("study tonight from midnight to 2")[1] == date(2026, 3, 12)

    def test_a_range_moved_to_the_next_day_keeps_no_block(self) -> None:
        assert self._parse("study tonight 1 to 3").due_time_block is None
        assert self._parse("study tonight 11 to 1").due_time_block == "evening"

    def test_a_backwards_pair_in_the_small_hours_is_not_a_range(self) -> None:
        r = self._parse("final 2-1 tonight")
        assert (r.due_time, r.due_time_end) == (None, None)
        assert r.reminder == "final 2-1"

    def test_a_counting_word_still_keeps_its_numbers(self) -> None:
        r = self._parse("read chapters 3-5 tonight")
        assert (r.due_time, r.due_time_end) == (None, None)
        assert r.reminder == "read chapters 3-5"

    def test_ranges_without_night_are_unchanged(self) -> None:
        assert self._range("study 11 to 1")[2:] == (time(11, 0), time(13, 0))
        assert self._range("meeting 2-4")[2:] == (time(14, 0), time(16, 0))
        assert self._range("study this evening 6 to 8")[2:] == (time(18, 0), time(20, 0))
        assert self._range("study tomorrow morning 9 to 11")[2:] == (time(9, 0), time(11, 0))


# ---------------------------------------------------------------------------
# TestPriorityWordsSetApart
# ---------------------------------------------------------------------------


def _read(text: str, **choices: bool) -> tuple[str, int | None]:
    r = parse(text, today=TODAY, priority_words=choices)
    return r.reminder, r.priority


def _suggested(text: str, choices: dict[str, bool] | None = None) -> list[tuple[str, str]]:
    r = parse(text, today=TODAY, priority_words=choices)
    return [(s.text, s.display) for s in r.priority_suggestions]


class TestPriorityWordsSetApart:
    """A priority word is the priority where it stands apart from the
    name, and part of the name where it describes something."""

    @pytest.mark.parametrize(
        "text",
        [
            "bring pytodo-qt up to WCAG standards",
            "read the coding standards doc",
            "buy a high chair",
            "fix the low battery warning",
            "write the normal distribution chapter",
            "order essential oils",
            "fix minor version bump",
            "call about critical illness insurance",
            "review optional chapters",
            "medium rare steak recipe",
            "low fat milk",
            "keep volume low",
            "refill oil, running low",
            "fix urgent bug in login",
            "email about urgent care",
            "urgent care",
            "find the most important file",
            "discuss what is important",
            "ask whether it's important",
            "it's important to call the bank",
            "do first aid course",
            "must do laundry",
            "compare high, low",
            "high, low",
            # Alike, but not a typo of a priority word
            "review docs, standards",
            "drive home, slow",
            "pay rent",
            "import photos",
        ],
    )
    def test_stays_in_the_name(self, text: str) -> None:
        assert _read(text) == (text, None)

    @pytest.mark.parametrize(
        ("text", "name", "level"),
        [
            # A clause of its own, at the start or the end
            ("call the bank, important", "call the bank", 1),
            ("call the bank, low", "call the bank", 3),
            ("low: call the bank", "call the bank", 3),
            ("call the bank - urgent", "call the bank", 1),
            ("urgent \u2013 call the bank", "call the bank", 1),
            ("urgent! call the bank", "call the bank", 1),
            ("call mom, it's really important", "call mom", 1),
            ("call bob, it can wait", "call bob", 3),
            # The last words
            ("deploy fix urgent", "deploy fix", 1),
            ("call the bank urgent!", "call the bank", 1),
            ("call mom its important", "call mom", 1),
            ("organize bookmarks not important", "organize bookmarks", 3),
            ("learn piano someday", "learn piano", 3),
            ("call bob no rush", "call bob", 3),
            # The first words, before a verb
            ("urgent fix the login bug", "fix the login bug", 1),
            ("this is important call mom", "call mom", 1),
            ("someday learn piano", "learn piano", 3),
            # Dates and tags do not come between
            ("call the bank urgent tomorrow", "call the bank", 1),
            ("call the bank tomorrow important @work", "call the bank", 1),
            ("important tomorrow call the bank", "call the bank", 1),
            # Typos
            ("fix login bug importnt", "fix login bug", 1),
            ("call mom, realy importnt", "call mom", 1),
            ("please verify important", "please verify", 1),
        ],
    )
    def test_is_the_priority(self, text: str, name: str, level: int) -> None:
        assert _read(text) == (name, level)

    @pytest.mark.parametrize(
        ("text", "name", "level"),
        [
            ("fix the p1 crash", "fix the crash", 1),
            ("buy groceries p:high", "buy groceries", 1),
            ("buy groceries p:normal", "buy groceries", 2),
            ("buy groceries p:low", "buy groceries", 3),
            ("a high priority meeting with bob", "a meeting with bob", 1),
            ("email ann when possible about rent", "email ann about rent", 3),
            # Not undone by a word that describes something
            ("buy medium shirts high priority", "buy medium shirts", 1),
            # The later of two holds
            ("fix crash high priority p3", "fix crash high priority", 3),
            ("p3 fix crash high priority", "p3 fix crash", 1),
            # It holds over a word that is only set apart
            ("important: fix crash p3", "fix crash", 3),
        ],
    )
    def test_words_with_no_other_meaning_count_anywhere(
        self, text: str, name: str, level: int
    ) -> None:
        assert _read(text) == (name, level)

    def test_punctuation_in_a_time_sets_nothing_apart(self) -> None:
        assert _read("call bob 3:30pm low") == ("call bob low", None)

    @pytest.mark.parametrize("word", ["urgent", "high", "important tomorrow", "can wait"])
    def test_the_name_is_never_emptied(self, word: str) -> None:
        r = parse(word, today=TODAY)
        assert r.reminder == word.replace(" tomorrow", "")
        assert r.priority is None

    def test_no_priority_word_is_lost_or_read_as_something_else(self) -> None:
        from pytodo_qt.core.intents import get_intents

        intents = get_intents()
        for word in {**intents["priority_tokens"], **intents["priority_phrases"]}:
            for text in (
                f"paint the {word} fence",
                f"call bob {word}",
                f"{word} fix the door",
                f"call bob, {word}",
                f"{word}: call bob",
            ):
                r = parse(text, today=TODAY)
                assert {s.kind for s in r.spans} <= {EntityKind.PRIORITY}, text
                assert (word in r.reminder) != (r.priority is not None), text

    def test_a_span_has_the_typed_words(self) -> None:
        r = parse("Call  Bob, URGENT tomorrow", today=TODAY)
        assert [s.text for s in r.spans] == ["URGENT", "tomorrow"]


class TestPriorityBeforeAColon:
    """A colon after nothing but a priority starts no subtask list."""

    @pytest.mark.parametrize(
        ("text", "name", "subtasks"),
        [
            ("p1: call the bank", "call the bank", []),
            ("important: call the bank", "call the bank", []),
            ("tomorrow: call the bank", "call the bank", []),
            ("urgent: pack: socks, charger", "pack", ["socks", "charger"]),
            ("p1 pack: socks, charger", "pack", ["socks", "charger"]),
            ("pack: socks, charger, urgent", "pack", ["socks", "charger"]),
            # Items, not a priority
            ("set levels: high, normal, low", "set levels", ["high", "normal", "low"]),
            ("set dial: left, low", "set dial", ["left", "low"]),
        ],
    )
    def test_name_and_subtasks(self, text: str, name: str, subtasks: list[str]) -> None:
        r = parse(text, today=TODAY)
        assert (r.reminder, r.subtask_reminders) == (name, subtasks)


class TestPriorityWordChoices:
    """What was decided about a word is kept to, and can be undone."""

    @pytest.mark.parametrize(
        ("text", "word", "level"),
        [
            ("mark message urgent", "urgent", "High"),
            ("buy top priority mail stamps", "top priority", "High"),
            ("call mom its important", "its important", "High"),
            ("organize bookmarks not important", "not important", "Low"),
            ("visit p1 car park", "p1", "High"),
            ("shout hello!", "!", "High"),
            ("call bob urgent!", "urgent!", "High"),
            ("deploy fix urgnt", "urgnt", "High"),
        ],
    )
    def test_a_kept_word_stays_and_is_suggested(self, text: str, word: str, level: str) -> None:
        r = parse(text, today=TODAY)
        assert r.priority is not None
        assert [s.text for s in r.spans] == [word]

        assert _read(text, **{word: False}) == (text, None)
        assert _suggested(text, {word: False}) == [(word, level)]
        assert _read(text, **{word: True}) == (r.reminder, r.priority)

    def test_a_suggested_word_is_taken(self) -> None:
        assert _read("fix crash high") == ("fix crash high", None)
        assert _suggested("fix crash high") == [("high", "High")]
        assert _read("fix crash high", high=True) == ("fix crash", 1)
        assert _suggested("fix crash high", {"high": True}) == []

    def test_of_two_the_last_is_taken(self) -> None:
        assert _read("high chair high", high=True) == ("high chair", 1)

    def test_suggestions_are_at_the_ends_of_the_name(self) -> None:
        assert _suggested("low fat milk") == [("low", "Low")]
        assert _suggested("must do laundry") == [("must do", "High")]
        assert _suggested("buy a high chair") == []
        assert _suggested("bring the app up to standards") == []
        assert _suggested("set levels: normal, low") == []

    def test_normal_and_a_set_priority_bring_no_suggestion(self) -> None:
        assert _suggested("review standard") == []
        assert _suggested("fix crash high p3") == []

    def test_a_choice_for_a_word_not_there_does_nothing(self) -> None:
        assert _read("call bob", urgent=True, high=False, **{"": True}) == ("call bob", None)


# ---------------------------------------------------------------------------
# A month and a day, in every order (#137)
# ---------------------------------------------------------------------------

# The day number of this date is what a date made of a month alone gets,
# so none of the texts below has a 23rd by accident.
WINTER = date(2026, 12, 23)


def _named_and_due(text: str, today: date = WINTER) -> tuple[str, date | None]:
    r = parse(text, today=today)
    return r.reminder, r.due_date


class TestMonthAndDay:
    @pytest.mark.parametrize(
        "written",
        [
            "feb 28",
            "february 28th",
            "february the 28th",
            "feb twenty eighth",
            "feb twenty eight",
            "28 feb",
            "28th feb",
            "28th of february",
            "the 28th of february",
            "twenty eighth of feb",
            "twenty eight feb",
            "2/28",
            "02/28",
            "28/2",
            "2-28",
            "2/28/2027",
            "2/28/27",
            "feb 28, 2027",
            "28 feb 2027",
        ],
    )
    @pytest.mark.parametrize(
        ("text", "recurrence"),
        [
            ("party on {}", None),
            ("party on {} at 5pm", None),
            ("party every year on {}", "yearly"),
            ("party on {} every year", "yearly"),
            ("party every month on {}", "monthly"),
        ],
    )
    def test_every_order_is_the_same_date(
        self, written: str, text: str, recurrence: str | None
    ) -> None:
        r = parse(text.format(written), today=WINTER)
        assert (r.reminder, r.due_date) == ("party", date(2027, 2, 28))
        assert r.recurrence_type == recurrence
        assert r.recurrence_day is None
        assert r.due_time == (time(17, 0) if "5pm" in text else None)

    @pytest.mark.parametrize(
        ("today", "due"),
        [
            (date(2026, 12, 22), date(2026, 12, 23)),
            (date(2026, 12, 23), date(2026, 12, 23)),
            (date(2026, 12, 24), date(2027, 12, 23)),
        ],
    )
    @pytest.mark.parametrize("written", ["dec 23", "23 dec", "12/23", "the 23rd of december"])
    def test_the_next_one_today_included(self, written: str, today: date, due: date) -> None:
        assert _named_and_due(f"party on {written}", today) == ("party", due)

    @pytest.mark.parametrize("written", ["feb 29", "29 feb", "2/29", "the 29th of february"])
    @pytest.mark.parametrize(
        ("today", "due"),
        [
            (date(2026, 12, 23), date(2028, 2, 29)),
            (date(2028, 2, 29), date(2028, 2, 29)),
            (date(2028, 3, 1), date(2032, 2, 29)),
            (date(2096, 3, 1), date(2104, 2, 29)),
        ],
    )
    def test_feb_29_is_in_the_next_leap_year(self, written: str, today: date, due: date) -> None:
        assert _named_and_due(f"party on {written}", today) == ("party", due)

    @pytest.mark.parametrize(
        "written",
        [
            "feb 30",
            "30 feb",
            "the 30th of feb",
            "2/30",
            "feb 29 2027",
            "29 feb 2027",
            "2/29/2027",
            "31 apr",
            "31st of april",
            "sept 31",
            "mar 32",
            "32 mar",
            "13/13",
        ],
    )
    def test_a_day_that_does_not_exist_stays_in_the_name(self, written: str) -> None:
        text = f"party on {written}"
        assert _named_and_due(text) == (text, None)
        assert parse(text, today=WINTER).spans == []

    def test_another_date_beside_one_that_does_not_exist_is_read(self) -> None:
        assert _named_and_due("move feb 30 party to friday") == (
            "move feb 30 party to",
            date(2026, 12, 25),
        )

    def test_numbers_are_no_date_beside_another_date(self) -> None:
        assert _named_and_due("mix 1/2 cup friday") == ("mix 1/2 cup", date(2026, 12, 25))
        assert _named_and_due("3 may come friday") == ("3 may come", date(2026, 12, 25))

    def test_a_lowered_digit_is_no_number(self) -> None:
        """``str.isdigit`` has it as a digit, and ``int`` does not take it."""
        assert _named_and_due("₂/₃") == ("₂/₃", None)

    def test_numbers_with_a_hyphen_need_a_date_word(self) -> None:
        assert _named_and_due("read pages 2-28") == ("read pages 2-28", None)
        assert _named_and_due("read pages by 2-28") == ("read pages", date(2027, 2, 28))

    def test_may_as_a_verb_does_not_take_a_number_word_before_it(self) -> None:
        assert _named_and_due("the second may be wrong") == ("may be wrong", date(2027, 1, 2))
        assert _named_and_due("party on the second of may") == ("party", date(2027, 5, 2))

    @pytest.mark.parametrize("word", ["from", "in", "at", "about", "of", "and", "just", "the"])
    def test_the_word_before_goes_with_the_date(self, word: str) -> None:
        assert _named_and_due(f"party {word} 2/28") == ("party", date(2027, 2, 28))

    def test_the_word_before_is_left_to_the_tag_it_belongs_to(self) -> None:
        r = parse("party hashtag about 28 feb", today=WINTER)
        assert (r.reminder, r.tags, r.due_date) == ("party", ["@about"], date(2027, 2, 28))

    def test_an_amount_before_it_moves_it(self) -> None:
        for written in ("feb 29", "29 feb", "2/29"):
            assert _named_and_due(f"order cake 3 days before {written}") == (
                "order cake",
                date(2028, 2, 26),
            )

    def test_a_reminder_asked_for_before_it(self) -> None:
        for written in ("feb 29", "29 feb"):
            r = parse(f"remind me 3 days before {written} party", today=WINTER)
            assert (r.reminder, r.due_date, r.remind_before_days) == (
                "party",
                date(2028, 2, 29),
                3,
            )

    @pytest.mark.parametrize("written", ["feb 29", "29 feb", "2/29", "the 29th of feb"])
    def test_the_date_a_task_is_scheduled_for(self, written: str) -> None:
        r = parse(f"schedule dentist for {written}", today=WINTER)
        assert (r.reminder, r.due_date, r.event_date) == (
            "schedule dentist",
            None,
            date(2028, 2, 29),
        )


class TestEveryMonthAndDay:
    @pytest.mark.parametrize(
        ("written", "due"),
        [
            ("mar 15", date(2027, 3, 15)),
            ("february 28th", date(2027, 2, 28)),
            ("15 march", date(2027, 3, 15)),
        ],
    )
    def test_every_before_a_month_and_day_means_yearly(self, written: str, due: date) -> None:
        r = parse(f"party every {written}", today=WINTER)
        assert (r.reminder, r.due_date) == ("party", due)
        assert (r.recurrence_type, r.recurrence_interval) == ("yearly", 1)

    @pytest.mark.parametrize("written", ["march", "feb 30", "mar 15 2027", "3/15"])
    def test_only_a_valid_month_and_day_without_a_year_repeats(self, written: str) -> None:
        assert parse(f"party every {written}", today=WINTER).recurrence_type is None

    @pytest.mark.parametrize("duration", ["15 minutes", "fifteen minutes"])
    def test_an_estimate_is_not_a_day_of_the_month(self, duration: str) -> None:
        r = parse(f"shop every march {duration}", today=WINTER)
        assert (r.reminder, r.estimated_minutes) == ("shop every march", 15)
        assert (r.due_date, r.recurrence_type) == (None, None)

    def test_a_frequency_count_is_not_a_day_of_the_month(self) -> None:
        r = parse("shop every march 3 times a week", today=WINTER)
        assert (r.reminder, r.recurrence_type) == ("shop every march (3x/week)", "weekly")

    def test_estimate_after_a_complete_date(self) -> None:
        r = parse("shop every march 15 ~30m", today=WINTER)
        assert (r.reminder, r.due_date) == ("shop", date(2027, 3, 15))
        assert (r.recurrence_type, r.estimated_minutes) == ("yearly", 30)

    @pytest.mark.parametrize(
        ("length", "count", "end", "minutes"),
        [
            ("for 3 years", 3, None, None),
            ("for 3 days", None, None, 3 * 24 * 60),
            ("for 3 hours", None, None, 180),
            ("for 18 months", None, date(2028, 9, 14), None),
        ],
    )
    def test_a_length_after_a_yearly_date(
        self, length: str, count: int | None, end: date | None, minutes: int | None
    ) -> None:
        r = parse(f"party every mar 15 {length}", today=date(2026, 12, 27))
        assert (r.reminder, r.due_date) == ("party", date(2027, 3, 15))
        assert (r.recurrence_type, r.recurrence_interval) == ("yearly", 1)
        assert (r.recurrence_end_count, r.recurrence_end_date) == (count, end)
        assert r.estimated_minutes == minutes

    @pytest.mark.parametrize("frequency", ["weekly", "every monday"])
    def test_a_length_does_not_override_a_written_frequency(self, frequency: str) -> None:
        r = parse(f"party every mar 15 {frequency} for 3 days", today=WINTER)
        assert (r.reminder, r.recurrence_type) == ("party every", "weekly")
        assert (r.recurrence_end_count, r.estimated_minutes) == (None, 3 * 24 * 60)

    @pytest.mark.parametrize(
        ("frequency", "due"), [("weekly", date(2028, 2, 29)), ("yearly", date(2027, 2, 28))]
    )
    def test_explicit_frequency_takes_precedence(self, frequency: str, due: date) -> None:
        r = parse(f"shop every feb 29 {frequency}", today=WINTER)
        assert (r.reminder, r.due_date, r.recurrence_type) == ("shop every", due, frequency)
        assert [s.text for s in r.spans if s.kind == EntityKind.RECURRENCE] == [frequency]

    def test_replacing_the_date_also_drops_its_recurrence(self) -> None:
        r = parse("shop every march 15 tomorrow", today=WINTER)
        assert (r.reminder, r.due_date) == ("shop every march 15", date(2026, 12, 24))
        assert r.recurrence_type is None


class TestYearlyOnFeb29:
    """It starts on the last of February in a year without a 29th."""

    @pytest.mark.parametrize(
        "text",
        [
            "party every year on feb 29",
            "party every year on 29 feb",
            "party every feb 29",
            "party every 29 feb",
            "party every year on 2/29",
            "party yearly on the 29th of february",
            "party feb 29 every year",
        ],
    )
    @pytest.mark.parametrize(
        ("today", "due", "day"),
        [
            (date(2026, 12, 23), date(2027, 2, 28), 29),
            (date(2027, 2, 28), date(2027, 2, 28), 29),
            (date(2027, 3, 1), date(2028, 2, 29), None),
            (date(2028, 2, 28), date(2028, 2, 29), None),
            (date(2028, 3, 1), date(2029, 2, 28), 29),
        ],
    )
    def test_the_first_one(self, text: str, today: date, due: date, day: int | None) -> None:
        r = parse(text, today=today)
        assert (r.reminder, r.recurrence_type) == ("party", "yearly")
        assert (r.due_date, r.recurrence_day) == (due, day)

    @pytest.mark.parametrize(
        "text",
        [
            "party every 4 years on feb 29",
            "party every year on feb 29 2028",
            "party every month on feb 29",
        ],
    )
    def test_only_what_is_done_each_year_is_on_the_28th(self, text: str) -> None:
        r = parse(text, today=WINTER)
        assert (r.due_date, r.recurrence_day) == (date(2028, 2, 29), None)

    def test_with_a_year_that_has_none_it_stays_in_the_name(self) -> None:
        r = parse("party every year on feb 29 2027", today=WINTER)
        assert (r.reminder, r.recurrence_day) == ("party on feb 29 2027", None)

    def test_a_date_moved_from_it_is_not_meant_for_the_29th(self) -> None:
        r = parse("order cake every year 3 days before feb 29", today=WINTER)
        assert (r.due_date, r.recurrence_day) == (date(2027, 2, 25), None)

    def test_a_date_written_after_it_counts(self) -> None:
        r = parse("party every year feb 29 or mar 3", today=WINTER)
        assert (r.due_date, r.recurrence_day) == (date(2027, 3, 3), None)


class TestRepeatsUntilAMonthAndDay:
    @pytest.mark.parametrize(
        ("written", "end"),
        [
            ("feb 28", date(2027, 2, 28)),
            ("28 feb", date(2027, 2, 28)),
            ("the 28th of feb", date(2027, 2, 28)),
            ("2/28", date(2027, 2, 28)),
            ("5 mar", date(2027, 3, 5)),
            ("feb 29", date(2028, 2, 29)),
            ("feb 28 2030", date(2030, 2, 28)),
        ],
    )
    def test_ends_on_it_and_leaves_the_rest_to_be_read(self, written: str, end: date) -> None:
        r = parse(f"water plants daily until {written} at noon @home", today=WINTER)
        assert (r.reminder, r.recurrence_type) == ("water plants", "daily")
        assert (r.recurrence_end_date, r.due_date, r.due_time) == (end, WINTER, time(12, 0))
        assert r.tags == ["@home"]

    @pytest.mark.parametrize("written", ["feb 30", "30 feb", "2/30", "feb 29 2027"])
    def test_a_day_that_does_not_exist_ends_nothing(self, written: str) -> None:
        r = parse(f"water plants daily until {written}", today=WINTER)
        assert (r.recurrence_end_date, r.due_date) == (None, WINTER)
        assert r.reminder == f"water plants until {written}"


class TestUnicodeNumericTokens:
    """Digit-like characters outside decimal numbers stay in task names."""

    @pytest.mark.parametrize("symbol", ["²", "①", "₃", "⁴", "⑨", "𝟚²"])
    def test_non_decimal_digit_tokens_are_kept(self, symbol: str) -> None:
        text = f"chapter {symbol}"
        result = parse(text, today=TODAY)
        assert result.reminder == text
        assert result.due_date is None
        assert result.due_time is None
        assert result.spans == []

    @pytest.mark.parametrize(
        "text",
        [
            "① call bob",
            "water at ² pm",
            "read chapter 1²",
            "work ~²pom",
            "work ~①p",
            "work ~3²pom",
            "work ~𝟚²pom",
            "work 1²h",
            "meeting at ²:30",
            "meeting at 3:³⁰",
            "meeting ①pm",
            "call in ① days",
            "water every ² days",
        ],
    )
    def test_non_decimal_digits_do_not_interrupt_parsing(self, text: str) -> None:
        result = parse(text, today=TODAY)
        assert result.reminder == text
        assert result.due_date is None
        assert result.due_time is None
        assert result.pomodoro_estimate is None
        assert result.estimated_minutes is None
        assert result.recurrence_type is None

    def test_decimal_pomodoro_prefix_keeps_its_numeric_meaning(self) -> None:
        result = parse("work ~٣pom", today=TODAY)
        assert result.reminder == "work"
        assert result.pomodoro_estimate == 3

    @pytest.mark.parametrize("symbol", ["²", "①", "₃"])
    def test_an_unrelated_schedule_and_tag_are_still_read(self, symbol: str) -> None:
        result = parse(f"chapter {symbol} tomorrow #home", today=TODAY)
        assert result.reminder == f"chapter {symbol}"
        assert result.due_date == TODAY + timedelta(days=1)
        assert result.tags == ["@home"]

    @pytest.mark.parametrize("written", ["3", "٣", "３", "𝟛"])
    def test_decimal_digits_keep_their_numeric_meaning(self, written: str) -> None:
        result = parse(f"call bob in {written} days", today=TODAY)
        assert result.reminder == "call bob"
        assert result.due_date == TODAY + timedelta(days=3)

    @pytest.mark.parametrize("written", ["²pm", "①:30"])
    def test_non_decimal_clock_text_beside_a_valid_date_stays_a_name(self, written: str) -> None:
        result = parse(f"task {written} tomorrow", today=TODAY)
        assert result.reminder == f"task {written}"
        assert result.due_date == TODAY + timedelta(days=1)
        assert result.due_time is None

    @pytest.mark.parametrize(("written", "ascii_clock"), [("٣pm", "3pm"), ("２:３０", "2:30")])
    def test_decimal_clock_digits_match_ascii(self, written: str, ascii_clock: str) -> None:
        result = parse(f"meeting at {written}", today=TODAY)
        control = parse(f"meeting at {ascii_clock}", today=TODAY)
        assert (result.reminder, result.due_date, result.due_time) == (
            control.reminder,
            control.due_date,
            control.due_time,
        )


class TestUnicodeNumericDateFallback:
    """Numeric name characters do not hide or invent a fallback date."""

    @pytest.mark.parametrize(
        ("text", "reminder", "due", "date_text"),
        [
            ("² 2026-04-02", "²", date(2026, 4, 2), "2026-04-02"),
            ("m² 2026-04-02", "m²", date(2026, 4, 2), "2026-04-02"),
            ("① 5.4.2027", "①", date(2027, 5, 4), "5.4.2027"),
            ("chapter ⑫ 2027", "chapter ⑫ 2027", None, None),
            ("read page ½", "read page ½", None, None),
        ],
    )
    def test_numeric_name_beside_a_date(
        self, text: str, reminder: str, due: date | None, date_text: str | None
    ) -> None:
        result = parse(text, today=date(2026, 3, 18))
        assert (result.reminder, result.due_date, result.due_time) == (reminder, due, None)
        if date_text is None:
            assert result.spans == []
        else:
            assert len(result.spans) == 1
            span = result.spans[0]
            start = text.index(date_text)
            assert (span.kind, span.start, span.end) == (
                EntityKind.DATE,
                start,
                start + len(date_text),
            )
            assert span.text == text[span.start : span.end] == date_text
