"""nlp_parser.py

Intent-based natural language task input parser.

Extracts dates, times, priority, tags, recurrence, pomodoro estimates,
estimated minutes, work duration, and advance reminders from free-form
text using:
- Token-based intent dictionaries (no regex for NLP patterns)
- rapidfuzz for fuzzy matching (typos, abbreviations, voice dictation)
- dateparser for date/time extraction (200+ languages)

Pure Python — no Qt dependency. The only regex is for @/# tag syntax detection.
"""

from __future__ import annotations

import calendar
import math
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from datetime import datetime as _datetime
from enum import Enum
from itertools import pairwise
from typing import TYPE_CHECKING, Any, NamedTuple

from .logger import Logger
from .models import format_duration, recurrence_label
from .notification_policy import ADVANCE_DAYS_RANGE, AdvanceCadence

if TYPE_CHECKING:
    from .config import TimeBlockConfig

logger = Logger(__name__)


# ---------------------------------------------------------------------------
# Public data structures (API preserved from previous parser)
# ---------------------------------------------------------------------------


class EntityKind(Enum):
    DATE = "date"
    TIME = "time"
    PRIORITY = "priority"
    TAG = "tag"
    RECURRENCE = "recurrence"
    POMODORO = "pomodoro"
    ESTIMATE = "estimate"
    WORK_DURATION = "work_duration"
    TIME_BLOCK = "time_block"
    EVENT_DATE = "event_date"
    CONDITION = "condition"
    FILLER = "filler"
    SUBTASK = "subtask"
    ADVANCE_REMINDER = "advance_reminder"


@dataclass
class EntitySpan:
    """A parsed entity's location in the original text."""

    start: int
    end: int
    kind: EntityKind
    display: str
    confidence: float = 1.0
    matched: str = ""  # The dictionary term that was fuzzy-matched (empty if exact)
    text: str = ""  # The typed words the span covers


@dataclass
class ParseResult:
    """Result of parsing a natural language task input."""

    reminder: str
    due_date: date | None = None
    # True when the text gave no date and due_date is the next occurrence
    # of the time or time block it did give. A caller with a date of its
    # own (a calendar cell) can prefer that.
    due_date_inferred: bool = False
    due_time: time | None = None
    due_time_end: time | None = None  # End of ad-hoc time range
    due_time_block: str | None = None  # Canonical named time block
    priority: int | None = None
    tags: list[str] = field(default_factory=list)
    recurrence_type: str | None = None
    recurrence_interval: int = 1
    recurrence_end_date: date | None = None
    recurrence_end_count: int | None = None
    # 29 where "every year on feb 29" starts on the Feb 28 of a short
    # year. A caller stores it on an item that takes this due date, so
    # that the item is on Feb 29 in a leap year.
    recurrence_day: int | None = None
    pomodoro_estimate: int | None = None
    estimated_minutes: int | None = None
    work_duration: int | None = None
    event_date: date | None = None  # Target period for scheduling tasks
    conditions: list[dict[str, str]] = field(default_factory=list)  # Structured conditions
    subtask_reminders: list[str] = field(default_factory=list)  # Inline subtask items
    # An advance reminder asked for in the text ("remind me 3 days
    # before"). It counts back from the due date, and the text may give
    # none while the caller has one of its own, so both are reported
    # whenever the phrase is present: a caller stores them only on an
    # item that ends up with a due date.
    remind_before_days: int = 0
    reminder_cadence: str = AdvanceCadence.NONE.value
    spans: list[EntitySpan] = field(default_factory=list)
    # Words left in the name that may have been meant as the priority,
    # each with the level it would set. Passing the span's text to
    # parse() in ``priority_words`` as True sets it.
    priority_suggestions: list[EntitySpan] = field(default_factory=list)
    # "for two days" follows the first occurrence if it moves past
    # midnight. An explicit "until" date stays put.
    _recurrence_length: _Days | None = None

    def recurrence_end_for(self, first: date | None) -> date | None:
        """Return the last day for the actual first occurrence."""
        if self._recurrence_length is not None and first is not None:
            return self._recurrence_length.after(first) - timedelta(days=1)
        return self.recurrence_end_date


# ---------------------------------------------------------------------------
# Internal result types
# ---------------------------------------------------------------------------


class _DateTimeResult(NamedTuple):
    """Structured return from _extract_dates_and_times."""

    due_date: date | None
    due_time: time | None
    due_time_end: time | None
    due_time_block: str | None
    event_date: date | None
    recurrence_day: int | None
    yearly_prefix: _Token | None
    relative_date: date | None


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Token:
    """A word token with character span from the original text."""

    text: str  # Lowercase
    original: str  # Original case
    start: int  # Character offset
    end: int  # Character offset (exclusive)


def _word_end(word: str) -> int:
    """Length of *word* without the punctuation that closes a clause.

    A trailing comma, semicolon or colon, and a full stop ending a
    sentence, are not part of the word: "friday," is "friday", and in
    "pack p1: socks" the word before the subtask list is "p1". A full
    stop is kept when the word has another one inside ("a.m.", "p.m."),
    and a word that is nothing but punctuation is left whole. "!" is
    not removed; trailing exclamation marks set the priority.
    """
    end = len(word)
    while end > 1 and word[end - 1] in ",;:":
        end -= 1
    if end > 1 and word[end - 1] == "." and "." not in word[: end - 1]:
        end -= 1
        while end > 1 and word[end - 1] in ",;:":
            end -= 1
    return end if any(ch.isalnum() for ch in word[:end]) else len(word)


def _tokenize(text: str) -> list[_Token]:
    """Split text on whitespace, preserving character spans.

    Clause-closing punctuation at the end of a word is left out of its
    token (see ``_word_end``), so the word matches the vocabulary and a
    span built from tokens stops before the punctuation.
    """
    tokens: list[_Token] = []
    i = 0
    n = len(text)
    while i < n:
        # Skip whitespace
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break
        # Collect non-whitespace
        start = i
        while i < n and not text[i].isspace():
            i += 1
        word = text[start:i]
        word = word[: _word_end(word)]
        tokens.append(_Token(text=word.lower(), original=word, start=start, end=start + len(word)))
    return tokens


# ---------------------------------------------------------------------------
# Span tracking (preserved from previous parser)
# ---------------------------------------------------------------------------


class _SpanTracker:
    """Tracks reserved character ranges to prevent double-extraction."""

    def __init__(self) -> None:
        self._spans: list[EntitySpan] = []

    def is_free(self, start: int, end: int) -> bool:
        """Check that [start, end) doesn't overlap any reserved span."""
        return all(not (start < s.end and end > s.start) for s in self._spans)

    def reserve(self, span: EntitySpan) -> None:
        self._spans.append(span)

    def unreserve_kind(self, kind: EntityKind) -> None:
        """Remove all spans of a given kind (for last-match-wins)."""
        self._spans = [s for s in self._spans if s.kind != kind]

    def release(self, start: int, end: int) -> None:
        """Remove the span covering exactly [start, end), if there is one."""
        self._spans = [s for s in self._spans if (s.start, s.end) != (start, end)]

    def span_at(self, offset: int) -> EntitySpan | None:
        """Return the reserved span containing a character offset, if any."""
        for span in self._spans:
            if span.start <= offset < span.end:
                return span
        return None

    @property
    def spans(self) -> list[EntitySpan]:
        return sorted(self._spans, key=lambda s: s.start)


# ---------------------------------------------------------------------------
# Intent dictionaries (English)
# ---------------------------------------------------------------------------


def _get_intents() -> dict[str, Any]:
    from .intents import get_intents

    return get_intents()


# ---------------------------------------------------------------------------
# Fuzzy matching wrapper
# ---------------------------------------------------------------------------


def _fuzzy_match_token(
    query: str, choices: list[str] | set[str], threshold: int = 80
) -> tuple[str, float] | None:
    """Fuzzy match a single token against choices. Returns (match, confidence) or None."""
    from rapidfuzz import fuzz, process

    if not choices:
        return None
    choice_list = list(choices) if isinstance(choices, set) else choices
    result = process.extractOne(query, choice_list, scorer=fuzz.ratio, score_cutoff=threshold)
    if result is None:
        return None
    match, score, _idx = result
    return (match, score / 100.0)


# How alike a typed word and a word of a phrase must be, out of 100, for
# the typed word to count as that word mistyped.
_WORD_SIMILARITY = 70


def _words_resemble(query: str, phrase: str) -> bool:
    """Whether each word of *query* is one of the words of *phrase*,
    allowing for typos, with no phrase word used twice.

    Order does not matter: "priority high" has the words of "high
    priority". "wait a" does not have the words of "can wait": "a"
    resembles neither.
    """
    from rapidfuzz import fuzz

    remaining = phrase.split()
    for word in query.split():
        best = max(remaining, key=lambda candidate: fuzz.ratio(word, candidate), default=None)
        if best is None or fuzz.ratio(word, best) < _WORD_SIMILARITY:
            return False
        remaining.remove(best)
    return True


def _fuzzy_match_phrase(
    query: str, choices: list[str] | dict[str, Any], threshold: int = 80
) -> tuple[str, float] | None:
    """Fuzzy match a phrase against choices.

    The phrases are compared whole with their words sorted, so word
    order does not matter, and a match must also hold word by word (see
    ``_words_resemble``). The whole-phrase score alone lets a phrase
    that shares one long word with a choice pass on that word: "wait a"
    scores 86 against "can wait".
    """
    from rapidfuzz import fuzz, process

    choice_list = list(choices) if isinstance(choices, dict) else choices
    if not choice_list:
        return None
    candidates = process.extract(
        query, choice_list, scorer=fuzz.token_sort_ratio, score_cutoff=threshold, limit=None
    )
    for match, score, _idx in candidates:
        if _words_resemble(query, match):
            return (match, score / 100.0)
    return None


def _token_to_number(token_text: str) -> int | None:
    """Convert a token to a number (digit string or number word)."""
    if token_text.isdecimal():
        return int(token_text)
    intents = _get_intents()
    return intents["number_words"].get(token_text)


def _tokens_to_number(tokens: list[_Token], start: int) -> tuple[int | float | None, int]:
    """Compose a multi-token number starting at index *start*.

    Handles:
        "forty five" → 45, "ninety" → 90, "one hundred" → 100,
        "two and a half" → 2.5, "one hour and thirty minutes" (via caller),
        "15" → 15

    Returns (value_or_None, last_token_index_consumed).
    If nothing matched, returns (None, start - 1).
    """
    n = len(tokens)
    if start >= n:
        return None, start - 1

    first = _token_to_number(tokens[start].text)
    if first is None:
        return None, start - 1

    idx = start

    # "X and a half" → X + 0.5
    if (
        idx + 3 < n
        and tokens[idx + 1].text == "and"
        and tokens[idx + 2].text == "a"
        and tokens[idx + 3].text == "half"
    ):
        return first + 0.5, idx + 3

    # "X hundred" → X * 100, optionally followed by "and Y"
    if idx + 1 < n and tokens[idx + 1].text == "hundred":
        total = first * 100
        idx += 1
        # "X hundred and Y"
        if idx + 2 < n and tokens[idx + 1].text == "and":
            addon = _token_to_number(tokens[idx + 2].text)
            if addon is not None:
                return total + addon, idx + 2
        return total, idx

    # Two-word composition: tens + ones ("forty five" → 45, "twenty one" → 21).
    # Words only: digits side by side are two numbers, as in "nov 20 3 days",
    # a date and a duration.
    if idx + 1 < n and first >= 20 and not tokens[idx].text.isdecimal():
        following = tokens[idx + 1].text
        second = _token_to_number(following)
        if second is not None and 1 <= second <= 9 and not following.isdecimal():
            return first + second, idx + 1

    return first, idx


# ---------------------------------------------------------------------------
# Input sanitization
# ---------------------------------------------------------------------------


def _sanitize(text: str) -> str:
    """Normalize input text before tokenization."""
    # Unicode NFC normalization
    text = unicodedata.normalize("NFC", text)
    # Collapse whitespace
    text = " ".join(text.split())
    return text.strip()


# ---------------------------------------------------------------------------
# Tag extraction (keeps @/# detection — syntactic marker, not NLP)
# ---------------------------------------------------------------------------

_TAG_RE = re.compile(r"(?<!\S)[@#]([\w-]+)")


def _extract_tags(text: str, tokens: list[_Token], tracker: _SpanTracker) -> list[str]:
    """Extract @tags and #tags, plus voice patterns like 'hashtag X'."""
    tags: list[str] = []
    seen_lower: set[str] = set()
    intents = _get_intents()

    # 1. Standard @/# syntax
    for m in _TAG_RE.finditer(text):
        start, end = m.start(), m.end()
        if not tracker.is_free(start, end):
            continue
        raw = m.group(1)
        normalized = f"@{raw}" if not raw.startswith("@") else raw
        key = normalized.lower()
        if key not in seen_lower:
            tags.append(normalized)
            seen_lower.add(key)
        tracker.reserve(EntitySpan(start, end, EntityKind.TAG, normalized))

    # 2. Voice tag patterns: "hashtag X", "with tag X", etc.
    for prefix_phrase in intents.get("tag_voice_prefixes", []):
        prefix_tokens = prefix_phrase.split()
        prefix_len = len(prefix_tokens)
        for i in range(len(tokens) - prefix_len):
            # Check if consecutive tokens match the prefix
            match = True
            for j, pt in enumerate(prefix_tokens):
                if tokens[i + j].text != pt:
                    match = False
                    break
            if match and i + prefix_len < len(tokens):
                tag_token = tokens[i + prefix_len]
                # Don't match if tag token is already claimed
                start = tokens[i].start
                end = tag_token.end
                if tracker.is_free(start, end):
                    tag_text = f"@{tag_token.original}"
                    key = tag_text.lower()
                    if key not in seen_lower:
                        tags.append(tag_text)
                        seen_lower.add(key)
                    tracker.reserve(EntitySpan(start, end, EntityKind.TAG, tag_text))

    return tags


# ---------------------------------------------------------------------------
# Advance reminder extraction
# ---------------------------------------------------------------------------

_TRAILING_PUNCTUATION = ".,;:!?"
_POSSESSIVE_ENDINGS = ("'s", "\u2019s", "'", "\u2019")


def _plain_word(token: _Token) -> str:
    """A token's text without trailing punctuation or a possessive
    ending: "before." is "before", "days'" is "days", "week's" is "week"."""
    word = token.text.rstrip(_TRAILING_PUNCTUATION)
    for ending in _POSSESSIVE_ENDINGS:
        if word.endswith(ending):
            return word[: -len(ending)]
    return word


def _phrase_length_at(
    tokens: list[_Token], idx: int, phrases: list[list[str]], *, loose_end: bool = False
) -> int:
    """Number of tokens the longest of *phrases* takes up at *idx*, or 0.

    *phrases* are word lists, longest first. With *loose_end* the last
    word may carry trailing punctuation or a possessive ending.
    """
    for words in phrases:
        if idx + len(words) > len(tokens):
            continue
        last = len(words) - 1
        if all(
            (_plain_word(tokens[idx + k]) if loose_end and k == last else tokens[idx + k].text)
            == word
            for k, word in enumerate(words)
        ):
            return len(words)
    return 0


def _count_and_unit(
    tokens: list[_Token], idx: int, unit_words: set[str] | dict[str, int]
) -> tuple[int, str, int] | None:
    """Read an amount at *idx*: "3 days", "a week", "the day", "a couple
    of days", "two-week".

    Returns (count, unit word, index after the amount), or None when the
    tokens at *idx* are not a whole number of one of *unit_words*.
    """
    intents = _get_intents()
    amounts = intents["amounts"]
    couple_few: dict[str, int] = intents["couple_few"]
    n = len(tokens)
    if idx >= n:
        return None

    # "3-day", "two-week": number and unit in one token.
    head, hyphen, tail = _plain_word(tokens[idx]).partition("-")
    if hyphen:
        count = _token_to_number(head)
        if count is None or count < 1 or tail not in unit_words:
            return None
        return count, tail, idx + 1

    pos = idx
    count = None
    if tokens[pos].text in amounts["articles"] and pos + 1 < n:
        following = tokens[pos + 1]
        if following.text in couple_few:
            # "a couple", "a few"
            count = couple_few[following.text]
            pos += 2
        elif _plain_word(following) in unit_words:
            # "the day", "a week"
            count = 1
            pos += 1
    if count is None:
        value, last = _tokens_to_number(tokens, pos)
        if value is None or value != int(value):
            return None
        count = int(value)
        pos = last + 1
    if pos < n and tokens[pos - 1].text in couple_few and tokens[pos].text in amounts["partitives"]:
        # "a couple of days"
        pos += 1

    if pos >= n or count < 1:
        return None
    unit = _plain_word(tokens[pos])
    if unit not in unit_words:
        return None
    return count, unit, pos + 1


def _advance_amount(tokens: list[_Token], idx: int) -> tuple[int, int] | None:
    """Read a number of days at *idx* for an advance reminder.

    Returns (days, index after the amount), or None.
    """
    units: dict[str, int] = _get_intents()["advance_reminder"]["units"]
    amount = _count_and_unit(tokens, idx, units)
    if amount is None:
        return None
    count, unit, after = amount
    return count * units[unit], after


def _advance_phrase_at(tokens: list[_Token], idx: int) -> tuple[int, int, str] | None:
    """Match an advance-reminder phrase starting at *idx*.

    Two forms: trigger, optional cadence, amount, closer ("remind me
    daily 3 days before") and opener, amount, notice word ("with 3 days
    notice"). Returns (index after the phrase, days, cadence).
    """
    vocab = _get_intents()["advance_reminder"]

    trigger = _phrase_length_at(tokens, idx, vocab["triggers"])
    if trigger:
        pos = idx + trigger
        cadence = AdvanceCadence.ONCE.value
        daily = _phrase_length_at(tokens, pos, vocab["cadence_daily"])
        once = 0 if daily else _phrase_length_at(tokens, pos, vocab["cadence_once"])
        pos += daily or once
        run = _phrase_length_at(tokens, pos, vocab["cadence_from"])
        pos += run
        if daily or (run and not once):
            cadence = AdvanceCadence.DAILY_UNTIL_DUE.value
        amount = _advance_amount(tokens, pos)
        if amount is not None:
            days, pos = amount
            closer = _phrase_length_at(tokens, pos, vocab["closers"], loose_end=True)
            if closer:
                pos += closer
                pos += _phrase_length_at(tokens, pos, vocab["closer_tails"], loose_end=True)
                return pos, days, cadence

    opener = _phrase_length_at(tokens, idx, vocab["notice_openers"])
    if opener:
        amount = _advance_amount(tokens, idx + opener)
        if amount is not None:
            days, pos = amount
            notice = _phrase_length_at(tokens, pos, vocab["notice_words"], loose_end=True)
            if notice:
                return pos + notice, days, AdvanceCadence.ONCE.value

    return None


def advance_reminder_label(days: int, cadence: str, *, has_due_date: bool = True) -> str:
    """The text shown for a recognized advance reminder.

    An advance reminder counts back from the due date; without one it
    cannot be kept, which the text says.
    """
    unit = "day" if days == 1 else "days"
    if cadence == AdvanceCadence.DAILY_UNTIL_DUE.value:
        label = f"Remind daily from {days} {unit} before"
    else:
        label = f"Remind {days} {unit} before"
    return label if has_due_date else f"{label} (needs a due date)"


def _extract_advance_reminder(
    text: str, tokens: list[_Token], tracker: _SpanTracker
) -> tuple[int, str, EntitySpan | None]:
    """Find advance-reminder phrases and reserve them.

    Runs before recurrence and estimates, which would otherwise read
    "daily" in "remind me daily 3 days before" as a recurrence and
    "3 days" as a duration.

    Returns (days, cadence, span) for the last phrase in the text, or
    (0, "none", None). An earlier phrase is superseded: it is reserved as
    filler, so it stays out of the reminder text without asking for a
    second reminder.
    """
    lead_ins: list[list[str]] = _get_intents()["advance_reminder"]["lead_ins"]
    low, high = ADVANCE_DAYS_RANGE
    days_found = 0
    cadence_found = AdvanceCadence.NONE.value
    current: EntitySpan | None = None

    idx = 0
    while idx < len(tokens):
        match = _advance_phrase_at(tokens, idx)
        if match is None:
            idx += 1
            continue
        after, days, cadence = match
        end = tokens[after - 1].end
        start = tokens[idx].start
        # A lead-in directly before the phrase goes with it.
        for words in lead_ins:
            first = idx - len(words)
            if first >= 0 and all(tokens[first + k].text == w for k, w in enumerate(words)):
                if tracker.is_free(tokens[first].start, end):
                    start = tokens[first].start
                break
        if tracker.is_free(start, end):
            if current is not None:
                tracker.release(current.start, current.end)
                tracker.reserve(
                    EntitySpan(
                        current.start,
                        current.end,
                        EntityKind.FILLER,
                        text[current.start : current.end],
                    )
                )
            days_found = min(max(days, low), high)
            cadence_found = cadence
            current = EntitySpan(
                start,
                end,
                EntityKind.ADVANCE_REMINDER,
                advance_reminder_label(days_found, cadence_found),
            )
            tracker.reserve(current)
        idx = after

    return days_found, cadence_found, current


# ---------------------------------------------------------------------------
# Priority extraction
# ---------------------------------------------------------------------------


class _PriorityMatch(NamedTuple):
    """What a word or phrase says of the priority."""

    level: int
    position: str  # Where it is read as one: "anywhere", "edge" or "apart"
    confidence: float = 1.0
    matched: str = ""  # The dictionary term, for a typo
    any_word_follows: bool = False


class _PriorityReader:
    """Finds the priority in a text, and leaves alone a priority word that
    describes something ("a high chair", "coding standards").

    Where a word is read as the priority is its ``position`` in the
    intent dictionary. A word the caller has decided about
    (``choices``, by the words as typed) is read as decided.
    """

    def __init__(
        self, text: str, tokens: list[_Token], tracker: _SpanTracker, choices: Mapping[str, bool]
    ) -> None:
        intents = _get_intents()
        self._words: dict[str, int] = intents["priority_tokens"]
        self._phrases: dict[str, int] = intents["priority_phrases"]
        self._position: dict[str, str] = intents["priority_position"]
        self._any_word_follows: set[str] = intents["priority_any_word_follows"]
        self._emphasis: set[str] = intents["priority_emphasis"]
        self._negation: set[str] = intents["priority_negation"]
        self._statements: list[list[str]] = intents["priority_statements"]
        self._not_after: set[str] = intents["priority_not_after"]
        self._task_verbs: set[str] = intents["task_verbs"]
        self._display: dict[int, str] = intents["priority_display"]
        self._threshold: int = intents["fuzzy_threshold"]
        self._text = text
        self._tracker = tracker
        # "!" and "?" end a word as they end a sentence: "urgent! call".
        self._tokens = [self._without_marks(tok) for tok in tokens]
        self._phrase_sizes = sorted({len(p.split()) for p in self._phrases}, reverse=True)

        # The places of the words decided about: kept in the name, and
        # read as the priority.
        self._kept = [p for typed, yes in choices.items() if not yes for p in self._places(typed)]
        self._wanted = [self._places(typed) for typed, yes in choices.items() if yes]
        stripped = text.rstrip()
        start = len(stripped.rstrip("!"))
        self._marks = _Token(stripped[start:], stripped[start:], start, len(stripped))
        self._marks_kept = any(typed.endswith("!") for typed, yes in choices.items() if not yes)

    # --- Reading words ---

    @staticmethod
    def _without_marks(tok: _Token) -> _Token:
        word = tok.text.rstrip("!?")
        if word == tok.text or not any(ch.isalnum() for ch in word):
            return tok
        cut = len(tok.text) - len(word)
        return _Token(word, tok.original[:-cut], tok.start, tok.end - cut)

    def _word(self, word: str) -> _PriorityMatch | None:
        """Read one word, allowing for a typo."""
        if word in self._words:
            return self._match(self._words, word)
        # A typo keeps the word's first letter and about its length:
        # "rent" is not "urgent", nor "import" "important". A plural is
        # a noun: "standards".
        if len(word) < 4 or not word.isalpha() or word.endswith("s"):
            return None
        alike = [
            w
            for w in self._words
            if w.isalpha() and w[0] == word[0] and abs(len(w) - len(word)) < 2
        ]
        found = _fuzzy_match_token(word, alike, self._threshold)
        return self._match(self._words, *found) if found else None

    def _phrase(self, words: list[str]) -> _PriorityMatch | None:
        """Read a phrase of the dictionary, allowing for typos."""
        phrase = " ".join(words)
        if phrase in self._phrases:
            return self._match(self._phrases, phrase)
        same_size = [p for p in self._phrases if len(p.split()) == len(words)]
        found = _fuzzy_match_phrase(phrase, same_size, self._threshold + 5)
        return self._match(self._phrases, *found) if found else None

    def _match(self, levels: dict[str, int], term: str, confidence: float = 1.0) -> _PriorityMatch:
        return _PriorityMatch(
            levels[term],
            self._position[term],
            confidence,
            term if confidence < 1.0 else "",
            term in self._any_word_follows,
        )

    def _in_set(self, word: str, words: set[str]) -> bool:
        if word in words:
            return True
        # Stricter than for a priority word: "verify" is not "very".
        return len(word) >= 4 and _fuzzy_match_token(word, words, self._threshold + 8) is not None

    def _statement_length(self, words: list[str]) -> int:
        """How many words open a statement about the task ("it is")."""
        return next((len(s) for s in self._statements if words[: len(s)] == s), 0)

    def _read(self, toks: list[_Token]) -> _PriorityMatch | None:
        """Read words that say the priority and nothing else: "urgent",
        "it's really important", "not urgent", "can wait"."""
        words = [tok.text for tok in toks]
        words = words[self._statement_length(words) :]
        whole = self._phrase(words) if len(words) in self._phrase_sizes else None
        if whole is not None:
            return whole
        negated = False
        while len(words) > 1:
            if self._in_set(words[0], self._negation):
                negated = True
            elif not self._in_set(words[0], self._emphasis):
                return None
            words = words[1:]
        found = self._word(words[0]) if words else None
        if found is not None and negated:
            return found._replace(level=3)
        return found

    # --- The text ---

    def _places(self, typed: str) -> list[tuple[int, int]]:
        """Where the typed words stand in the text, as token ranges."""
        words = [self._without_marks(tok).text for tok in _tokenize(typed)]
        size = len(words)
        if not words:
            return []
        texts = [tok.text for tok in self._tokens]
        return [(i, i + size) for i in range(len(texts) - size + 1) if texts[i : i + size] == words]

    def _is_kept(self, i: int) -> bool:
        return any(first <= i < last for first, last in self._kept)

    def _is_free(self, tok: _Token) -> bool:
        return self._tracker.is_free(tok.start, tok.end)

    def _span(self, toks: list[_Token], match: _PriorityMatch, level: int) -> EntitySpan:
        # The marks after a word go with it: "urgent! call bob".
        end = toks[-1].end
        while (
            end < len(self._text)
            and self._text[end] in "!?"
            and self._tracker.is_free(end, end + 1)
        ):
            end += 1
        return EntitySpan(
            toks[0].start,
            end,
            EntityKind.PRIORITY,
            self._display[level],
            match.confidence,
            match.matched,
        )

    def read_explicit(self) -> int | None:
        """Reserve the priority words that have no other meaning.

        Of several, the last in the text holds and is reserved; the
        others stay in the name. Exclamation marks at the end count
        where there is no such word.
        """
        tokens = self._tokens
        found: list[tuple[int, int, _PriorityMatch]] = []
        taken = {i for i, tok in enumerate(tokens) if self._is_kept(i) or not self._is_free(tok)}
        for exact in (True, False):
            for size in (*self._phrase_sizes, 1):
                for i in range(len(tokens) - size + 1):
                    if not taken.isdisjoint(range(i, i + size)):
                        continue
                    words = [tok.text for tok in tokens[i : i + size]]
                    match = self._word(words[0]) if size == 1 else self._phrase(words)
                    if match is None or match.position != "anywhere":
                        continue
                    if exact and match.matched:
                        continue
                    found.append((i, i + size, match))
                    taken.update(range(i, i + size))

        if found:
            first, last, match = max(found)
            self._tracker.reserve(self._span(tokens[first:last], match, match.level))
            return match.level

        if not self._marks.text or self._marks_kept or not self._is_free(self._marks):
            return None
        self._tracker.reserve(self._span([self._marks], _PriorityMatch(1, "anywhere"), 1))
        return 1

    def read_set_apart(self, explicit: int | None) -> tuple[int | None, list[EntitySpan]]:
        """Reserve the priority words that stand apart from the name.

        Run once the dates, tags and amounts are reserved: what is left
        is the name and these words. ``explicit`` is the priority found
        by :meth:`read_explicit`, which holds over these. The name is
        never left empty.

        Returns the priority, and the words left in the name that may
        have been meant as one.
        """
        level = explicit
        while (found := self._next_set_apart()) is not None:
            run, match = found
            if level is None:
                level = match.level
            # "urgent!" is one priority, not two.
            if self._tokens[run[-1]].end == self._marks.start:
                self._tracker.release(self._marks.start, self._marks.end)
            self._tracker.reserve(self._span(self._tokens_of(run), match, level))
        return level, self._suggestions(level)

    def _name_words(self) -> list[int]:
        """The words left for the name, as token indexes."""
        return [
            i
            for i, tok in enumerate(self._tokens)
            if any(ch.isalnum() for ch in tok.text) and self._is_free(tok)
        ]

    def _tokens_of(self, run: list[int]) -> list[_Token]:
        return self._tokens[run[0] : run[-1] + 1]

    def _read_run(self, run: list[int]) -> _PriorityMatch | None:
        """Read words standing together, none of them kept in the name."""
        if run[-1] - run[0] != len(run) - 1 or any(self._is_kept(i) for i in run):
            return None
        return self._read(self._tokens_of(run))

    def _clauses(self, words: list[int]) -> list[list[int]]:
        """Divide the name's words at punctuation and standing dashes."""
        # Punctuation inside a reserved span ("3:30pm") divides nothing.
        plain = list(self._text)
        for span in self._tracker.spans:
            plain[span.start : span.end] = " " * (span.end - span.start)
        clauses = [[words[0]]]
        for before, word in pairwise(words):
            gap = "".join(plain[self._tokens[before].end : self._tokens[word].start])
            if any(ch in "!?" or ch in _CLAUSE_PUNCTUATION for ch in gap) or any(
                piece in _DASHES for piece in gap.split()
            ):
                clauses.append([])
            clauses[-1].append(word)
        return clauses

    def _longest_run(
        self, clause: list[int], *, at_end: bool
    ) -> tuple[list[int], _PriorityMatch] | None:
        """The most words at one end of a clause that say a priority."""
        for size in range(len(clause), 0, -1):
            run = clause[-size:] if at_end else clause[:size]
            match = self._read_run(run)
            if match is not None:
                return run, match
        return None

    def _in_list(self, run: list[int]) -> bool:
        """Whether the words are in the inline subtask list."""
        _delimiter, start = _find_subtask_list(self._text, self._tracker)
        return start != -1 and self._tokens[run[0]].start >= start

    def _next_set_apart(self) -> tuple[list[int], _PriorityMatch] | None:
        words = self._name_words()
        if not words:
            return None
        clauses = self._clauses(words)

        # The whole of the first or the last clause. Next to another
        # priority word it is a list of them: "compare high, low".
        if len(clauses) > 1:
            first = self._read_run(clauses[0])
            if first is not None and self._read_run(clauses[1]) is None:
                return clauses[0], first
            last = self._read_run(clauses[-1])
            if (
                last is not None
                and self._longest_run(clauses[-2], at_end=True) is None
                and (last.position == "edge" or not self._in_list(clauses[-1]))
            ):
                return clauses[-1], last

        found = self._longest_run(clauses[-1], at_end=True)
        if found is not None and found[1].position == "edge" and len(found[0]) < len(clauses[-1]):
            run, match = found
            if self._tokens[words[words.index(run[0]) - 1]].text not in self._not_after:
                return run, match

        found = self._longest_run(clauses[0], at_end=False)
        if found is not None and found[1].position == "edge" and len(found[0]) < len(clauses[0]):
            run, match = found
            follows = self._tokens[clauses[0][len(run)]].text
            if match.any_word_follows or follows in self._task_verbs:
                return run, match

        for places in self._wanted:
            runs = [list(range(first, last)) for first, last in places]
            if not all(i in words for run in runs for i in run):
                continue  # One of them is the priority already.
            for run in reversed(runs):
                match = self._read_run(run)
                if match is not None and len(run) < len(words):
                    return run, match
        return None

    def _suggestions(self, level: int | None) -> list[EntitySpan]:
        """Words left in the name that may have been meant as the
        priority: those kept there by choice, and, where the text has no
        priority, those at either end. Normal is what a task has
        anyway, so a word for it is suggested only if it was kept.
        """
        words = self._name_words()
        result = [
            self._span(toks, match, match.level)
            for first, last in self._kept
            if all(i in words for i in range(first, last))
            for toks in [self._tokens[first:last]]
            if (match := self._read(toks)) is not None
        ]
        if (
            self._marks_kept
            and self._marks.text
            and self._is_free(self._marks)
            and not any(span.end == self._marks.end for span in result)
        ):
            result.append(self._span([self._marks], _PriorityMatch(1, "anywhere"), 1))
        if level is None and len(words) > 1:
            clauses = self._clauses(words)
            for clause, at_end in ((clauses[0], False), (clauses[-1], True)):
                found = self._longest_run(clause, at_end=at_end)
                if found is None:
                    continue
                run, match = found
                if match.level == 2 or match.matched or len(run) == len(words):
                    continue
                if match.position != "edge" and self._in_list(run):
                    continue
                result.append(self._span(self._tokens_of(run), match, match.level))
        return sorted(result, key=lambda s: s.start)


# ---------------------------------------------------------------------------
# Recurrence extraction
# ---------------------------------------------------------------------------


def _plural_weekday(word: str) -> int | None:
    """The day that "mondays" names, numbered like date.weekday().

    Full names only: "on tues" is one Tuesday.
    """
    for number, name in enumerate(calendar.day_name):
        if word == f"{name.lower()}s":
            return number
    return None


def _read_weekday_repeat(
    tokens: list[_Token], i: int, threshold: int
) -> tuple[int, int, int] | None:
    """Read a repeat on a named weekday that starts at token *i*.

    Returns the day, the weeks from one to the next, and its last token.
    """
    if tokens[i].text not in ("every", "each"):
        return None
    weeks, last = 1, i + 1
    if tokens[i].text == "every" and last < len(tokens):
        number, number_end = _tokens_to_number(tokens, last)
        if tokens[last].text == "other":
            weeks, last = 2, last + 1
        elif isinstance(number, int) and number > 0:
            weeks, last = number, number_end + 1
    if last >= len(tokens):
        return None
    day_names = _weekday_numbers()
    match = _fuzzy_match_token(tokens[last].text, list(day_names), threshold)
    return (day_names[match[0]], weeks, last) if match else None


def _extract_frequency(
    tokens: list[_Token], tracker: _SpanTracker
) -> tuple[str | None, int, str | None, time | None, int | None]:
    """Read the frequency as written, before a length can supply one."""
    intents = _get_intents()
    rec_tokens = intents["recurrence_tokens"]
    unit_map = intents["unit_map"]
    unit_multiplier = intents["unit_multiplier"]
    threshold = intents["fuzzy_threshold"]
    rec_type: str | None = None
    rec_interval: int = 1
    times_anno: str | None = None
    time_hint: time | None = None
    rec_span_start: int | None = None
    rec_span_end: int | None = None
    rec_confidence: float = 1.0
    rec_matched: str = ""
    # Only the last frequency wins. Tie a weekday to the span that supplied it.
    named_day: tuple[int, int] | None = None

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if not tracker.is_free(tok.start, tok.end):
            i += 1
            continue

        # "every ..." patterns
        if tok.text == "every" and i + 1 < len(tokens):
            next_tok = tokens[i + 1]

            # "every other <unit>"
            if next_tok.text == "other" and i + 2 < len(tokens):
                unit_tok = tokens[i + 2]
                unit_text = unit_tok.text
                if unit_text in unit_map:
                    rec_type = unit_map[unit_text]
                    rec_interval = 2
                    if unit_text in unit_multiplier:
                        rec_interval = unit_multiplier[unit_text] * 2
                    rec_span_start = tok.start
                    rec_span_end = unit_tok.end
                    i += 3
                    continue

            # "every N <unit>" or "every <number_word> <unit>" or "every forty five minutes"
            num, num_end = _tokens_to_number(tokens, i + 1)
            if num is not None and num_end + 1 < len(tokens):
                unit_tok = tokens[num_end + 1]
                unit_match = _fuzzy_match_token(unit_tok.text, list(unit_map.keys()), threshold)
                if unit_match:
                    matched_unit, _ = unit_match
                    rec_type = unit_map[matched_unit]
                    rec_interval = int(num)
                    if matched_unit in unit_multiplier:
                        rec_interval = unit_multiplier[matched_unit] * int(num)
                    rec_span_start = tok.start
                    rec_span_end = unit_tok.end
                    i = num_end + 2
                    continue

            # "every <unit>" (including morning/night/evening/weekday)
            unit_text = next_tok.text
            every_map = intents["recurrence_every"]
            if unit_text in every_map and every_map[unit_text] is not None:
                entry = every_map[unit_text]
                rec_type, rec_interval = entry[0], entry[1]
                if unit_text in unit_multiplier:
                    rec_interval = unit_multiplier[unit_text]
                rec_span_start = tok.start
                rec_span_end = next_tok.end
                # Time hint for morning/night/evening
                time_hints = intents["recurrence_time_hints"]
                if unit_text in time_hints:
                    time_hint = time_hints[unit_text]
                i += 2
                continue

        # "every Monday", "each Monday", "every other Monday", "every 2 Mondays"
        repeat = _read_weekday_repeat(tokens, i, threshold)
        if repeat is not None:
            day, rec_interval, last = repeat
            rec_type = "weekly"
            rec_span_start = tok.start
            rec_span_end = tokens[last].end
            named_day = rec_span_end, day
            i = last + 1
            continue

        # "on Mondays" repeats by itself, and names the day of a weekly
        # repeat right before it: "every 2 weeks on Mondays".
        if tok.text == "on" and i + 1 < len(tokens):
            day = _plural_weekday(tokens[i + 1].text)
            names_the_day = (
                rec_type == "weekly" and named_day is None and rec_span_end == tokens[i - 1].end
            )
            if day is not None and (rec_type is None or names_the_day):
                if rec_type is None:
                    rec_type = "weekly"
                    rec_span_start = tok.start
                rec_span_end = tokens[i + 1].end
                named_day = rec_span_end, day
                i += 2
                continue

        # Single-token frequency words: "daily", "weekly", etc.
        if tok.text in rec_tokens:
            entry = rec_tokens[tok.text]
            rec_type, rec_interval = entry[0], entry[1]
            rec_span_start = tok.start
            rec_span_end = tok.end
            i += 1
            continue

        # Fuzzy single-token frequency match (strict threshold, min 4 chars)
        _rec_exclude = {"early", "every", "really", "nearly", "easily", "mainly"}
        if tok.text in _rec_exclude:
            i += 1
            continue
        match = _fuzzy_match_token(tok.text, list(rec_tokens.keys()), threshold + 5)
        if match and len(tok.text) >= 4:
            matched_word, confidence = match
            # A typo keeps the word's first letter and changes its length
            # by one at most. Without that, a real word that merely
            # looks like a frequency word is taken for one: "minute" for
            # "minutely", "annual" for "annually", "lightly" for
            # "nightly".
            is_typo = tok.text[0] == matched_word[0] and abs(len(tok.text) - len(matched_word)) <= 1
            if matched_word != tok.text and is_typo:
                entry = rec_tokens[matched_word]
                rec_type, rec_interval = entry[0], entry[1]
                rec_span_start = tok.start
                rec_span_end = tok.end
                rec_confidence = confidence
                rec_matched = matched_word
                i += 1
                continue

        # "N times a <unit>" or "twice a <unit>"
        num = _token_to_number(tok.text)
        if num is not None or tok.text == "twice":
            if tok.text == "twice":
                num = 2
            # "twice a day" — no "times" token
            if (
                tok.text == "twice"
                and i + 1 < len(tokens)
                and tokens[i + 1].text == "a"
                and i + 2 < len(tokens)
            ):
                unit_tok = tokens[i + 2]
                if unit_tok.text in unit_map:
                    rec_type = unit_map[unit_tok.text]
                    rec_interval = 1
                    unit_label = (
                        unit_tok.text.rstrip("s") if unit_tok.text.endswith("s") else unit_tok.text
                    )
                    times_anno = f"({num}x/{unit_label})"
                    rec_span_start = tok.start
                    rec_span_end = unit_tok.end
                    i += 3
                    continue
            # "N times a <unit>"
            if (
                num is not None
                and i + 2 < len(tokens)
                and tokens[i + 1].text in ("times", "time")
                and i + 3 < len(tokens)
                and tokens[i + 2].text == "a"
            ):
                unit_tok = tokens[i + 3]
                unit_text = unit_tok.text
                if unit_text in unit_map:
                    rec_type = unit_map[unit_text]
                    rec_interval = 1
                    unit_label = unit_text.rstrip("s") if unit_text.endswith("s") else unit_text
                    times_anno = f"({num}x/{unit_label})"
                    rec_span_start = tok.start
                    rec_span_end = unit_tok.end
                    i += 4
                    continue

        i += 1

    # Reserve the recurrence span
    weekday = None
    if (
        rec_type is not None
        and rec_span_start is not None
        and rec_span_end is not None
        and tracker.is_free(rec_span_start, rec_span_end)
    ):
        # Check for prefix word before recurrence
        for ptok in tokens:
            if (
                ptok.end == rec_span_start
                or (ptok.end <= rec_span_start and rec_span_start - ptok.end <= 1)
            ) and ptok.text in intents["date_prefixes"]:
                rec_span_start = ptok.start
                break

        if named_day is not None and named_day[0] == rec_span_end:
            weekday = named_day[1]
            day_name = calendar.day_name[weekday]
            display = (
                f"Every {rec_interval} {day_name}s" if rec_interval > 1 else f"Every {day_name}"
            )
        else:
            display = recurrence_label(rec_type, rec_interval)

        tracker.reserve(
            EntitySpan(
                rec_span_start,
                rec_span_end,
                EntityKind.RECURRENCE,
                display,
                rec_confidence,
                rec_matched,
            )
        )

    return rec_type, rec_interval, times_anno, time_hint, weekday


def _extract_recurrence_end(
    text: str,
    tokens: list[_Token],
    tracker: _SpanTracker,
    today: date,
    rec_type: str | None,
    rec_interval: int,
) -> tuple[str | None, date | None, int | None, _Days | None]:
    """Read a count, an end date or a length measured from the first day."""
    intents = _get_intents()
    rec_end_date: date | None = None
    rec_end_count: int | None = None

    # How long it goes on: "for 5 days", "over the next 3 weeks". Where no
    # frequency was written the unit gives it: "for 5 days" is daily.
    # Hours and minutes say how long the task takes and are left to the
    # estimate step, unless the task repeats within them: "every 30
    # minutes for 8 hours". So are days in "every year for 3 days".
    rec_length: _Days | None = None
    for i, tok in enumerate(tokens):
        if tok.text not in intents["lengths"]["leads"]:
            continue
        days = _read_led_days(tokens, i, end_phrase_needed=rec_type is not None)
        if days is not None:
            if not tracker.is_free(tok.start, tokens[days.last].end):
                continue
            whole = int(days.number) if days.number == int(days.number) else None
            if rec_type is None:
                if whole is None:
                    continue
                rec_type = days.kind
            elif days.after(today) < _next_time(today, rec_type, rec_interval):
                continue
            if whole is not None and days.kind == rec_type and rec_interval == 1:
                rec_end_count = whole
                display = f"{rec_type.capitalize()} for {whole}"
            else:
                # Not a number of times: "daily for 2 weeks". The day it
                # ends on is known once the first day is.
                rec_length = days
                display = " ".join(t.text for t in tokens[i : days.last + 1])
            tracker.reserve(
                EntitySpan(tok.start, tokens[days.last].end, EntityKind.RECURRENCE, display)
            )
            break
        length = _read_led_length(tokens, i, tracker) if rec_type == "minutely" else None
        if length is None or not tracker.is_free(tok.start, tokens[length.last].end):
            continue
        # A shorter one is that of each time: "every hour for 10 minutes".
        if length.minutes >= rec_interval:
            rec_end_count = math.ceil(length.minutes / rec_interval)
            display = "Once" if rec_end_count == 1 else f"{rec_end_count} times"
            tracker.reserve(
                EntitySpan(tok.start, tokens[length.last].end, EntityKind.RECURRENCE, display)
            )
            break

    # Look for "until <date>" suffix
    for i in range(len(tokens) - 1):
        if tokens[i].text != "until":
            continue
        start = tokens[i].start
        if not tracker.is_free(start, tokens[i].end):
            continue
        # "until 5pm" and "until noon" name a time of day, which the
        # time step reads; an end date is a day.
        following = tokens[i + 1].text
        after = tokens[i + 2].text if i + 2 < len(tokens) else None
        if following in intents["time_of_day"] or _parse_time_token(following) is not None:
            continue
        # "until feb 28", "until 28 feb", "until 2/28". A day that does
        # not exist ends nothing and stays in the name.
        found = _read_month_day(tokens, i + 1) or _read_numeric_date(tokens, i + 1)
        if found is not None:
            end_day = found.next_date(today)
            if end_day is not None:
                rec_end_date = end_day
                tracker.reserve(
                    EntitySpan(
                        start, tokens[found.last].end, EntityKind.RECURRENCE, f"until {end_day}"
                    )
                )
            break
        # A bare hour is a time of day: "until 5", "from 2 until 5". With
        # a unit after it the number belongs to a duration ("until 3
        # weeks are up").
        hour = None if following in intents["quantity_words"] else _token_to_number(following)
        if hour is not None and 1 <= hour <= 12 and after not in intents["time_estimate_units"]:
            continue
        # "until 2 hours" names no day.
        if hour is not None and after in _clock_units():
            continue
        # "until the 5th": the day of this month, or of the next once it
        # has passed. Left to the date parser, a bare ordinal is read as
        # a month.
        if following == "the" and after is not None:
            beyond = tokens[i + 3].text if i + 3 < len(tokens) else None
            day_num, consumed = _ordinal_to_day(after, beyond)
            last = i + 1 + consumed
            if day_num is not None:
                try:
                    end_day = date(today.year, today.month, day_num)
                except ValueError:
                    end_day = None
                if end_day is not None:
                    if end_day <= today:
                        end_day = _add_months(end_day, 1)
                    rec_end_date = end_day
                    tracker.reserve(
                        EntitySpan(
                            start, tokens[last].end, EntityKind.RECURRENCE, f"until {end_day}"
                        )
                    )
                    break
        # Remaining text after "until"
        remaining = text[tokens[i + 1].start :]
        try:
            import dateparser as _dp

            dt = _dp.parse(
                remaining,
                languages=["en"],
                settings={
                    "RELATIVE_BASE": _datetime(today.year, today.month, today.day),
                    "PREFER_DATES_FROM": "future",
                },
            )
            if dt is not None:
                rec_end_date = dt.date()
                end = len(text)  # Consume rest of text
                tracker.reserve(
                    EntitySpan(start, end, EntityKind.RECURRENCE, f"until {rec_end_date}")
                )
        except Exception:
            pass
        break

    return rec_type, rec_end_date, rec_end_count, rec_length


# ---------------------------------------------------------------------------
# Pomodoro extraction
# ---------------------------------------------------------------------------


def _extract_pomodoro(tokens: list[_Token], tracker: _SpanTracker) -> int | None:
    """Extract pomodoro estimate: ~N/approx N followed by a pomodoro unit word."""
    intents = _get_intents()
    pom_units = intents["pomodoro_units"]
    approx_prefixes = intents["approximation_prefixes"]
    threshold = intents["fuzzy_threshold"]
    time_units = intents["time_estimate_units"]

    def _try_pom(num: int, start: int, end: int) -> int:
        tracker.reserve(EntitySpan(start, end, EntityKind.POMODORO, f"~{num} pom"))
        return num

    # Pattern 1: ~N tokens
    for i, tok in enumerate(tokens):
        if not tok.text.startswith("~"):
            continue
        if not tracker.is_free(tok.start, tok.end):
            continue

        rest = tok.text[1:]
        if not rest:
            continue

        # Parse number from rest (digits or number word)
        num_str = ""
        unit_part = ""
        for ch in rest:
            if ch.isdigit():
                num_str += ch
            else:
                unit_part = rest[len(num_str) :]
                break
        if num_str:
            # Validate the whole numeric prefix before fuzzy-matching the unit;
            # a non-decimal digit must not become part of a misspelled unit.
            if not num_str.isdecimal():
                continue
            num = int(num_str)
        else:
            num = _token_to_number(rest)
            if num is None:
                continue
            unit_part = ""

        # Unit in same token: ~3p, ~2pom
        if unit_part:
            if _fuzzy_match_token(unit_part, list(pom_units), threshold):
                return _try_pom(num, tok.start, tok.end)
            if unit_part in time_units:
                continue  # Time estimate, not pomodoro

        # Unit in next token: ~3 sessions, ~2 pom
        if i + 1 < len(tokens):
            next_tok = tokens[i + 1]
            if tracker.is_free(next_tok.start, next_tok.end):
                if _fuzzy_match_token(next_tok.text, list(pom_units), threshold):
                    return _try_pom(num, tok.start, next_tok.end)
                if next_tok.text in time_units:
                    continue  # Two-token estimate like ~2 hr — handled by estimate extractor

        # Bare ~N without unit — pomodoro if small number
        if num <= 20 and not unit_part:
            return _try_pom(num, tok.start, tok.end)

    # Pattern 2: approximation prefix + N + unit ("approximately 3 sessions", "about two pom")
    for i, tok in enumerate(tokens):
        if tok.text not in approx_prefixes:
            continue
        if not tracker.is_free(tok.start, tok.end):
            continue
        if i + 2 >= len(tokens):
            continue
        num = _token_to_number(tokens[i + 1].text)
        if num is None:
            continue
        unit_tok = tokens[i + 2]
        # Skip if unit is an am/pm marker (e.g., "around three pm" is a time, not pomodoro)
        if unit_tok.text in ("am", "pm", "a.m.", "p.m."):
            continue
        if tracker.is_free(unit_tok.start, unit_tok.end) and _fuzzy_match_token(
            unit_tok.text, list(pom_units), threshold
        ):
            return _try_pom(num, tok.start, unit_tok.end)

    return None


# ---------------------------------------------------------------------------
# Estimated minutes extraction (NEW)
# ---------------------------------------------------------------------------


def _fractional_hour_phrase(tokens: list[_Token], start: int) -> tuple[int, int] | None:
    """Match a fractional-hour idiom starting at tokens[start].

    Returns ``(minutes, end_idx_inclusive)`` or None. Handles:
        half an hour / half hour / a half hour / a half an hour → 30
        a quarter of an hour / quarter of an hour / quarter hour → 15
        N quarters of an hour  (N ∈ {1,2,3}) → N × 15
        three quarters hour → 45

    Used by both _extract_estimated_minutes (bare idiom → duration)
    and the "in" branch of _extract_dates_and_times (prefixed by
    "in" → relative future time). Keeping the match logic in one
    place guarantees the two extractors agree on what counts as a
    fractional-hour phrase, so a new form added here is picked up
    by both paths with no further changes.
    """
    n_toks = len(tokens)
    if start >= n_toks:
        return None
    t0 = tokens[start].text
    # "half an hour" / "half hour"
    if t0 == "half":
        if (
            start + 2 < n_toks
            and tokens[start + 1].text in ("an", "a")
            and tokens[start + 2].text in ("hour", "hr")
        ):
            return 30, start + 2
        if start + 1 < n_toks and tokens[start + 1].text in ("hour", "hr"):
            return 30, start + 1
    # "a half hour" / "a half an hour"
    if t0 in ("a", "an") and start + 1 < n_toks and tokens[start + 1].text == "half":
        if (
            start + 3 < n_toks
            and tokens[start + 2].text in ("an", "a")
            and tokens[start + 3].text in ("hour", "hr")
        ):
            return 30, start + 3
        if start + 2 < n_toks and tokens[start + 2].text in ("hour", "hr"):
            return 30, start + 2
    # "a quarter of an hour" / "quarter of an hour" / "quarter hour"
    if t0 == "quarter" or (
        t0 in ("a", "an") and start + 1 < n_toks and tokens[start + 1].text == "quarter"
    ):
        q_start = start + 1 if t0 in ("a", "an") else start
        if (
            q_start + 3 < n_toks
            and tokens[q_start + 1].text == "of"
            and tokens[q_start + 2].text in ("an", "a")
            and tokens[q_start + 3].text in ("hour", "hr")
        ):
            return 15, q_start + 3
        if q_start + 1 < n_toks and tokens[q_start + 1].text in ("hour", "hr"):
            return 15, q_start + 1
    # "N quarters of an hour" (N ∈ {1,2,3})
    n_val, n_end = _tokens_to_number(tokens, start)
    if (
        n_val is not None
        and 1 <= int(n_val) <= 3
        and n_end + 1 < n_toks
        and tokens[n_end + 1].text in ("quarters", "quarter")
    ):
        q_end = n_end + 1
        if (
            q_end + 3 < n_toks
            and tokens[q_end + 1].text == "of"
            and tokens[q_end + 2].text in ("an", "a")
            and tokens[q_end + 3].text in ("hour", "hr")
        ):
            return int(n_val) * 15, q_end + 3
        if q_end + 1 < n_toks and tokens[q_end + 1].text in ("hour", "hr"):
            return int(n_val) * 15, q_end + 1
    return None


class _Length(NamedTuple):
    """How long something takes or goes on, as the text has it."""

    minutes: int
    last: int  # Index of its last token


class _Days(NamedTuple):
    """A number of days, weeks, months or years, as the text has it."""

    number: int | float
    kind: str  # The frequency of the unit: "weekly" for weeks
    last: int  # Index of its last token

    def after(self, first: date) -> date:
        """The day after the last one, counted from the first. Half a
        month is 15 days."""
        if self.kind in ("daily", "weekly"):
            return _days_later(first, self.number * _DAYS_IN[self.kind])
        months = self.number * _MONTHS_IN[self.kind]
        if months >= (date.max.year - first.year) * 12:
            return date.max
        return _days_later(_add_months(first, int(months)), months % 1 * 30)


_DAYS_IN = {"daily": 1, "weekly": 7}
_MONTHS_IN = {"monthly": 1, "yearly": 12}


def _days_later(first: date, days: float) -> date:
    """The date so many days on, or the last there is."""
    left = (date.max - first).days
    return first + timedelta(days=min(math.ceil(days), left))


def _next_time(first: date, kind: str, interval: int) -> date:
    """The day of the second occurrence. Within a day or two for one that
    repeats by the minute."""
    if kind == "minutely":
        return _days_later(first, interval / 1440)
    return _Days(interval, kind, 0).after(first)


def _read_amount(tokens: list[_Token], i: int) -> tuple[int | float | None, int]:
    """Read the number of an amount: "3", "forty five", "two and a half",
    "a couple of". Returns it and the index of its last token."""
    amount_words = _get_intents()["amounts"]
    couple_few: dict[str, int] = _get_intents()["couple_few"]
    num, num_end = _tokens_to_number(tokens, i)
    # "a couple of hours", "a few minutes": the article belongs to
    # the amount, and so does an "of" after it.
    if (
        i + 1 < len(tokens)
        and tokens[i].text in amount_words["articles"]
        and tokens[i + 1].text in couple_few
    ):
        num, num_end = couple_few[tokens[i + 1].text], i + 1
    if (
        num is not None
        and tokens[num_end].text in couple_few
        and num_end + 1 < len(tokens)
        and tokens[num_end + 1].text in amount_words["partitives"]
    ):
        num_end += 1
    return num, num_end


def _and_a_half(tokens: list[_Token], i: int) -> bool:
    """Whether the three tokens from ``i`` on are "and a half"."""
    words = [tok.text for tok in tokens[i : i + 3]]
    return words in (["and", "a", "half"], ["and", "an", "half"])


def _read_length(tokens: list[_Token], i: int, tracker: _SpanTracker) -> _Length | None:
    """Read an amount and its unit: "30 minutes", "one hour and thirty
    minutes", "two and a half hours", "an hour and a half", "2 hours 15"."""
    time_units: dict[str, int] = _get_intents()["time_estimate_units"]
    num, num_end = _read_amount(tokens, i)
    unit_idx = num_end + 1
    if num is None or num <= 0 or unit_idx >= len(tokens):
        return None
    unit = tokens[unit_idx].text
    if unit not in time_units:
        return None
    start = tokens[i].start
    if not tracker.is_free(start, tokens[unit_idx].end):
        return None
    total = int(num * time_units[unit])
    last = unit_idx

    # Compound forms after "N unit":
    #   (a) "N unit and a half" → + half the unit value
    #   (b) "N unit and M unit2" → + M * unit2
    #   (c) "N hour(s) M [minutes]"
    after = unit_idx + 1
    if _and_a_half(tokens, after):
        half_minutes = time_units[unit] // 2
        if half_minutes > 0 and tracker.is_free(start, tokens[after + 2].end):
            total += half_minutes
            last = after + 2
    elif after + 2 < len(tokens) and tokens[after].text == "and":
        num2, num2_end = _tokens_to_number(tokens, after + 1)
        if num2 is not None and num2_end + 1 < len(tokens):
            unit2 = tokens[num2_end + 1]
            if unit2.text in time_units and tracker.is_free(start, unit2.end):
                total += int(num2 * time_units[unit2.text])
                last = num2_end + 1
    elif unit in ("hour", "hours", "hr", "hrs") and after < len(tokens):
        # "one hour thirty" → 90, "two hours fifteen minutes" → 135
        num2, num2_end = _tokens_to_number(tokens, after)
        if num2 is not None and 0 < int(num2) < 60 and tracker.is_free(start, tokens[num2_end].end):
            total += int(num2)
            last = num2_end
            minutes_idx = num2_end + 1
            if (
                minutes_idx < len(tokens)
                and time_units.get(tokens[minutes_idx].text) == 1
                and tracker.is_free(start, tokens[minutes_idx].end)
            ):
                last = minutes_idx
    return _Length(total, last)


def _clock_units() -> dict[str, int]:
    """The words for hours and minutes, with their number of minutes."""
    units: dict[str, int] = _get_intents()["time_estimate_units"]
    return {unit: minutes for unit, minutes in units.items() if minutes in (1, 60)}


def _inline_minutes(text: str, units: Mapping[str, int]) -> int | None:
    """Parse NhNm / Nm / Nh from a string like '90m', '2h', '1h30m', '2h30'."""
    total = 0
    pos = 0
    found = False
    unit_str = ""
    while pos < len(text):
        num_str = ""
        while pos < len(text) and text[pos].isdecimal():
            num_str += text[pos]
            pos += 1
        if not num_str:
            break
        if pos == len(text) and units.get(unit_str) == 60 and int(num_str) < 60:
            total += int(num_str)
            break
        unit_str = ""
        while pos < len(text) and text[pos].isalpha():
            unit_str += text[pos]
            pos += 1
        if unit_str in units:
            total += int(num_str) * units[unit_str]
            found = True
        else:
            break
    return total if found and total > 0 else None


def _after_lead(tokens: list[_Token], i: int) -> int:
    """The index of the amount after a lead word at ``i``: past "the next"
    and "a period of"."""
    fillers = _get_intents()["lengths"]["fillers"]
    i += 1
    while i < len(tokens) and (
        tokens[i].text in fillers
        or (tokens[i].text == "a" and i + 1 < len(tokens) and tokens[i + 1].text in fillers)
    ):
        i += 1
    return i


def _end_phrase_after(tokens: list[_Token], last: int) -> int | None:
    """The index of the last token of an "is over" after ``last``."""
    phrase = " ".join(tok.text for tok in tokens[last + 1 : last + 3])
    return last + 2 if phrase in _get_intents()["duration_end_phrases"] else None


def _read_led_days(tokens: list[_Token], i: int, *, end_phrase_needed: bool) -> _Days | None:
    """Read "for 5 days", "over the next few weeks" or "until 3 days are
    over", with the lead word at ``i``.

    With ``end_phrase_needed``, "until 3 days" alone is not read as one: it
    may go on with "before friday".
    """
    intents = _get_intents()
    num, num_end = _read_amount(tokens, _after_lead(tokens, i))
    unit_idx = num_end + 1
    if num is None or num <= 0 or unit_idx >= len(tokens):
        return None
    kind = intents["unit_map"].get(tokens[unit_idx].text, "minutely")
    if kind == "minutely":
        return None
    last = unit_idx
    if _and_a_half(tokens, unit_idx + 1):
        num, last = num + 0.5, unit_idx + 3
    end = _end_phrase_after(tokens, last)
    if end is None and end_phrase_needed and tokens[i].text in intents["lengths"]["end_leads"]:
        return None
    return _Days(num, kind, last if end is None else end)


def _decimal(word: str) -> float | None:
    """The number written as "1.5" or "1,5"."""
    whole, _, part = word.replace(",", ".").partition(".")
    if not (whole.isdecimal() and part.isdecimal() and len(part) <= 2):
        return None
    return float(f"{whole}.{part}")


def _read_led_length(tokens: list[_Token], i: int, tracker: _SpanTracker) -> _Length | None:
    """Read "for 2 hours", "over the next 30 minutes", "for half an hour",
    "for about 1.5 hours", "for 1h30m" or "until 2 hours are up", with the
    lead word at ``i``."""
    intents = _get_intents()
    if tokens[i].text not in intents["lengths"]["leads"]:
        return None
    first = _after_lead(tokens, i)
    if first < len(tokens) and tokens[first].text in intents["approximation_prefixes"]:
        first += 1
    if first >= len(tokens):
        return None
    word = tokens[first].text
    following = tokens[first + 1].text if first + 1 < len(tokens) else ""
    clock_units = _clock_units()
    length: _Length | None = None
    if (inline := _inline_minutes(word, clock_units)) is not None:
        length = _Length(inline, first)
        # "2h 30m"
        more = _inline_minutes(following, clock_units)
        if inline % 60 == 0 and more is not None and more < 60:
            length = _Length(inline + more, first + 1)
    elif (fraction := _fractional_hour_phrase(tokens, first)) is not None:
        length = _Length(*fraction)
    elif (hours := _decimal(word)) is not None:
        if following in clock_units:
            length = _Length(round(hours * clock_units[following]), first + 1)
    else:
        length = _read_length(tokens, first, tracker)
    if length is None or length.minutes <= 0:
        return None
    end = _end_phrase_after(tokens, length.last)
    if end is not None:
        return length._replace(last=end)
    return None if tokens[i].text in intents["lengths"]["end_leads"] else length


def _is_distance(word: str) -> bool:
    """Whether "400m" is meters: nobody writes so many minutes that way."""
    return word.endswith("m") and word[:-1].isdecimal() and int(word[:-1]) >= 100


def _extract_estimated_minutes(tokens: list[_Token], tracker: _SpanTracker) -> int | None:
    """Extract time estimate: ~90m, ~2h, for 2 hours, approximately 2 hours, 90 min."""
    intents = _get_intents()
    time_units = intents["time_estimate_units"]
    approx_prefixes = intents["approximation_prefixes"]

    def _make_display(minutes: int) -> str:
        return format_duration(minutes)

    # Pattern 1: ~NhNm / ~Nm / ~Nh in a single token
    for i, tok in enumerate(tokens):
        if not tok.text.startswith("~"):
            continue
        if not tracker.is_free(tok.start, tok.end):
            continue
        rest = tok.text[1:]
        if not rest:
            continue

        result = _inline_minutes(rest, time_units)
        if result is not None:
            tracker.reserve(
                EntitySpan(tok.start, tok.end, EntityKind.ESTIMATE, _make_display(result))
            )
            return result

        # Pattern 2: ~N <unit> as two tokens (e.g. "~2 hr", "~90 min")
        num = _token_to_number(rest)
        if num is not None and i + 1 < len(tokens):
            next_tok = tokens[i + 1]
            if next_tok.text in time_units and tracker.is_free(tok.start, next_tok.end):
                total = num * time_units[next_tok.text]
                tracker.reserve(
                    EntitySpan(tok.start, next_tok.end, EntityKind.ESTIMATE, _make_display(total))
                )
                return total

    # A length with its lead word: "for 2 hours", "over the next 30
    # minutes". Before the amounts without one, which may be something
    # else: "remind me 10 minutes before the meeting for 2 hours".
    for i, tok in enumerate(tokens):
        length = _read_led_length(tokens, i, tracker)
        if length is None or not tracker.is_free(tok.start, tokens[length.last].end):
            continue
        if _is_distance(tokens[length.last].text):
            continue
        tracker.reserve(
            EntitySpan(
                tok.start,
                tokens[length.last].end,
                EntityKind.ESTIMATE,
                _make_display(length.minutes),
            )
        )
        return length.minutes

    # Pattern 3: approximation prefix + N + unit ("approximately 2 hours", "about 90 min")
    for i, tok in enumerate(tokens):
        if tok.text not in approx_prefixes:
            continue
        if not tracker.is_free(tok.start, tok.end):
            continue
        if i + 2 >= len(tokens):
            continue
        num, num_end = _tokens_to_number(tokens, i + 1)
        if num is None:
            continue
        unit_idx = num_end + 1
        if unit_idx < len(tokens):
            unit_tok = tokens[unit_idx]
            if unit_tok.text in time_units and tracker.is_free(tok.start, unit_tok.end):
                total = int(num * time_units[unit_tok.text])
                tracker.reserve(
                    EntitySpan(tok.start, unit_tok.end, EntityKind.ESTIMATE, _make_display(total))
                )
                return total

    # Pattern 3.5: Fractional-hour idioms that don't fit the bare
    # "N unit" shape. Handles "half an hour" → 30, "a quarter of an
    # hour" → 15, "three quarters of an hour" → 45, and so on. Must
    # run before Pattern 4 or the bare number at the front of "three
    # quarters of an hour" would be consumed as if "three" were a
    # unit count.
    #
    # Guard: skip when any token in the matched phrase is preceded
    # (within 4 tokens) by "in". That's a relative-time prefix that
    # the date extractor will pick up later via the same
    # _fractional_hour_phrase helper, so we must leave the span
    # unreserved for it. The single-token lookback (prev tok == "in")
    # isn't enough because phrases like "in a quarter of an hour"
    # start matching two tokens after the "in" trigger.
    def _preceded_by_in(start: int) -> bool:
        for k in range(1, 5):
            j = start - k
            if j < 0:
                return False
            if tokens[j].text == "in":
                return True
        return False

    for i, tok in enumerate(tokens):
        if not tracker.is_free(tok.start, tok.end):
            continue
        if _preceded_by_in(i):
            continue
        match = _fractional_hour_phrase(tokens, i)
        if match is None:
            continue
        minutes, end_idx = match
        span_end = tokens[end_idx].end
        if not tracker.is_free(tok.start, span_end):
            continue
        tracker.reserve(
            EntitySpan(tok.start, span_end, EntityKind.ESTIMATE, _make_display(minutes))
        )
        return minutes

    # Pattern 4: bare N unit(s) [and M unit(s)] without prefix
    # "thirty minutes", "ninety minutes", "one hour and thirty minutes", "two and a half hours"
    # Guard: skip if the immediately preceding token is a work-duration
    # or fraction anchor, OR if any token within the last 4 positions
    # is "in" (relative-time prefix). The 4-token lookback catches
    # "in three quarters of an hour" matching at "an hour", where the
    # immediate prev is "of".
    _ESTIMATE_SKIP_PREV = {"length", "session", "half", "every"}
    for i, tok in enumerate(tokens):
        if not tracker.is_free(tok.start, tok.end):
            continue
        if i > 0 and tokens[i - 1].text in _ESTIMATE_SKIP_PREV:
            continue
        if _preceded_by_in(i):
            continue
        # Check 2 tokens back through articles: "in a couple days"
        if (
            i > 1
            and tokens[i - 1].text in ("a", "an")
            and tokens[i - 2].text in _ESTIMATE_SKIP_PREV
        ):
            continue
        length = _read_length(tokens, i, tracker)
        if length is None:
            continue
        # Guard: "a m" after a number word 1-12 is likely am/pm, not "1 minute"
        if tok.text == "a" and tokens[i + 1].text == "m" and i > 0:
            prev_num = _token_to_number(tokens[i - 1].text)
            if prev_num is not None and 1 <= prev_num <= 12:
                continue
        span_end = tokens[length.last].end
        display = _make_display(length.minutes)
        tracker.reserve(EntitySpan(tok.start, span_end, EntityKind.ESTIMATE, display))
        return length.minutes

    return None


def _extract_work_duration(tokens: list[_Token], tracker: _SpanTracker) -> int | None:
    """Extract per-task work duration: 'session length N minutes/min'."""
    for i in range(len(tokens) - 3):
        if tokens[i].text != "session" or tokens[i + 1].text != "length":
            continue
        start = tokens[i].start
        if not tracker.is_free(start, tokens[i + 1].end):
            continue
        num = _token_to_number(tokens[i + 2].text)
        if num is None:
            continue
        # Check for unit: "minutes", "min"
        if i + 3 < len(tokens) and tokens[i + 3].text in ("minutes", "minute", "min"):
            end = tokens[i + 3].end
            if tracker.is_free(start, end):
                tracker.reserve(
                    EntitySpan(start, end, EntityKind.WORK_DURATION, f"{num}min session")
                )
                return num
        # No unit — just "session length N"
        end = tokens[i + 2].end
        if tracker.is_free(start, end):
            tracker.reserve(EntitySpan(start, end, EntityKind.WORK_DURATION, f"{num}min session"))
            return num

    return None


# ---------------------------------------------------------------------------
# Date/time extraction via dateparser
# ---------------------------------------------------------------------------


def _fraction_or_count(tokens: list[_Token], i: int) -> bool:
    """A slash in "1/2 of rent", "1/2 cup" or "chapter 2/29" gives no date."""
    left, _, right = tokens[i].text.partition("/")
    if not left.isdecimal() or not right.isdecimal():
        return False
    intents = _get_intents()
    before = tokens[i - 1].text if i else ""
    after = tokens[i + 1].text if i + 1 < len(tokens) else ""
    if before in intents["date_prefixes"]:
        return False
    return (
        before in intents["counting_words"]
        or after in intents["amounts"]["partitives"]
        or after in intents["fraction_units"]
    )


def _date_search_text(text: str, tokens: list[_Token]) -> str:
    """Hide parts of the name from dateparser without shifting any spans."""
    # Some numeric characters in names would be read as ordinary digits.
    readable = ["x" if ch.isnumeric() and not ch.isdecimal() else ch for ch in text]

    # Leave a fraction out of the search, even beside a real date.
    for i, tok in enumerate(tokens):
        if "/" in tok.text and _fraction_or_count(tokens, i):
            readable[tok.start : tok.end] = "x" * (tok.end - tok.start)

    # dateparser takes "we" for Wednesday, even in "we have to buy milk".
    # Mask whole words before the search so "we" cannot join a real date
    # beside it. "mo" means months in "in 2 mo" and is not a weekday here.
    start = 0
    for end, ch in enumerate(text + " "):
        if ch.isalnum():
            continue
        if end - start == 2:
            word = text[start:end].lower()
            # Keep the ordinal suffix in dates such as "4 th of July" or "4-th July".
            ordinal = False
            if word == "th":
                before = start - 1
                while before >= 0 and (text[before].isspace() or text[before] in ",-"):
                    before -= 1
                ordinal = before >= 0 and text[before].isdecimal()
            if word in {"tu", "we", "th", "fr", "sa", "su"} and not ordinal:
                readable[start:end] = "xx"
        start = end + 1
    return "".join(readable)


def _weekday_numbers() -> dict[str, int]:
    """Full and abbreviated day names, numbered like date.weekday()."""
    days = {}
    for i in range(7):
        days[calendar.day_name[i].lower()] = i
        days[calendar.day_abbr[i].lower()] = i
    return days


def _resolve_day_name(name: str, today: date) -> date:
    """Resolve a day name to the next occurrence (never today)."""
    target = _weekday_numbers().get(name.lower())
    if target is None:
        return today
    diff = (target - today.weekday()) % 7
    if diff == 0:
        diff = 7  # Never today — "Friday" on Friday means next Friday
    return today + timedelta(days=diff)


def _resolve_next_day_name(name: str, today: date) -> date:
    """Resolve 'next <day>' to the occurrence AFTER the upcoming one."""
    upcoming = _resolve_day_name(name, today)
    return upcoming + timedelta(days=7)


def _add_months(d: date, months: int) -> date:
    """Add months to a date, clamping day to valid range."""
    import calendar as _cal

    month = d.month + months
    year = d.year + (month - 1) // 12
    month = (month - 1) % 12 + 1
    max_day = _cal.monthrange(year, month)[1]
    return date(year, month, min(d.day, max_day))


def _month_numbers() -> dict[str, int]:
    """Month names and their abbreviations, lowercase, with their numbers."""
    months = {"sept": 9}
    for i in range(1, 13):
        months[calendar.month_name[i].lower()] = i
        months[calendar.month_abbr[i].lower()] = i
    return months


def _without_ordinal_suffix(word: str) -> str:
    return word.removesuffix("st").removesuffix("nd").removesuffix("rd").removesuffix("th")


def _ordinal_to_day(token_text: str, next_token_text: str | None = None) -> tuple[int | None, int]:
    """Convert token(s) to a day-of-month (1-31) from digit ordinals or ordinal words.

    Handles: "1st", "2nd", "15th", "first", "fifteenth", "twenty-first",
    and two-token "twenty first" (voice dictation, no hyphen).

    Returns (day_number_or_None, tokens_consumed). tokens_consumed is 1 or 2.
    """
    intents = _get_intents()
    ordinals = intents["ordinal_words"]

    # Digit-based: strip suffix
    stripped = _without_ordinal_suffix(token_text)
    if stripped.isdecimal():
        num = int(stripped)
        if 1 <= num <= 31:
            return num, 1

    # Single word ordinal: "first", "fifteenth", "twentieth"
    val = ordinals.get(token_text)
    if val is not None:
        return val, 1

    # Two-token compound: "twenty first" → look up "twenty-first" (hyphenated form)
    if next_token_text is not None:
        hyphenated = f"{token_text}-{next_token_text}"
        val = ordinals.get(hyphenated)
        if val is not None:
            return val, 2

    return None, 0


class _MonthDay(NamedTuple):
    """A month and a day as the text has them, which may not exist."""

    month: int
    day: int
    year: int | None  # Where the text gives one
    last: int  # Index of the last token that belongs to it
    end_day: int | None = None  # Last day of a range within the month

    def next_date(self, today: date, *, every_year: bool = False) -> date | None:
        """The date meant: the next one, today included, or the one of the
        year given. None for a day that does not exist.

        Feb 29 is that of the next leap year. For something done
        ``every_year`` it is Feb 28 in the years that have no 29th.
        """
        if self.year is not None:
            years = range(self.year, self.year + 1)
        else:
            # Leap years are at most eight apart (2096, 2104).
            years = range(today.year, today.year + 9)
        for year in years:
            day = self.day
            if every_year and self.year is None and (self.month, day) == (2, 29):
                day = 29 if calendar.isleap(year) else 28
            try:
                found = date(year, self.month, day)
                if (
                    self.end_day is not None
                    and not day <= self.end_day <= calendar.monthrange(year, self.month)[1]
                ):
                    continue
            except ValueError:
                continue
            if self.year is not None or found >= today:
                return found
        return None


def _day_number(tokens: list[_Token], i: int, *, spoken: bool) -> tuple[int | None, int]:
    """The number at token ``i`` that can stand beside a month, and the
    index of its last token: "28", "28th", "twenty eighth", and with
    ``spoken`` "twenty eight".

    Two digits are taken whatever they are, so that "mar 32" is a day
    that does not exist and not a March of 2032.
    """
    if i >= len(tokens):
        return None, i
    word = tokens[i].text
    following = tokens[i + 1].text if i + 1 < len(tokens) else None
    day, consumed = _ordinal_to_day(word, following)
    if day is not None:
        return day, i + consumed - 1
    if word.isdecimal():
        return (int(word) if len(word) <= 2 else None), i
    if not spoken:
        return None, i
    number_words = _get_intents()["number_words"]
    number = number_words.get(word)
    unit = number_words.get(following)
    if number in (20, 30) and unit is not None and 1 <= unit <= 9:
        return number + unit, i + 1
    return number, i


def _check_ampm_at(tokens: list[_Token], idx: int) -> tuple[str | None, int]:
    """Check for am/pm at token index. Returns (ampm, last_consumed_idx)."""
    if idx >= len(tokens):
        return None, idx - 1
    t = tokens[idx].text
    if t in ("am", "a.m."):
        return "am", idx
    if t in ("pm", "p.m."):
        return "pm", idx
    if t == "a" and idx + 1 < len(tokens) and tokens[idx + 1].text == "m":
        return "am", idx + 1
    if t == "p" and idx + 1 < len(tokens) and tokens[idx + 1].text == "m":
        return "pm", idx + 1
    return None, idx - 1


def _day_range(word: str) -> tuple[int, int] | None:
    """Two day numbers in one word, as in "26-28", "1st–3rd" or "26-28th"."""
    left, _, right = word.replace("\u2013", "-").partition("-")
    left, right = _without_ordinal_suffix(left), _without_ordinal_suffix(right)
    if left.isdecimal() and right.isdecimal() and len(left) <= 2 and len(right) <= 2:
        return int(left), int(right)
    return None


def _day_range_tokens(tokens: list[_Token], months: dict[str, int]) -> list[_Token]:
    """Leave the parentheses of "(feb 26-28)" and the priority of "feb 26-28!"
    outside the date span, as for a single day.
    """
    result = tokens.copy()
    for i, (a, b) in enumerate(pairwise(tokens)):
        if not (a.text.startswith("(") or b.text.endswith((")", "!", "?"))):
            continue
        first, last = a.text.lstrip("("), b.text.rstrip(")!?")
        if (first in months and _day_range(last)) or (last in months and _day_range(first)):
            start = a.start + len(a.text) - len(first)
            end = b.end - (len(b.text) - len(last))
            result[i] = _Token(first, a.original.lstrip("("), start, a.end)
            result[i + 1] = _Token(last, b.original.rstrip(")!?"), b.start, end)
    return result


def _read_month_day(tokens: list[_Token], i: int, *, spoken: bool = True) -> _MonthDay | None:
    """Read a month and a day that start at token ``i``, in either order:
    "feb 28", "february the 28th", "28 feb", "the 28th of february",
    each with or without a year after it.
    """

    def at(index: int) -> str:
        return tokens[index].text if index < len(tokens) else ""

    months = _month_numbers()
    month = months.get(at(i))
    first = i + 1 if month is not None else i
    if at(first) == "the":
        first += 1
    day, last = _day_number(tokens, first, spoken=spoken)
    end_day = None
    if day is None:
        # A task has one due date. In "feb 26-28" it is the first day,
        # and 28 is not a year. Leave "3-5 pm" to the clock reader.
        days = _day_range(at(first))
        if days is None or _check_ampm_at(tokens, first + 1)[0] is not None:
            return None
        day, end_day = days
    if month is None:
        has_of = at(last + 1) == "of"
        last += 2 if has_of else 1
        month = months.get(at(last))
        if month is None:
            return None
        # "the second may be wrong", "two may be enough"
        if at(last) == "may" and not has_of and not at(first)[0].isdecimal():
            return None

    year = None
    if at(last + 1).isdecimal() and len(at(last + 1)) == 4:
        last += 1
        year = int(at(last))
    return _MonthDay(month, day, year, last, end_day)


def _read_numeric_date(tokens: list[_Token], i: int, *, hyphen: bool = True) -> _MonthDay | None:
    """Read token ``i`` as a month and a day in numbers: "2/28",
    "2/28/2027", "2-28". The month comes first, unless only the second
    number can be one ("25/12"). ``hyphen`` tells whether two numbers
    with a hyphen count.
    """
    text = tokens[i].text
    mark = "/" if "/" in text else "-"
    parts = text.split(mark)
    if (
        len(parts) not in (2, 3)
        or not all(part.isdecimal() for part in parts)
        or any(len(part) > 2 for part in parts[:2])
        or (mark == "-" and len(parts) == 2 and not hyphen)
        or (mark == "/" and _fraction_or_count(tokens, i))
    ):
        return None
    month, day = int(parts[0]), int(parts[1])
    if month > 12 >= day:
        month, day = day, month
    year = None
    if len(parts) == 3:
        if len(parts[2]) not in (2, 4):
            return None
        year = int(parts[2]) + (2000 if len(parts[2]) == 2 else 0)
    return _MonthDay(month, day, year, i)


def _extract_dates_and_times(
    text: str,
    tokens: list[_Token],
    tracker: _SpanTracker,
    today: date,
    *,
    now: _datetime,
    every_year: bool = False,
    allow_yearly_prefix: bool = True,
    repeats: bool = False,
    weekday_named: bool = False,
) -> _DateTimeResult:
    """Extract dates and times: token-based for common patterns, dateparser for complex ones.

    ``every_year`` is for a task that repeats each year, see
    ``_MonthDay.next_date``. Where the task ``repeats``, "from" before a
    date goes with it, as "starting" does. With a named weekly repeat,
    another bare weekday stays in the task name unless a word like
    "starting" introduces it.
    """
    intents = _get_intents()
    due_date: date | None = None
    due_time: time | None = None
    due_time_end: time | None = None

    day_names = _weekday_numbers()
    month_names = _month_numbers()
    if "-" in text or "\u2013" in text:
        tokens = _day_range_tokens(tokens, month_names)

    yearly_prefix: _Token | None = None
    relative_date: date | None = None
    current_time = time(now.hour, now.minute)

    title_moments: set[int] = set()
    date_prefixes = intents["date_prefixes"]
    constraint_keywords = intents.get("constraint_keywords", [])
    if repeats:
        date_prefixes = date_prefixes | {"from"}
        constraint_keywords = [*constraint_keywords, "starting on", "starting from"]

    def _set_date(d: date, start: int, end: int, every: _Token | None = None) -> None:
        nonlocal due_date, yearly_prefix
        # Check for prefix word(s) before the date tokens
        prefix_start = start
        # Single-word prefixes: "due", "by", "on", "before". One that
        # already belongs to something else is left there: in "remind me
        # 3 days before friday" the "before" closes the reminder phrase.
        for ptok in tokens:
            if (
                ptok.end <= start
                and start - ptok.end <= 1
                and ptok.text in date_prefixes
                and tracker.is_free(ptok.start, ptok.end)
            ):
                prefix_start = ptok.start
                break
        # Multi-word constraint prefixes: "no later than", "prior to", etc.
        for phrase in constraint_keywords:
            phrase_words = phrase.split()
            phrase_len = len(phrase_words)
            for ti in range(len(tokens)):
                if tokens[ti].start >= start:
                    break
                if ti + phrase_len <= len(tokens):
                    candidate = " ".join(tokens[ti + j].text for j in range(phrase_len))
                    if (
                        candidate == phrase
                        and tokens[ti + phrase_len - 1].end <= start
                        and start - tokens[ti + phrase_len - 1].end <= 1
                    ):
                        prefix_start = min(prefix_start, tokens[ti].start)
                        break
        if tracker.is_free(prefix_start, end):
            tracker.unreserve_kind(EntityKind.DATE)
            due_date = d
            yearly_prefix = every
            tracker.reserve(EntitySpan(prefix_start, end, EntityKind.DATE, d.strftime("%b %d, %Y")))

    # Where the text names a day that does not exist ("feb 30"): it
    # stays in the name, and no date is made of a part of it.
    no_such_days: list[tuple[int, int]] = []
    # The Feb 28 that stands for Feb 29 in "every year on feb 29".
    short_leap_day: date | None = None

    def _set_month_day(found: _MonthDay, first: int, *, named: bool = True) -> None:
        nonlocal short_leap_day
        start, end = tokens[first].start, tokens[found.last].end
        # "every mar 15" repeats only if the date wins. The number in
        # "every march 15 minutes" already belongs to the estimate.
        every = None
        if (
            allow_yearly_prefix
            and named
            and first > 0
            and tokens[first - 1].text == "every"
            and found.year is None
            and tracker.is_free(tokens[first - 1].start, end)
        ):
            every = tokens[first - 1]
        d = found.next_date(today, every_year=every_year or every is not None)
        if d is None:
            no_such_days.append((start, end))
            return
        if d.day != found.day:
            short_leap_day = d
        _set_date(d, start, end, every)

    def _set_time(t: time, start: int, end: int, *, day: date | None = None) -> None:
        nonlocal due_time, relative_date
        if tracker.is_free(start, end):
            tracker.unreserve_kind(EntityKind.TIME)
            due_time = t
            relative_date = day
            tracker.reserve(
                EntitySpan(start, end, EntityKind.TIME, t.strftime("%I:%M %p").lstrip("0"))
            )

    def _set_relative_time(delay: timedelta, start: int, end: int) -> None:
        # Keep the day with the time. A later clock time can replace both,
        # and an explicit date still takes precedence.
        future = now + delay
        day = today + (future.date() - now.date())
        _set_time(time(future.hour, future.minute), start, end, day=day)

    # --- Event date: scheduling verb + "for" + date expression ---
    event_date: date | None = None
    scheduling_verbs = intents.get("scheduling_verbs", [])
    _single_sched = {v for v in scheduling_verbs if " " not in v}
    _multi_sched = [v for v in scheduling_verbs if " " in v]

    _has_sched_verb = any(
        tok.text in _single_sched and tracker.is_free(tok.start, tok.end) for tok in tokens
    )
    if not _has_sched_verb:
        for mv in _multi_sched:
            words = mv.split()
            for j in range(len(tokens) - len(words) + 1):
                phrase = " ".join(tokens[j + k].text for k in range(len(words)))
                if phrase == mv and tracker.is_free(
                    tokens[j].start, tokens[j + len(words) - 1].end
                ):
                    _has_sched_verb = True
                    break
            if _has_sched_verb:
                break

    if _has_sched_verb:
        for j, tok in enumerate(tokens):
            if tok.text != "for" or not tracker.is_free(tok.start, tok.end):
                continue
            if j + 1 >= len(tokens):
                continue
            next_tok = tokens[j + 1]
            resolved = intents["date_abbreviations"].get(next_tok.text, next_tok.text)
            ed: date | None = None
            ed_end = next_tok.end

            if resolved == "tomorrow":
                ed = today + timedelta(days=1)
            elif next_tok.text == "next" and j + 2 < len(tokens):
                target = tokens[j + 2]
                ed_end = target.end
                if target.text == "week":
                    ed = today + timedelta(days=7)
                elif target.text == "month":
                    ed = _add_months(today, 1)
                elif target.text in day_names:
                    ed = _resolve_next_day_name(target.text, today)
            elif next_tok.text in day_names:
                ed = _resolve_day_name(next_tok.text, today)
            else:
                found = _read_month_day(tokens, j + 1) or _read_numeric_date(tokens, j + 1)
                if found is not None:
                    ed = found.next_date(today)
                    ed_end = tokens[found.last].end

            if ed is not None:
                event_date = ed
                tracker.reserve(
                    EntitySpan(tok.start, ed_end, EntityKind.EVENT_DATE, ed.strftime("%b %d, %Y"))
                )
                break

    # --- Token-based date resolution ---
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if not tracker.is_free(tok.start, tok.end):
            i += 1
            continue

        # Resolve abbreviations for date words
        resolved = intents["date_abbreviations"].get(tok.text, tok.text)

        # "today", "tomorrow", "yesterday"
        if resolved == "today":
            _set_date(today, tok.start, tok.end)
        elif resolved == "tomorrow":
            _set_date(today + timedelta(days=1), tok.start, tok.end)
        elif resolved == "yesterday":
            _set_date(today - timedelta(days=1), tok.start, tok.end)

        # "day after tomorrow"
        elif (
            tok.text == "day"
            and i + 2 < len(tokens)
            and tokens[i + 1].text == "after"
            and tokens[i + 2].text == "tomorrow"
        ):
            _set_date(today + timedelta(days=2), tok.start, tokens[i + 2].end)
            i += 2

        # "next <day>", "next week", "next month"
        elif tok.text == "next" and i + 1 < len(tokens):
            next_tok = tokens[i + 1]
            if next_tok.text in day_names:
                _set_date(_resolve_next_day_name(next_tok.text, today), tok.start, next_tok.end)
                i += 1
            elif next_tok.text == "week":
                _set_date(today + timedelta(days=7), tok.start, next_tok.end)
                i += 1
            elif next_tok.text == "month":
                _set_date(_add_months(today, 1), tok.start, next_tok.end)
                i += 1

        # "this weekend"
        elif tok.text == "this" and i + 1 < len(tokens) and tokens[i + 1].text == "weekend":
            days_until_sat = (5 - today.weekday()) % 7
            if days_until_sat == 0:
                days_until_sat = 7
            _set_date(today + timedelta(days=days_until_sat), tok.start, tokens[i + 1].end)
            i += 1

        # "end of week", "end of the week"
        elif tok.text == "end" and i + 2 < len(tokens) and tokens[i + 1].text == "of":
            remaining_tokens = [t.text for t in tokens[i + 2 : i + 4]]
            if "week" in remaining_tokens:
                end_idx = i + 2
                if "the" in remaining_tokens:
                    end_idx = i + 3
                days_until_fri = (4 - today.weekday()) % 7
                if days_until_fri == 0:
                    days_until_fri = 7
                _set_date(today + timedelta(days=days_until_fri), tok.start, tokens[end_idx].end)
                i = end_idx
            elif "month" in remaining_tokens:
                end_idx = i + 2
                if "the" in remaining_tokens:
                    end_idx = i + 3
                next_month = _add_months(today.replace(day=1), 1)
                last_day = next_month - timedelta(days=1)
                _set_date(last_day, tok.start, tokens[end_idx].end)
                i = end_idx

        # "in N days/weeks/months" or "in a week/month" or "in a couple/few days"
        elif tok.text == "in" and i + 1 < len(tokens):
            next_tok = tokens[i + 1]

            # "in <fractional hour phrase>" → now + N minutes.
            # Covers "in half an hour", "in a quarter of an hour",
            # "in three quarters of an hour", etc. The shared
            # _fractional_hour_phrase helper is the single source of
            # truth for what counts as a fractional-hour idiom, so
            # the relative-time branch and the duration extractor
            # always agree.
            frac = _fractional_hour_phrase(tokens, i + 1)
            if frac is not None:
                minutes, end_idx = frac
                _set_relative_time(timedelta(minutes=minutes), tok.start, tokens[end_idx].end)
                i = end_idx + 1
                continue

            num = _token_to_number(next_tok.text)

            # "in a couple of days", "in a few days"
            couple_few = intents.get("couple_few", {})
            if next_tok.text == "a" and i + 2 < len(tokens):
                cf_tok = tokens[i + 2]
                if cf_tok.text in couple_few:
                    cf_num = couple_few[cf_tok.text]
                    # Check for "of" after couple/few
                    unit_idx = i + 3
                    if unit_idx < len(tokens) and tokens[unit_idx].text == "of":
                        unit_idx += 1
                    if unit_idx < len(tokens):
                        unit = tokens[unit_idx].text
                        if unit in ("day", "days"):
                            _set_date(
                                today + timedelta(days=cf_num), tok.start, tokens[unit_idx].end
                            )
                            i = unit_idx
                        elif unit in ("week", "weeks"):
                            _set_date(
                                today + timedelta(weeks=cf_num), tok.start, tokens[unit_idx].end
                            )
                            i = unit_idx
                    i += 1
                    continue

            if num is not None and i + 2 < len(tokens):
                unit_tok = tokens[i + 2]
                unit = unit_tok.text
                if unit in ("day", "days"):
                    _set_date(today + timedelta(days=num), tok.start, unit_tok.end)
                    i += 2
                elif unit in ("week", "weeks"):
                    _set_date(today + timedelta(weeks=num), tok.start, unit_tok.end)
                    i += 2
                elif unit in ("month", "months"):
                    _set_date(_add_months(today, num), tok.start, unit_tok.end)
                    i += 2
                elif unit in ("minute", "minutes"):
                    _set_relative_time(timedelta(minutes=num), tok.start, unit_tok.end)
                    i += 2
                elif unit in ("hour", "hours"):
                    _set_relative_time(timedelta(hours=num), tok.start, unit_tok.end)
                    i += 2

            # "in a week", "in a month"
            elif next_tok.text in ("a", "an") and i + 2 < len(tokens):
                unit = tokens[i + 2].text
                if unit in ("week",):
                    _set_date(today + timedelta(weeks=1), tok.start, tokens[i + 2].end)
                    i += 2
                elif unit in ("month",):
                    _set_date(_add_months(today, 1), tok.start, tokens[i + 2].end)
                    i += 2
                elif unit in ("hour",):
                    _set_relative_time(timedelta(hours=1), tok.start, tokens[i + 2].end)
                    i += 2

        # Nth weekday of month: "first Monday of April",
        # "last Friday of next month", "second Tuesday of this month".
        # Must precede the bare day-name branch or a standalone
        # "Monday" token would be consumed before this pattern fires.
        elif (
            (tok.text in intents["ordinal_words"] or tok.text == "last")
            and i + 3 < len(tokens)
            and tokens[i + 1].text in day_names
            and tokens[i + 2].text == "of"
        ):
            weekday_idx = day_names[tokens[i + 1].text]
            n = -1 if tok.text == "last" else intents["ordinal_words"][tok.text]
            # Month specifier: single-token month name, or
            # "next month" / "this month" / "the month".
            target_month: int | None = None
            target_year = today.year
            month_spec_end = i + 2
            spec_tok = tokens[i + 3]
            if spec_tok.text in month_names:
                target_month = month_names[spec_tok.text]
                month_spec_end = i + 3
            elif (
                i + 4 < len(tokens)
                and spec_tok.text in ("next", "this", "the")
                and tokens[i + 4].text == "month"
            ):
                if spec_tok.text == "next":
                    nm = _add_months(today.replace(day=1), 1)
                    target_month = nm.month
                    target_year = nm.year
                else:
                    target_month = today.month
                month_spec_end = i + 4

            if target_month is not None and (1 <= n <= 5 or n == -1):
                import calendar as _cal_mod

                # _n and _wd default args bind the loop variables at
                # definition time so the inner function is safe under
                # ruff's B023 (closure-over-loop-variable) check — the
                # parent while loop mutates `n` and `weekday_idx` each
                # iteration.
                def _resolve_nth_weekday(
                    y: int, m: int, _n: int = n, _wd: int = weekday_idx
                ) -> date:
                    fom = date(y, m, 1)
                    if _n == -1:
                        _, last_day_num = _cal_mod.monthrange(y, m)
                        last_d = date(y, m, last_day_num)
                        back = (last_d.weekday() - _wd) % 7
                        return last_d - timedelta(days=back)
                    off = (_wd - fom.weekday()) % 7
                    candidate = fom + timedelta(days=off + (_n - 1) * 7)
                    if candidate.month != m:
                        # Nth doesn't exist (e.g. "fifth Monday" in
                        # a 4-Monday month). Graceful fall back to
                        # the last occurrence so we always return
                        # something sensible instead of leaking
                        # the phrase to dateparser.
                        _, last_day_num = _cal_mod.monthrange(y, m)
                        last_d = date(y, m, last_day_num)
                        back = (last_d.weekday() - _wd) % 7
                        return last_d - timedelta(days=back)
                    return candidate

                resolved: date = _resolve_nth_weekday(target_year, target_month)

                # Push to next year if the resolved date is already past.
                # Only applies to bare month-name forms; "next/this/the
                # month" already picked their target month explicitly.
                if spec_tok.text in month_names and resolved < today:
                    target_year += 1
                    resolved = _resolve_nth_weekday(target_year, target_month)

                _set_date(resolved, tok.start, tokens[month_spec_end].end)
                # Always advance past the matched phrase so a non-
                # existent Nth (e.g. "fifth Monday" in a 4-Monday
                # month) doesn't fall through to the bare-weekday
                # branch and set a completely wrong date.
                i = month_spec_end

        # Day name (bare): "Friday", "Monday" etc.
        elif tok.text in day_names:
            # "every Monday and Thursday" repeats on Monday. Keep Thursday
            # in the name unless a word like "starting" gives it a role.
            # "on" alone gives none: "every Monday and on Thursday".
            lead = i - 1
            if lead >= 0 and tokens[lead].text == "on":
                lead -= 1
            if weekday_named and (lead < 0 or tokens[lead].text not in date_prefixes):
                title_moments.add(tok.start)
            else:
                _set_date(_resolve_day_name(tok.text, today), tok.start, tok.end)

        # "the 15th" / "the first" / "the fifteenth" / "the twenty first" or "... of <month>"
        elif tok.text == "the" and i + 1 < len(tokens):
            next2 = tokens[i + 2].text if i + 2 < len(tokens) else None
            day_num, ord_consumed = _ordinal_to_day(tokens[i + 1].text, next2)
            found = _read_month_day(tokens, i, spoken=False)
            if found is not None:
                _set_month_day(found, i)
                i = found.last
            elif day_num is not None:
                ord_end_idx = i + ord_consumed  # index of last ordinal token
                # Just "the 15th" / "the first" — this month or next
                try:
                    d = date(today.year, today.month, day_num)
                    if d <= today:
                        d = _add_months(d, 1)
                    _set_date(d, tok.start, tokens[ord_end_idx].end)
                except ValueError:
                    pass
                i = ord_end_idx

        # Month name + day: "March 20", "March 20 2027"
        elif tok.text in month_names:
            found = _read_month_day(tokens, i, spoken=False)
            if found is not None:
                _set_month_day(found, i)
                i = found.last

        i += 1

    # --- Phase 2: Time-of-day keywords ---
    tod = intents["time_of_day"]
    tod_phrases = intents["time_of_day_phrases"]
    time_block_words = intents.get("time_block_words", {})
    part_of_day_time_links: set[str] = intents["part_of_day_time_links"]
    range_words: set[str] = intents["range_words"]
    # A range closer does not open a clock expression for the AM/PM hint.
    time_introducers = part_of_day_time_links - range_words
    # What makes a clock time of the number after it: "at 8", "around 8".
    clock_introducers: set[str] = {"at", "by", "before", "after", "until", "till"} | intents[
        "approximation_prefixes"
    ]
    _today_implying_words = {"tonight"}
    # Meal words set the block but stay in the reminder (they're meaningful content).
    _meal_words = {"breakfast", "lunch", "dinner", "supper", "lunchtime"}
    # Single words that name a part of the day: "morning", "tonight".
    part_of_day_words = {
        word for word in time_block_words if " " not in word and word not in _meal_words
    }
    due_time_block: str | None = None
    # The text the time block was read from, and whether that text also
    # set a stand-in clock time (as "afternoon" does, but "late
    # afternoon" does not).
    block_span: tuple[int, int] | None = None
    block_set_time = False

    lead_ins: list[list[str]] = sorted(
        intents.get("part_of_day_lead_ins", []), key=len, reverse=True
    )
    # A word that names a moment also takes the prepositions a numeric
    # time takes: "by noon", "before lunch".
    moment_lead_ins: list[list[str]] = sorted(
        [*lead_ins, *intents.get("time_of_day_lead_ins", [])], key=len, reverse=True
    )

    def _token_free(idx: int) -> bool:
        return tracker.is_free(tokens[idx].start, tokens[idx].end)

    def _lead_in_length(idx: int, phrases: list[list[str]] = lead_ins) -> int:
        """Number of tokens of a lead-in ("in the", "at") ending at idx."""
        for words in phrases:
            first = idx - len(words) + 1
            if first < 0:
                continue
            if all(
                tokens[first + k].text == word and _token_free(first + k)
                for k, word in enumerate(words)
            ):
                return len(words)
        return 0

    def _is_clock_time(words: list[str]) -> bool:
        """Whether *words* are a clock time or a range of two and nothing
        else: "at 8", "8 pm", "around eight", "from 8 to 9", "8-9".

        A number alone is not one ("8 morning pages"), nor are two that
        do not run forward ("1 to 1 evening meeting").
        """
        introduced = words[0] in clock_introducers or words[0] in ("from", "between")
        closers = {"and"} if words[0] == "between" else range_words
        ends: list[list[str]] = [[]]
        for word in words[1:] if introduced else words:
            first, dash, last = word.replace("\u2013", "-").partition("-")
            if dash:
                ends[-1].append(first)
                ends.append([last])
            elif word in closers:
                ends.append([])
            else:
                ends[-1].append(word)
        marked = False
        hours: list[int] = []
        for end in ends:
            if len(end) > 1 and end[-1].rstrip(".") in ("am", "pm", "a.m", "p.m"):
                end.pop()
                marked = True
            if not end:
                return False
            clock = _parse_time_token(end[0])
            if clock is not None and len(end) == 1:
                marked = True
                hours.append(clock.hour)
                continue
            # "8", "eight", "eight thirty"
            numbers = [_token_to_number(word) for word in end]
            hour = numbers[0]
            if hour is None or not 1 <= hour <= 12 or None in numbers or len(numbers) > 2:
                return False
            hours.append(hour)
        return introduced or marked or (len(hours) == 2 and hours[0] < hours[1])

    def _nothing_named_before(stop: int) -> bool:
        """Whether no word of the name stands before the token at *stop*.

        A priority or tag already taken out is none, and neither is a
        clock time: "at 8 evening meeting".
        """
        words = [tokens[idx].text for idx in range(stop) if _token_free(idx)]
        return not words or _is_clock_time(words)

    def _separate_time_phrase(start: int, stop: int, prefixes: list[list[str]] = lead_ins) -> bool:
        """A scheduling phrase, rather than a name such as "morning coffee"."""
        if stop == len(tokens):
            return True

        prev = start - 1
        if prev >= 0 and tokens[prev].text in intents.get("part_of_day_modifiers", {}):
            prev -= 1
        if _nothing_named_before(prev + 1):
            return True
        if tokens[prev].text in intents.get("part_of_day_today_words", set()):
            return True
        if _lead_in_length(prev, prefixes):
            return True
        span = tracker.span_at(tokens[prev].start)
        if span is not None and span.kind is EntityKind.DATE:
            return True

        following = tokens[stop]
        # Inside the text, "tonight" dates the task unless it is part
        # of a name, as in "watch Tonight Show".
        if stop == start + 1 and tokens[start].text in intents["night_words"]:
            return following.text not in intents["night_word_names"]

        span = tracker.span_at(following.start)
        if span is not None and span.kind in (
            EntityKind.DATE,
            EntityKind.PRIORITY,
            EntityKind.TAG,
            EntityKind.RECURRENCE,
            EntityKind.ADVANCE_REMINDER,
        ):
            return True
        # Edge priorities such as "urgent" are only reserved after dates.
        # Do not use words such as "routine", which can be part of a title.
        if (
            stop + 1 == len(tokens)
            and intents["priority_position"].get(following.text.rstrip("!?")) == "edge"
        ):
            return True

        gap = text[tokens[stop - 1].end : following.start]
        if any(mark in gap for mark in _CLAUSE_PUNCTUATION):
            return True

        if _parse_time_token(following.text) is not None:
            return True
        first, dash, last = following.text.replace("\u2013", "-").partition("-")
        if dash and all(
            word.isdecimal() or _parse_time_token(word) is not None for word in (first, last)
        ):
            return True
        if stop + 1 < len(tokens) and following.text in part_of_day_time_links:
            word = tokens[stop + 1].text
            return (
                word in tod
                or _parse_time_token(word) is not None
                or _token_to_number(word) is not None
            )
        if (
            stop + 1 < len(tokens)
            and _token_to_number(following.text) is not None
            and tokens[stop + 1].text in range_words
        ):
            return True
        # Another part of day after a lead-in: "morning in the evening".
        for words in lead_ins:
            after = stop + len(words)
            if (
                after < len(tokens)
                and [tok.text for tok in tokens[stop:after]] == words
                and tokens[after].text in part_of_day_words
            ):
                return True
        return False

    # Multi-word time_of_day phrases first ("this morning", "this afternoon", etc.)
    for window_size in (3, 2):
        for j in range(len(tokens) - window_size + 1):
            phrase_tokens = tokens[j : j + window_size]
            start = phrase_tokens[0].start
            end = phrase_tokens[-1].end
            if not tracker.is_free(start, end):
                continue
            phrase = " ".join(t.text for t in phrase_tokens)
            if phrase in tod_phrases and _separate_time_phrase(j, j + window_size, moment_lead_ins):
                # A lead-in directly before the phrase goes with it: "by
                # end of day".
                lead_in = _lead_in_length(j - 1, moment_lead_ins) if j > 0 else 0
                start = tokens[j - lead_in].start
                _set_time(tod_phrases[phrase], start, end)
                # Derive time_block from tod_phrase (e.g., "this afternoon" → "afternoon")
                if due_time_block is None:
                    last_word = phrase_tokens[-1].text
                    if last_word in time_block_words:
                        due_time_block = time_block_words[last_word]
                        block_span = (start, end)
                        block_set_time = True
            # Multi-word time block phrases ("late afternoon", "early morning", "first thing")
            if (
                phrase in time_block_words
                and due_time_block is None
                and _separate_time_phrase(j, j + window_size)
            ):
                due_time_block = time_block_words[phrase]
                if due_time_block is None:
                    continue
                if not tracker.is_free(start, end):
                    continue  # Already reserved by tod_phrases above — that's fine
                tracker.reserve(
                    EntitySpan(
                        start, end, EntityKind.TIME_BLOCK, due_time_block.replace("_", " ").title()
                    )
                )
                block_span = (start, end)
                block_set_time = False

    # Track whether Phase 2 skipped "morning"/"evening" for AM/PM context in Phase 3
    _skipped_tod_context: str | None = None

    for j, tok in enumerate(tokens):
        if not tracker.is_free(tok.start, tok.end):
            continue
        if (tok.text in tod or tok.text in part_of_day_words) and not _separate_time_phrase(
            j, j + 1, moment_lead_ins
        ):
            title_moments.add(tok.start)
            continue
        # A word followed by a time-introducing word + potential time
        # ("morning at 9", "tonight at 9") only says whether that time is
        # AM or PM.
        if (
            (tok.text in tod or tok.text in part_of_day_words)
            and j + 2 < len(tokens)
            and tokens[j + 1].text in time_introducers
        ):
            _skipped_tod_context = tok.text
            continue
        if tok.text in tod:
            # Don't override a time already set by Phase 1 relative expressions
            if due_time is not None:
                continue
            # A lead-in directly before the word goes with it: "at noon",
            # "by noon", "before lunch".
            lead_in = _lead_in_length(j - 1, moment_lead_ins) if j > 0 else 0
            word_start = tokens[j - lead_in].start
            _set_time(tod[tok.text], word_start, tok.end)
            # Set time_block from single-word matches (morning, evening, tonight, etc.)
            if tok.text in time_block_words and due_time_block is None:
                due_time_block = time_block_words[tok.text]
                block_span = (word_start, tok.end)
                block_set_time = True

    # --- Phase 2b: Time block words (morning, tonight, night, breakfast, dinner, etc.) ---
    # Explicit time words (night, evening) take precedence over meal words (dinner, lunch).
    if due_time_block is None:
        _meal_fallback: str | None = None
        for window_size in (2, 1):
            for j in range(len(tokens) - window_size + 1):
                phrase_tokens = tokens[j : j + window_size]
                start = phrase_tokens[0].start
                end = phrase_tokens[-1].end
                if not tracker.is_free(start, end):
                    continue
                phrase = (
                    " ".join(t.text for t in phrase_tokens) if window_size > 1 else tokens[j].text
                )
                if phrase in time_block_words and (
                    phrase in _meal_words or _separate_time_phrase(j, j + window_size)
                ):
                    block = time_block_words[phrase]
                    if phrase in _meal_words:
                        if _meal_fallback is None:
                            _meal_fallback = block
                    else:
                        # Explicit time word — use it and reserve span
                        due_time_block = block
                        tracker.reserve(
                            EntitySpan(
                                start,
                                end,
                                EntityKind.TIME_BLOCK,
                                block.replace("_", " ").title(),
                            )
                        )
                        block_span = (start, end)
                        block_set_time = False
                        break
            if due_time_block is not None:
                break
        # Fall back to meal-derived block if no explicit time word found
        if due_time_block is None and _meal_fallback is not None:
            due_time_block = _meal_fallback

    # --- Phase 2c: words around the part-of-day phrase ---
    # "this late afternoon", "early this afternoon", "late tonight",
    # "early tomorrow morning", "in the late evening", "late at night".
    # Reading leftwards from the phrase: at most one of a today word, a
    # lead-in or an already-recognized date, and then a modifier.
    if due_time_block is not None and block_span is not None:
        modifiers: dict[str, str] = intents.get("part_of_day_modifiers", {})
        today_words: set[str] = intents.get("part_of_day_today_words", set())
        valid_blocks = set(time_block_words.values())
        phrase_start, phrase_end = block_span

        i = next(idx for idx, tok in enumerate(tokens) if tok.start >= phrase_start) - 1
        consumed_start = phrase_start
        # "tonight" is today by itself.
        pins_today = any(
            tok.text in _today_implying_words
            for tok in tokens
            if phrase_start <= tok.start < phrase_end
        )
        date_between = False
        if i >= 0 and tokens[i].text in today_words and _token_free(i):
            pins_today = True
            consumed_start = tokens[i].start
            i -= 1
        elif i >= 0 and (lead_in := _lead_in_length(i)):
            i -= lead_in
            consumed_start = tokens[i + 1].start
        elif i >= 0 and not _token_free(i):
            between = tracker.span_at(tokens[i].start)
            if between is not None and between.kind is EntityKind.DATE:
                while i >= 0 and tokens[i].start >= between.start:
                    i -= 1
                date_between = True
            else:
                i = -1

        narrowed = due_time_block
        modifier: _Token | None = None
        if i >= 0 and _token_free(i) and tokens[i].text in modifiers:
            prefix = modifiers[tokens[i].text]
            if not prefix:
                modifier = tokens[i]
            elif f"{prefix}_{due_time_block}" in valid_blocks:
                narrowed = f"{prefix}_{due_time_block}"
                modifier = tokens[i]

        if pins_today or modifier is not None or consumed_start != phrase_start:
            tracker.release(phrase_start, phrase_end)
            if narrowed != due_time_block and block_set_time:
                # The stand-in time belongs to the whole block ("afternoon"
                # is 14:00); a narrowed block has none, as with "late
                # afternoon" said directly.
                due_time = None
                block_set_time = False
            due_time_block = narrowed
            title = due_time_block.replace("_", " ").title()
            if block_set_time and due_time is not None:
                kind = EntityKind.TIME
                display = due_time.strftime("%I:%M %p").lstrip("0")
            else:
                kind = EntityKind.TIME_BLOCK
                display = title
            if modifier is not None and not date_between:
                consumed_start = modifier.start
            tracker.reserve(EntitySpan(consumed_start, phrase_end, kind, display))
            if modifier is not None and date_between:
                tracker.reserve(
                    EntitySpan(
                        modifier.start,
                        modifier.end,
                        EntityKind.TIME_BLOCK
                        if kind is EntityKind.TIME_BLOCK
                        else EntityKind.FILLER,
                        title if kind is EntityKind.TIME_BLOCK else modifier.text,
                    )
                )
            if pins_today and due_date is None:
                due_date = today

    # --- Phase 2d: what the block implies for the rest of the text ---
    if due_time_block is not None:
        # A second part-of-day word repeats the block already read:
        # "first thing in the morning", "first thing tomorrow morning".
        for j, tok in enumerate(tokens):
            if tok.text in part_of_day_words and _token_free(j) and _separate_time_phrase(j, j + 1):
                lead_in = _lead_in_length(j - 1) if j > 0 else 0
                tracker.reserve(
                    EntitySpan(
                        tokens[j - lead_in].start,
                        tok.end,
                        EntityKind.TIME_BLOCK,
                        due_time_block.replace("_", " ").title(),
                    )
                )
        # The block says whether a bare clock time is AM or PM, wherever
        # the time stands: "at 7 this evening". Late night is the small
        # hours.
        if _skipped_tod_context is None:
            if due_time_block.endswith("morning") or due_time_block == "late_night":
                _skipped_tod_context = "morning"
            elif due_time_block.endswith(("afternoon", "evening", "night")):
                _skipped_tod_context = "evening"

    # Whether the text places its time at night: "tonight", or "night"
    # after a day ("tomorrow night", "friday night", "at night").
    night_named = any(
        (
            tok.text in intents["night_words"]
            or (
                tok.text == "night"
                and idx > 0
                and (
                    tokens[idx - 1].text in day_names
                    or tokens[idx - 1].text in intents["night_after"]
                )
            )
        )
        and _separate_time_phrase(idx, idx + 1)
        for idx, tok in enumerate(tokens)
    )

    # --- Time ranges (between X and Y, from X to Y, X-Y) ---
    _range_closers_between = {"and"}
    _range_closers_from = range_words
    _ampm_tokens = {"am", "pm", "a.m.", "p.m.", "a", "p"}
    number_words = intents["number_words"]

    def _range_hour(idx: int) -> tuple[int | None, int | None, int]:
        """Parse a simple time value for a range endpoint. No AM/PM application.

        Returns (hour, minute, last_consumed_idx) or (None, None, idx - 1).
        """
        if idx >= len(tokens):
            return None, None, idx - 1
        t = tokens[idx]
        h: int | None = None
        if t.text.isdecimal():
            h = int(t.text)
        else:
            h = number_words.get(t.text)
        # Colon form: "3:30", "10:15"
        if h is None and ":" in t.text:
            parts = t.text.split(":")
            if len(parts) == 2 and parts[0].isdecimal() and _is_minutes(parts[1]):
                hh, mm = int(parts[0]), int(parts[1])
                if 0 <= hh <= 23 and 0 <= mm <= 59:
                    return hh, mm, idx
            return None, None, idx - 1
        if h is None or not (1 <= h <= 12):
            return None, None, idx - 1
        # Check for minute word after hour — don't consume connectors or am/pm
        _no_consume = _range_closers_between | _range_closers_from | _ampm_tokens
        if idx + 1 < len(tokens) and tokens[idx + 1].text not in _no_consume:
            mv = _token_to_number(tokens[idx + 1].text)
            if mv is not None and 0 <= mv <= 59:
                return h, mv, idx + 1
        return h, 0, idx

    def _apply_range_ampm(hour: int, ampm: str | None) -> int:
        """Apply AM/PM to a raw hour, falling back to skipped time-of-day context."""
        effective = ampm
        if effective is None and _skipped_tod_context is not None:
            if _skipped_tod_context in ("morning", "dawn", "sunrise"):
                effective = "am"
            elif _skipped_tod_context in ("evening", "night", "tonight", "dusk", "sunset"):
                effective = "pm"
        if effective == "pm" and hour < 12:
            return hour + 12
        if effective == "am" and hour == 12:
            return 0
        if effective == "am":
            return hour
        # No context — assume PM for ambiguous small numbers
        if ampm is None and effective is None and 1 <= hour <= 6:
            return hour + 12
        return hour

    def _adjust_range_pair(sh: int, eh: int, ampm: str | None) -> tuple[int, int]:
        """Apply AM/PM to both hours, correcting for noon-crossing ranges."""
        sh_adj = _apply_range_ampm(sh, ampm)
        eh_adj = _apply_range_ampm(eh, ampm)
        # "from 10 to 2 pm" — 10 PM > 2 PM, so start must be AM
        if sh_adj > eh_adj and ampm is not None:
            if ampm == "pm" and sh_adj >= 12:
                sh_adj -= 12
            elif ampm == "am" and sh_adj < 12:
                sh_adj += 12
        return sh_adj, eh_adj

    _ampm_suffixes = (("a.m.", "am"), ("p.m.", "pm"), ("am", "am"), ("pm", "pm"))

    def _clock_text(text: str) -> tuple[int, int, str | None] | None:
        """Read one end of a range written as a single word: "2", "4pm",
        "9:30", "9:30am", "14:00". Returns (hour as written, minute,
        am/pm or None).
        """
        ampm: str | None = None
        for suffix, half in _ampm_suffixes:
            if text.endswith(suffix) and len(text) > len(suffix):
                ampm = half
                text = text[: -len(suffix)]
                break
        hour_text, colon, minute_text = text.partition(":")
        if not hour_text.isdecimal() or (colon and not _is_minutes(minute_text)):
            return None
        hour, minute = int(hour_text), int(minute_text) if colon else 0
        if minute > 59:
            return None
        # A 24-hour time needs the colon and no am/pm: "14:00".
        if colon and ampm is None:
            return (hour, minute, None) if hour <= 23 else None
        return (hour, minute, ampm) if 1 <= hour <= 12 else None

    def _range_end(idx: int) -> tuple[int, int, str | None, int] | None:
        """Read one end of a range at a token index, with its own am/pm
        when it has one: "3", "six thirty", "9am", "9:30 am".

        Returns (hour as written, minute, am/pm or None, last index
        consumed). A named moment ("noon", "midnight") is returned as
        its 24-hour time, marked exact in place of am/pm.
        """
        if idx >= len(tokens):
            return None
        moment = current_time if tokens[idx].text == "now" else tod.get(tokens[idx].text)
        if moment is not None:
            # "now", "noon", "midnight": a time that needs no am/pm.
            return moment.hour, moment.minute, _EXACT, idx
        attached = _clock_text(tokens[idx].text)
        if attached is not None and attached[2] is not None:
            return attached[0], attached[1], attached[2], idx
        hour, minute, last = _range_hour(idx)
        if hour is None or minute is None:
            return None
        ampm, ampm_end = _check_ampm_at(tokens, last + 1)
        return hour, minute, ampm, ampm_end if ampm else last

    def _resolve_range(
        sh: int, s_ampm: str | None, eh: int, e_ampm: str | None, sm: int = 0, em: int = 0
    ) -> tuple[int, int]:
        """Turn the hours of a range, as written, into 24-hour hours.

        An end without am/pm takes it from the other end, adjusted so
        that the range runs forward: "10 to 2pm" is 10 AM to 2 PM, and
        "11am to 1" is 11 AM to 1 PM. The minutes matter only to a
        range placed at night.
        """
        if _EXACT in (s_ampm, e_ampm):
            return _resolve_around_a_moment(sh, s_ampm, eh, e_ampm)
        if night_named and (s_ampm is None or e_ampm is None):
            return _resolve_at_night(sh, s_ampm, eh, e_ampm, sm, em)
        if s_ampm is not None and e_ampm is not None:
            return _apply_range_ampm(sh, s_ampm), _apply_range_ampm(eh, e_ampm)
        if s_ampm is None:
            return _adjust_range_pair(sh, eh, e_ampm)
        start = _apply_range_ampm(sh, s_ampm)
        end = _apply_range_ampm(eh, s_ampm)
        if end <= start:
            end = _apply_range_ampm(eh, "pm" if s_ampm == "am" else "am")
        return start, end

    def _resolve_at_night(
        sh: int, s_ampm: str | None, eh: int, e_ampm: str | None, sm: int, em: int
    ) -> tuple[int, int]:
        """Hours of a range the text places at night ("tonight 11 to 1").

        A bare start follows the rule for a single time at night: five
        to eleven are the evening, twelve is midnight, one to four are
        the small hours. A bare end after an evening start is its first
        reading after the start, past midnight if need be: "11 to 1"
        ends at 1 AM, "9 to 11" at 11 PM. After a start in the small
        hours the end is in the morning as well.
        """

        def at_night(hour: int) -> int:
            if hour > 12:
                return hour
            if hour == 12:
                return 0
            return hour if hour <= 4 else hour + 12

        start = _apply_range_ampm(sh, s_ampm) if s_ampm is not None else at_night(sh)
        if e_ampm is not None:
            return start, _apply_range_ampm(eh, e_ampm)
        if eh > 12:
            return start, eh
        if start < _SMALL_HOURS_END.hour:
            return start, eh % 12
        start_minute = start * 60 + sm
        end = min(
            (eh % 12, eh % 12 + 12),
            key=lambda hour: (hour * 60 + em - start_minute) % (24 * 60) or 24 * 60,
        )
        return start, end

    def _resolve_around_a_moment(
        sh: int, s_ampm: str | None, eh: int, e_ampm: str | None
    ) -> tuple[int, int]:
        """Hours of a range with a named moment at one end or both.

        The moment is exact. An end written with am/pm is kept. A bare
        hour at the other end is the reading nearest the moment that
        runs forward: "10 to noon" starts at 10 AM, "8 to midnight" at
        8 PM, "noon to 2" ends at 2 PM.
        """

        def readings(hour: int) -> list[int]:
            return [hour] if hour > 12 else sorted({hour % 12, hour % 12 + 12})

        start = sh if s_ampm == _EXACT else None
        end = eh if e_ampm == _EXACT else None
        if start is None and s_ampm is not None:
            start = _apply_range_ampm(sh, s_ampm)
        if end is None and e_ampm is not None:
            end = _apply_range_ampm(eh, e_ampm)
        if start is None:
            assert end is not None
            # Midnight ends the day it closes.
            before = [hour for hour in readings(sh) if hour < (end or 24)]
            start = max(before) if before else sh
        if end is None:
            after = [hour for hour in readings(eh) if hour > start]
            end = min(after) if after else eh
        return start, end

    counting_words: set[str] = intents["counting_words"]

    def _bare_pair_is_a_time_range(idx: int, start: time, end: time) -> bool:
        """Whether two numbers written without am/pm or a colon, starting
        at token idx, are a time range.

        They are not when the range would run backwards ("score 2-1"),
        or when they follow a word for something that is counted
        ("chapters 3-5"). A range placed at night may run past midnight
        from an evening start ("tonight 11 to 1").
        """
        past_midnight = night_named and start.hour >= 12
        if end <= start and not past_midnight:
            return False
        return not (idx > 0 and tokens[idx - 1].text in counting_words)

    def _with_lead_in(idx: int) -> int:
        """Character offset a range starting at token idx begins at,
        taking in an "at" directly before it."""
        if idx > 0 and tokens[idx - 1].text == "at" and _token_free(idx - 1):
            return tokens[idx - 1].start
        return tokens[idx].start

    def _only_times_in(start: int, end: int) -> bool:
        """Whether nothing but times is reserved in [start, end). A
        named moment is read as a time before ranges are looked for; a
        range takes it over."""
        return all(
            span.kind is EntityKind.TIME
            for span in tracker.spans
            if span.start < end and span.end > start
        )

    def _set_time_range(
        t_start: time, t_end: time, first: int, last: int, *, opener: bool = False
    ) -> None:
        nonlocal due_time, due_time_end, relative_date
        span_start = tokens[first - 1].start if opener else _with_lead_in(first)
        span_end = tokens[last].end
        if _only_times_in(span_start, span_end):
            tracker.unreserve_kind(EntityKind.TIME)
            due_time = t_start
            due_time_end = t_end
            # "now" fixes one end of the range to today. A range ending
            # now may have begun yesterday.
            relative_date = None
            if tokens[first].text == "now":
                relative_date = today
            elif tokens[last].text == "now":
                relative_date = today if t_start <= t_end else today - timedelta(days=1)
            d_s = t_start.strftime("%I:%M %p").lstrip("0")
            d_e = t_end.strftime("%I:%M %p").lstrip("0")
            tracker.reserve(EntitySpan(span_start, span_end, EntityKind.TIME, f"{d_s}\u2013{d_e}"))

    for j, tok in enumerate(tokens):
        if due_time_end is not None:
            break  # Already found a range
        if not _only_times_in(tok.start, tok.end):
            continue

        # Opener patterns: "between X and Y [am/pm]", "from X to/through/till Y [am/pm]"
        if tok.text in ("between", "from"):
            closers = _range_closers_between if tok.text == "between" else _range_closers_from
            first = _range_end(j + 1)
            if first is None:
                continue
            sh, sm, s_ampm, se = first
            ci = se + 1
            if ci >= len(tokens) or tokens[ci].text not in closers:
                continue
            second = _range_end(ci + 1)
            if second is None:
                continue
            eh, em, e_ampm, ee = second
            sh_adj, eh_adj = _resolve_range(sh, s_ampm, eh, e_ampm, sm, em)
            _set_time_range(time(sh_adj, sm), time(eh_adj, em), j + 1, ee, opener=True)
            continue

        # Dash pattern in one word: "2-4" [am/pm], "2-4pm", "9am-10am",
        # "9:30-10:15", "14:00-15:00". An en dash is read as a hyphen.
        dashed = tok.text.replace("\u2013", "-")
        if "-" in dashed:
            parts = dashed.split("-")
            first_text = _clock_text(parts[0]) if len(parts) == 2 else None
            second_text = _clock_text(parts[1]) if len(parts) == 2 else None
            if first_text is not None and second_text is not None:
                sh, sm, s_ampm = first_text
                eh, em, e_ampm = second_text
                last = j
                if e_ampm is None:
                    e_ampm, ampm_end = _check_ampm_at(tokens, j + 1)
                    if e_ampm:
                        last = ampm_end
                sh_adj, eh_adj = _resolve_range(sh, s_ampm, eh, e_ampm, sm, em)
                t_start, t_end = time(sh_adj, sm), time(eh_adj, em)
                bare = s_ampm is None and e_ampm is None and ":" not in dashed
                # Leave "3-5 March" for the day-first date pass below.
                if (
                    bare
                    and j + 1 < len(tokens)
                    and tokens[j + 1].text in month_names
                    and _token_free(j + 1)
                ):
                    continue
                if bare and not _bare_pair_is_a_time_range(j, t_start, t_end):
                    continue
                _set_time_range(t_start, t_end, j, last)
                continue

        # Bare connector: "3 to 5", "six till eight pm", "9am to 10am"
        first = _range_end(j)
        if first is not None and first[3] + 1 < len(tokens):
            sh, sm, s_ampm, se = first
            ci = se + 1
            if tokens[ci].text in _range_closers_from:
                second = _range_end(ci + 1)
                if second is not None:
                    eh, em, e_ampm, ee = second
                    sh_adj, eh_adj = _resolve_range(sh, s_ampm, eh, e_ampm, sm, em)
                    t_start, t_end = time(sh_adj, sm), time(eh_adj, em)
                    bare = (
                        s_ampm is None
                        and e_ampm is None
                        and ":" not in tok.text
                        and ":" not in tokens[ci + 1].text
                    )
                    if bare and not _bare_pair_is_a_time_range(j, t_start, t_end):
                        continue
                    _set_time_range(t_start, t_end, j, ee)
                    continue

    # --- "now" / "right now" (after ranges so "from now to X" works) ---
    if due_time is None and due_time_end is None:
        for j, tok in enumerate(tokens):
            if not tracker.is_free(tok.start, tok.end):
                continue
            if tok.text == "now":
                end = tok.end
            elif (
                tok.text == "right"
                and j + 1 < len(tokens)
                and tokens[j + 1].text == "now"
                and tracker.is_free(tokens[j + 1].start, tokens[j + 1].end)
            ):
                end = tokens[j + 1].end
            else:
                continue
            _set_time(current_time, tok.start, end)
            if due_date is None:
                due_date = today
            break

    def _day_part_hint() -> str | None:
        """ "am" or "pm" from a word naming a part of the day, if any."""
        if _skipped_tod_context in ("morning", "dawn", "sunrise"):
            return "am"
        if _skipped_tod_context in ("evening", "night", "tonight", "dusk", "sunset"):
            return "pm"
        return None

    def _clock_token(text: str) -> time | None:
        """Read one word as a clock time, giving a time written with a
        colon and no am/pm the half of the day a bare hour gets.

        "at 8:30" follows the rule for "at 8": the part of the day named
        elsewhere decides ("tonight at 8:30"), and without one an hour
        from 1 to 6 is the afternoon. A leading zero or an hour past 12
        is a 24-hour time and is kept as written.
        """
        parsed = _parse_time_token(text)
        if parsed is None or ":" not in text:
            return parsed
        hour_text = text.partition(":")[0]
        if hour_text.startswith("0") or not 1 <= parsed.hour <= 12 or text.endswith("m"):
            return parsed
        hint = _day_part_hint()
        hour = parsed.hour
        if night_named and (hour == 12 or hour <= 4):
            # At night, twelve is midnight and one to four are the small hours.
            hour = 0 if hour == 12 else hour
        elif hint == "pm":
            hour = hour + 12 if hour < 12 else hour
        elif hint == "am":
            hour = 0 if hour == 12 else hour
        elif hour <= 6:
            hour += 12
        return parsed.replace(hour=hour)

    # --- Explicit time patterns (at 3pm, by 5:00, after 10am, etc.) ---
    for j, tok in enumerate(tokens):
        if not tracker.is_free(tok.start, tok.end):
            continue

        # "at/by/before/around/about <time>" with prefix
        if tok.text in clock_introducers and j + 1 < len(tokens):
            time_tok = tokens[j + 1]
            # "at 5:30 pm" is read below, with its am/pm.
            followed_by_am_pm = j + 2 < len(tokens) and tokens[j + 2].text in (
                "am",
                "pm",
                "a.m.",
                "p.m.",
            )
            t = None if followed_by_am_pm else _clock_token(time_tok.text)
            if t is not None:
                _set_time(t, tok.start, time_tok.end)
                continue
            # "at 10 am" — three tokens with prefix
            if j + 2 < len(tokens) and time_tok.text.isdecimal():
                combined = time_tok.text + tokens[j + 2].text
                t = _parse_time_token(combined)
                if t is not None:
                    _set_time(t, tok.start, tokens[j + 2].end)
                    continue
            # "at 5:30 pm" — three tokens with colon
            if j + 2 < len(tokens) and ":" in time_tok.text:
                combined = time_tok.text + tokens[j + 2].text
                t = _parse_time_token(combined)
                if t is not None:
                    _set_time(t, tok.start, tokens[j + 2].end)
                    continue
            # Spelled-out time: "at two thirty", "at half past three", "at eight"
            # Pass AM/PM context from a skipped time_of_day word ("morning" → am)
            spoken_t, spoken_end = _parse_spoken_time(
                tokens, j + 1, ampm_hint=_day_part_hint(), night=night_named
            )
            if spoken_t is not None and tracker.is_free(tok.start, tokens[spoken_end].end):
                _set_time(spoken_t, tok.start, tokens[spoken_end].end)
                continue

        # Standalone spelled-out time without prefix: "six thirty pm", "nine a m"
        # Only match if the word is a number word in the 1-12 range
        if due_time is None:
            intents_num = _get_intents()["number_words"]
            if tok.text in intents_num and 1 <= intents_num[tok.text] <= 12:
                spoken_t, spoken_end = _parse_spoken_time(tokens, j, night=night_named)
                if spoken_t is not None and tracker.is_free(tok.start, tokens[spoken_end].end):
                    # Only claim if followed by am/pm or a minute word — avoid false positives
                    # on bare number words in the middle of reminder text
                    consumed_count = spoken_end - j + 1
                    if consumed_count >= 2:  # Must have consumed at least hour + something
                        _set_time(spoken_t, tok.start, tokens[spoken_end].end)
                        continue

        # Two-token time: "10 am", "3 pm", "5:30 pm" (no prefix)
        if j + 1 < len(tokens) and (tok.text.isdecimal() or ":" in tok.text):
            next_tok = tokens[j + 1]
            if next_tok.text in ("am", "pm", "a.m.", "p.m."):
                suffix = "am" if "a" in next_tok.text else "pm"
                combined = tok.text + suffix
                t = _parse_time_token(combined)
                if t is not None and tracker.is_free(tok.start, next_tok.end):
                    _set_time(t, tok.start, next_tok.end)
                    continue

        # Bare single-token time: "3pm", "10:30am", "14:00". Two numbers
        # with a colon directly after a word for something counted are
        # that thing's numbers: "verse 3:16".
        t = _clock_token(tok.text)
        after_counting_word = (
            ":" in tok.text
            and not tok.text.endswith("m")
            and j > 0
            and tokens[j - 1].text in counting_words
        )
        if t is not None and not after_counting_word:
            _set_time(t, tok.start, tok.end)

    # --- A day and a month in the other orders ---
    # "15 mar", "3/15", "march five". Only where nothing else gave a
    # date: in "friday, ratio 1/2" the numbers are no date.
    if due_date is None:
        i = 0
        while i < len(tokens):
            # Two bare numbers with a hyphen are a date only after a
            # word that says so: "due 10-15", not "read pages 10-15".
            after_date_word = i > 0 and tokens[i - 1].text in date_prefixes
            named_date = _read_month_day(tokens, i)
            found = named_date or _read_numeric_date(tokens, i, hyphen=after_date_word)
            if found is not None and tracker.is_free(tokens[i].start, tokens[found.last].end):
                # "from 28 feb": the word before it goes with the date.
                joined = (
                    i > 0
                    and tokens[i - 1].text in intents["day_first_lead_ins"]
                    and tracker.is_free(tokens[i - 1].start, tokens[i - 1].end)
                )
                _set_month_day(
                    found, i - 1 if joined else i, named=named_date is not None and not joined
                )
                i = found.last
            i += 1

    # --- dateparser fallback for anything we didn't catch ---
    if due_date is None:
        try:
            from dateparser.search import search_dates

            settings = {
                "RELATIVE_BASE": _datetime(today.year, today.month, today.day),
                "PREFER_DATES_FROM": "future",
                "STRICT_PARSING": False,
            }
            readable = _date_search_text(text, tokens)
            results = search_dates(readable, languages=["en"], settings=settings)
            # Two numbers with a colon were for the steps above to read
            # as a clock time. One they left is not a time ("ratio 3:1",
            # "verse 3:16"), and is not to be read as one here.
            unread_colon_pairs = {
                tok.text
                for tok in tokens
                if tok.text.replace(":", "", 1).isdecimal()
                and ":" in tok.text
                and tracker.is_free(tok.start, tok.end)
            }
            # A second length ("for 2 hours and run for 30 minutes") and
            # a distance ("for 400m") are in the name, and are no time.
            lengths = [
                (tok.start, tokens[length.last].end)
                for i, tok in enumerate(tokens)
                if (length := _read_led_length(tokens, i, tracker)) is not None
            ]
            if results:
                for hit in results:
                    matched_text, dt = hit[0], hit[1]
                    # "10 minutes before" says before what in the words
                    # after it, and is no time by itself.
                    if matched_text.lower().split()[-1:] == ["before"]:
                        continue
                    search_start = 0
                    while True:
                        pos = readable.lower().find(matched_text.lower(), search_start)
                        if pos == -1:
                            break
                        end_pos = pos + len(matched_text)
                        # Keep a weekday or time word already left in the
                        # name out of the fallback date search too.
                        if any(pos <= start < end_pos for start in title_moments):
                            search_start = pos + 1
                            continue
                        # Nor make a date of a part of one that does not
                        # exist: of "feb 30" it reads the month alone.
                        if any(
                            pos < end and start < end_pos for start, end in no_such_days + lengths
                        ):
                            search_start = pos + 1
                            continue
                        prefix_start = pos
                        for ptok in tokens:
                            if (
                                ptok.end <= pos
                                and pos - ptok.end <= 1
                                and ptok.text in date_prefixes
                            ):
                                prefix_start = ptok.start
                                break
                        # Two bare numbers with a hyphen are a date only
                        # after a word that says so: "due 10-15", not
                        # "read pages 10-15".
                        month_text, hyphen, day_text = matched_text.strip().partition("-")
                        if (
                            hyphen
                            and month_text.isdecimal()
                            and day_text.isdecimal()
                            and prefix_start == pos
                        ):
                            break
                        # Bare numbers name a date only after a word
                        # that says so: "pick two three items" is not
                        # February 3.
                        matched_words = matched_text.lower().split()
                        if (
                            matched_words
                            and prefix_start == pos
                            and all(
                                word.isdecimal() or word in number_words for word in matched_words
                            )
                        ):
                            break
                        if tracker.is_free(prefix_start, end_pos):
                            has_date = dt.date() != today or matched_text.lower() in ("today",)
                            has_time = (dt.hour != 0 or dt.minute != 0) and not any(
                                word in unread_colon_pairs for word in matched_text.lower().split()
                            )
                            if has_date:
                                tracker.unreserve_kind(EntityKind.DATE)
                                due_date = dt.date()
                                tracker.reserve(
                                    EntitySpan(
                                        prefix_start,
                                        end_pos,
                                        EntityKind.DATE,
                                        due_date.strftime("%b %d, %Y"),
                                    )
                                )
                            if has_time and due_time is None:
                                due_time = time(dt.hour, dt.minute)
                            break
                        search_start = pos + 1
        except Exception:
            logger.log.debug("dateparser search_dates failed", exc_info=True)

    # A time in the small hours that the text places at night comes after
    # that night's midnight, on the next calendar day: "tonight at 12:30"
    # is 00:30 tomorrow. A range goes by its start: "tonight 1 to 3" is
    # tomorrow, "tonight 11 to 1" starts today.
    if night_named and due_time is not None and due_time < _SMALL_HOURS_END:
        if due_date is not None:
            due_date += timedelta(days=1)
        # The evening or night the text named is the one before that
        # time, not a part of the day the task now falls on, so the
        # block is not kept. Its words stay out of the title: they show
        # the date when nothing else does, and are filler otherwise.
        due_time_block = None
        date_shown = False
        for span in tracker.spans:
            if span.kind is EntityKind.DATE and due_date is not None:
                span.display = due_date.strftime("%b %d, %Y")
                date_shown = True
        for span in tracker.spans:
            if span.kind is not EntityKind.TIME_BLOCK:
                continue
            if due_date is not None and not date_shown:
                span.kind = EntityKind.DATE
                span.display = due_date.strftime("%b %d, %Y")
                date_shown = True
            else:
                span.kind = EntityKind.FILLER
                span.display = text[span.start : span.end]

    return _DateTimeResult(
        due_date,
        due_time,
        due_time_end,
        due_time_block,
        event_date,
        29 if due_date is not None and due_date == short_leap_day else None,
        yearly_prefix,
        relative_date,
    )


# A clock time before this, placed at night, is after midnight.
_SMALL_HOURS_END = time(5, 0)


def _parse_spoken_time(
    tokens: list[_Token], start_idx: int, ampm_hint: str | None = None, *, night: bool = False
) -> tuple[time | None, int]:
    """Parse spelled-out time from tokens starting at start_idx.

    Handles:
        "two thirty" → 14:30, "six thirty pm" → 18:30, "seven fifteen am" → 07:15,
        "half past three" → 15:30, "quarter to four" → 15:45, "quarter past twelve" → 12:15,
        "a quarter past three" → 15:15,
        "eleven oh five" → 11:05, "eight" → 08:00, "nine a m" → 09:00

    Quantity words ("a", "couple", "few") are number words elsewhere but
    name neither an hour nor a minute: "a couple" is not 1:02.

    Args:
        ampm_hint: "am" or "pm" context from a skipped time_of_day word (e.g., "morning" → "am").
        night: the text places the time at night ("tonight"), where twelve is
            midnight and one to four are the small hours.

    Returns (time_or_None, last_token_index_consumed).
    last_token_index_consumed is start_idx - 1 if nothing matched.
    """
    n = len(tokens)
    if start_idx >= n:
        return None, start_idx - 1

    intents = _get_intents()
    number_words = intents["number_words"]
    quantity_words: set[str] = intents["quantity_words"]

    def _word_num(idx: int) -> int | None:
        if idx >= n:
            return None
        t = tokens[idx].text
        if t.isdecimal():
            return int(t)
        if t in quantity_words:
            return None
        return number_words.get(t)

    def _is_am_pm(idx: int) -> str | None:
        if idx >= n:
            return None
        t = tokens[idx].text
        if t in ("am", "a.m.", "a"):
            # "a" alone only if followed by "m"
            if t == "a" and idx + 1 < n and tokens[idx + 1].text == "m":
                return "am"
            if t != "a":
                return "am"
        if t in ("pm", "p.m.", "p"):
            if t == "p" and idx + 1 < n and tokens[idx + 1].text == "m":
                return "pm"
            if t != "p":
                return "pm"
        return None

    def _am_pm_end(idx: int) -> int:
        """Return the token index AFTER consuming am/pm (handles 'a m' as two tokens)."""
        t = tokens[idx].text
        if t in ("a", "p") and idx + 1 < n and tokens[idx + 1].text == "m":
            return idx + 1
        return idx

    def _apply_ampm(hour: int, ampm: str | None) -> int:
        if ampm is None and night and (hour == 12 or 1 <= hour <= 4):
            return 0 if hour == 12 else hour
        # Use explicit am/pm first, fall back to hint, then default heuristic
        effective = ampm or ampm_hint
        if effective == "pm" and hour < 12:
            return hour + 12
        if effective == "am" and hour == 12:
            return 0
        if effective == "am":
            return hour  # Morning context — keep as-is
        if ampm is None and ampm_hint is None and 1 <= hour <= 6:
            # No context at all — assume PM for ambiguous small numbers
            return hour + 12
        return hour

    i = start_idx

    # "a quarter past three", "a half past three": the article goes with
    # the fraction.
    if tokens[i].text == "a" and i + 1 < n and tokens[i + 1].text in ("half", "quarter"):
        i += 1

    # --- "half past X" ---
    if tokens[i].text == "half" and i + 2 < n and tokens[i + 1].text == "past":
        hour = _word_num(i + 2)
        if hour is not None and 1 <= hour <= 12:
            end = i + 2
            ampm = _is_am_pm(i + 3) if i + 3 < n else None
            if ampm:
                end = _am_pm_end(i + 3)
            return time(_apply_ampm(hour, ampm), 30), end

    # --- "quarter to/past X" ---
    if tokens[i].text == "quarter" and i + 2 < n:
        direction = tokens[i + 1].text
        hour = _word_num(i + 2)
        if hour is not None and 1 <= hour <= 12:
            end = i + 2
            ampm = _is_am_pm(i + 3) if i + 3 < n else None
            if ampm:
                end = _am_pm_end(i + 3)
            if direction == "past":
                return time(_apply_ampm(hour, ampm), 15), end
            if direction in ("to", "til", "till", "before"):
                h = _apply_ampm(hour, ampm)
                # "quarter to four" = 3:45
                h = h - 1 if h > 0 else 23
                return time(h, 45), end

    # --- Number-based: "two thirty", "six thirty pm", "eleven oh five", "eight" ---
    hour = _word_num(i)
    if hour is not None and 1 <= hour <= 12:
        end = i

        # Check for "a m" / "p m" BEFORE minute-word lookup
        # (prevents "a" being consumed as number_words["a"]=1)
        ampm_early = _is_am_pm(i + 1) if i + 1 < n else None
        if ampm_early is not None:
            end = _am_pm_end(i + 1)
            return time(_apply_ampm(hour, ampm_early), 0), end

        # Check for minute word(s): "two thirty", "seven fifteen", "three forty five"
        minute: int | float | None = None
        minute_end = i
        if i + 1 < n and tokens[i + 1].text not in quantity_words:
            minute, minute_end = _tokens_to_number(tokens, i + 1)
            # Reject if minute consumed token is an am/pm trigger
            if minute is not None and not (0 <= int(minute) <= 59):
                minute = None
            # A minute under ten is said with "oh" ("nine oh five", read
            # below) or written with two digits ("9 05"). A bare small
            # number after the hour is another number: "read one two
            # three" names no time.
            two_digits = tokens[i + 1].text.isdecimal() and len(tokens[i + 1].text) == 2
            if minute is not None and int(minute) < 10 and not two_digits:
                minute = None

        # "oh five" pattern — "eleven oh five"
        if minute is None and i + 2 < n and tokens[i + 1].text in ("oh", "o"):
            minute = _word_num(i + 2)
            if minute is not None and 0 <= minute <= 9:
                minute_end = i + 2
            else:
                minute = None

        if minute is not None and 0 <= int(minute) <= 59:
            end = minute_end
            # Check for am/pm after minute
            ampm = _is_am_pm(end + 1) if end + 1 < n else None
            if ampm:
                end = _am_pm_end(end + 1)
            return time(_apply_ampm(hour, ampm), int(minute)), end

        # Bare hour: "at eight" (am/pm already checked above)
        ampm = _is_am_pm(i + 1) if i + 1 < n else None
        if ampm:
            end = _am_pm_end(i + 1)
        return time(_apply_ampm(hour, ampm), 0), end

    return None, start_idx - 1


def _parse_time_token(text: str) -> time | None:
    """Parse a single token as a time value: 3pm, 10:30am, 14:00, 12am."""
    text = text.lower().rstrip(".")

    # HH:MM am/pm
    for suffix in ("am", "pm"):
        if text.endswith(suffix):
            core = text[: -len(suffix)]
            if ":" in core:
                parts = core.split(":")
                if len(parts) == 2 and parts[0].isdecimal() and _is_minutes(parts[1]):
                    h, m = int(parts[0]), int(parts[1])
                    if suffix == "pm" and h != 12:
                        h += 12
                    elif suffix == "am" and h == 12:
                        h = 0
                    if 0 <= h <= 23 and 0 <= m <= 59:
                        return time(h, m)
            elif core.isdecimal():
                h = int(core)
                if suffix == "pm" and h != 12:
                    h += 12
                elif suffix == "am" and h == 12:
                    h = 0
                if 0 <= h <= 23:
                    return time(h, 0)

    # 24-hour HH:MM
    if ":" in text:
        parts = text.split(":")
        if len(parts) == 2 and parts[0].isdecimal() and _is_minutes(parts[1]):
            h, m = int(parts[0]), int(parts[1])
            if 0 <= h <= 23 and 0 <= m <= 59:
                return time(h, m)

    return None


def _is_minutes(text: str) -> bool:
    """Whether *text* is the minutes of a clock time: two digits. "3:1"
    is a ratio or a score, not a minute past three."""
    return len(text) == 2 and text.isdecimal()


# ---------------------------------------------------------------------------
# Remainder builder (preserved from previous parser)
# ---------------------------------------------------------------------------


_CLAUSE_PUNCTUATION = (",", ";", ".", ":")
# A dash standing alone between words.
_DASHES = ("-", "--", "\u2013", "\u2014")

# In place of am/pm for an end of a time range that is a named moment.
_EXACT = "exact"


def _build_reminder(text: str, spans: list[EntitySpan]) -> str:
    """Build reminder text from everything not claimed by entity spans."""
    if not spans:
        return text.strip()

    sorted_spans = sorted(spans, key=lambda s: s.start)
    parts: list[str] = []
    pos = 0
    for span in sorted_spans:
        if span.start > pos:
            parts.append(text[pos : span.start])
        pos = span.end
    if pos < len(text):
        parts.append(text[pos:])

    # Join and collapse whitespace. Punctuation that followed a claimed
    # word is left standing alone ("submit report , then rest"). Between
    # words it rejoins the word before it, unless that word already ends
    # a clause; before the first word or after the last it is dropped.
    pieces = "".join(parts).split()
    # A dash that set a claimed word apart goes with it.
    while pieces and pieces[-1] in (*_CLAUSE_PUNCTUATION, *_DASHES):
        pieces.pop()
    while pieces and pieces[0] in _DASHES:
        pieces.pop(0)
    words: list[str] = []
    for piece in pieces:
        if piece in _CLAUSE_PUNCTUATION:
            if words and words[-1][-1] not in _CLAUSE_PUNCTUATION:
                words[-1] += piece
            continue
        words.append(piece)
    # A comma, semicolon or colon at the very end now separates nothing.
    return " ".join(words).rstrip(",;:").rstrip()


# ---------------------------------------------------------------------------
# Subtask extraction
# ---------------------------------------------------------------------------


def _find_subtask_list(text: str, tracker: _SpanTracker) -> tuple[int, int]:
    """Offsets of the first subtask delimiter and of the list after it,
    or (-1, -1) where the text has no list."""
    _delimiters = [": ", " with tasks ", " with subtasks ", " including "]
    label_words: set[str] = _get_intents()["label_words"]

    # A filler like "remind me" will not be part of the name. Check
    # against a copy so filler words in the items still belong to the list.
    if ": " in text:
        names = _SpanTracker()
        for span in tracker.spans:
            names.reserve(span)
        _extract_fillers(text, names)
        tracker = names

    def starts_no_list(colon: int) -> bool:
        before = lower[:colon].split()
        if before and before[-1] in label_words:
            return True
        return not any(lower[i].isalnum() and tracker.is_free(i, i + 1) for i in range(colon))

    lower = text.lower()
    best_idx = -1
    best_delim_len = 0
    for delim in _delimiters:
        idx = lower.find(delim)
        while delim == ": " and idx != -1 and starts_no_list(idx):
            idx = lower.find(delim, idx + 1)
        if idx == -1:
            continue
        if best_idx == -1 or idx < best_idx:
            best_idx = idx
            best_delim_len = len(delim)

    if best_idx == -1 or best_idx + best_delim_len >= len(text):
        return -1, -1
    return best_idx, best_idx + best_delim_len


def _extract_subtasks(text: str, tracker: _SpanTracker) -> list[str]:
    """Find an inline-subtask delimiter pattern in unclaimed text and reserve
    a SUBTASK span covering the delimiter and the items list.

    Patterns: colon (``"buy groceries: milk, bread, eggs"``),
    ``" with tasks "``, ``" with subtasks "``, ``" including "``.

    The reserved span covers from the start of the delimiter through the
    end of the text (or until the next reserved span boundary), so
    _build_reminder excludes the delimiter+items tail from the reminder
    while the parent text remains. Items are split on commas with
    Oxford-comma and "and" handling. The earliest delimiter wins.

    A colon after a label word ("re:", "note:", "todo:") says what the
    text is about and starts no list; the text stays as typed. Nor does
    one with nothing of the name before it: "p1: call the bank" is a
    task with a priority.
    """
    best_idx, items_start = _find_subtask_list(text, tracker)
    if best_idx == -1:
        return []

    # Span covers from the delimiter start to either the next reserved
    # span boundary that follows it, or to end of text.
    next_boundary = len(text)
    for s in tracker.spans:
        if s.start > best_idx and s.start < next_boundary:
            next_boundary = s.start

    items_text = text[items_start:next_boundary].strip()
    if not items_text:
        return []
    items = _split_list_items(items_text)
    if not items:
        return []

    # Refuse to claim a region that overlaps an already-reserved span.
    if not tracker.is_free(best_idx, next_boundary):
        return []

    display = f"Subtasks ({len(items)})"
    tracker.reserve(EntitySpan(best_idx, next_boundary, EntityKind.SUBTASK, display))
    return items


def _split_list_items(text: str) -> list[str]:
    """Split comma/and-separated text into individual items.

    Handles: "a, b, c", "a, b, and c", "a and b", "a, b and c".
    """
    parts = [p.strip() for p in text.split(",")]
    result: list[str] = []
    for part in parts:
        if not part:
            continue
        # Strip leading "and " from Oxford comma segments ("a, b, and c")
        if part.lower().startswith("and "):
            part = part[4:].strip()
        if not part:
            continue
        # Split on " and " within each segment ("charger and passport")
        for sub in part.split(" and "):
            sub = sub.strip()
            if sub:
                result.append(sub)
    return result


# ---------------------------------------------------------------------------
# Condition extraction
# ---------------------------------------------------------------------------


def _extract_conditions(tokens: list[_Token], tracker: _SpanTracker) -> list[dict[str, str]]:
    """Extract conditional expressions from unclaimed tokens.

    Runs AFTER all other extraction so claimed spans define expression boundaries.
    """
    intents = _get_intents()
    cond_keywords: dict[str, str] = intents.get("conditional_keywords", {})
    conditions: list[dict[str, str]] = []

    # Sort by phrase length (longest first) to match "only if" before "if"
    sorted_phrases = sorted(cond_keywords.keys(), key=len, reverse=True)
    matched_starts: set[int] = set()

    for phrase in sorted_phrases:
        words = phrase.split()
        wlen = len(words)
        for j in range(len(tokens) - wlen + 1):
            if tokens[j].start in matched_starts:
                continue
            candidate = " ".join(tokens[j + k].text for k in range(wlen))
            if candidate != phrase:
                continue
            kw_start = tokens[j].start
            kw_end = tokens[j + wlen - 1].end
            if not tracker.is_free(kw_start, kw_end):
                continue

            cond_type = cond_keywords[phrase]

            # Expression: unclaimed tokens after keyword until next reserved span or end
            expr_parts: list[str] = []
            expr_end = kw_end
            for k in range(j + wlen, len(tokens)):
                if not tracker.is_free(tokens[k].start, tokens[k].end):
                    break
                expr_parts.append(tokens[k].original)
                expr_end = tokens[k].end

            expression = " ".join(expr_parts).strip()
            if expression:
                conditions.append({"type": cond_type, "expression": expression})
                # Reserve keyword + expression so neither leaks into reminder
                tracker.reserve(
                    EntitySpan(
                        kw_start,
                        expr_end,
                        EntityKind.CONDITION,
                        f"{cond_type}: {expression}",
                    )
                )
                matched_starts.add(kw_start)

    return conditions


# ---------------------------------------------------------------------------
# Filler / connective extraction
# ---------------------------------------------------------------------------


def _extract_fillers(text: str, tracker: _SpanTracker) -> None:
    """Reserve spans for filler / connective phrases left in unclaimed text.

    Runs after every other extraction pass so the entity boundaries that
    constrain the unclaimed regions are settled. Each phrase from the
    intent dictionary's `filler_phrases` list is matched as a whole-word
    substring; matches that don't overlap any already-reserved span are
    reserved as EntityKind.FILLER. _build_reminder then naturally
    excludes them from the reminder text alongside other entity spans.

    Conservative by design: only multi-word phrases ship in the
    dictionary (single particles like "the" / "a" carry too high a
    false-positive risk on legitimate reminder content). Longest
    phrases match first so "it's a" does not get partially claimed by
    "it's" or "it is" when both are present.
    """
    intents = _get_intents()
    phrases: list[str] = intents.get("filler_phrases", [])
    if not phrases:
        return

    text_lower = text.lower()
    sorted_phrases = sorted(phrases, key=len, reverse=True)

    for phrase in sorted_phrases:
        phrase_lower = phrase.lower()
        plen = len(phrase_lower)
        if plen == 0:
            continue
        search_start = 0
        while True:
            idx = text_lower.find(phrase_lower, search_start)
            if idx == -1:
                break
            end = idx + plen
            # Whole-word check: a letter/digit immediately before or
            # after the match means we're inside a larger word.
            if idx > 0 and text_lower[idx - 1].isalnum():
                search_start = idx + 1
                continue
            if end < len(text_lower) and text_lower[end].isalnum():
                search_start = idx + 1
                continue
            if tracker.is_free(idx, end):
                tracker.reserve(EntitySpan(idx, end, EntityKind.FILLER, phrase))
                search_start = end
            else:
                search_start = idx + 1


def _next_occurrence_date(
    block: str | None, due_time: time | None, now: _datetime, time_blocks: TimeBlockConfig | None
) -> date:
    """Return the date for a clock time or time block given without one.

    A clock time means today until it has passed and tomorrow after. A
    time block alone means today while the block is still to come or
    under way, tomorrow once it has ended.
    """
    today = now.date()
    if due_time is not None:
        return today if now < _datetime.combine(today, due_time) else today + timedelta(days=1)
    if block is None:
        return today
    if time_blocks is None:
        from .config import get_config

        time_blocks = get_config().time_blocks
    return time_blocks.next_occurrence(block, now) or today


# ---------------------------------------------------------------------------
# Relative dates
# ---------------------------------------------------------------------------

# How far back from the direction word an amount can start: "a couple of
# days" is four tokens.
_MAX_AMOUNT_TOKENS = 5


def _apply_date_offset(
    text: str, tokens: list[_Token], tracker: _SpanTracker, due_date: date | None, today: date
) -> tuple[date | None, bool]:
    """Move the due date by an amount written before it: "3 days before
    friday" is the Tuesday, "a month after dec 1" is Jan 1.

    The date step reads "before friday" as Friday, and the estimate step
    before it reads "3 days" as a duration. This runs after both: it
    joins the amount to the date span, moves the date, and gives up the
    estimate the amount was taken for.

    Returns the due date and whether an estimate was given up, in which
    case the caller looks for another.
    """
    date_span = next((s for s in tracker.spans if s.kind is EntityKind.DATE), None)
    if due_date is None or date_span is None:
        return due_date, False
    vocab = _get_intents()["relative_date"]
    directions: dict[str, int] = vocab["directions"]
    units: dict[str, int] = vocab["units"]
    month_units: set[str] = vocab["month_units"]

    first = next((i for i, tok in enumerate(tokens) if tok.start == date_span.start), None)
    if first is None:
        return due_date, False
    # The direction word is the date's own prefix, or stands free before it.
    if tokens[first].text in directions:
        direction_idx = first
    elif (
        first > 0
        and tokens[first - 1].text in directions
        and tracker.is_free(tokens[first - 1].start, tokens[first - 1].end)
    ):
        direction_idx = first - 1
    else:
        return due_date, False

    # The longest amount that ends at the direction word.
    amount: tuple[int, str, int] | None = None
    amount_idx = direction_idx
    for start in range(max(direction_idx - _MAX_AMOUNT_TOKENS, 0), direction_idx):
        found = _count_and_unit(tokens, start, set(units) | month_units)
        if found is not None and found[2] == direction_idx:
            amount, amount_idx = found, start
            break
    if amount is None:
        return due_date, False

    # The amount's words are free, or were taken as an estimate of
    # exactly those words.
    amount_start = tokens[amount_idx].start
    amount_end = tokens[direction_idx - 1].end
    estimate = next(
        (
            s
            for s in tracker.spans
            if s.kind is EntityKind.ESTIMATE and s.start < amount_end and s.end > amount_start
        ),
        None,
    )
    if estimate is not None:
        if estimate.start < amount_start or estimate.end > amount_end:
            return due_date, False
        tracker.release(estimate.start, estimate.end)
    if not tracker.is_free(amount_start, amount_end):
        if estimate is not None:
            tracker.reserve(estimate)
        return due_date, False

    count, unit, _after = amount
    sign = directions[tokens[direction_idx].text]

    def moved(base: date) -> date:
        if unit in month_units:
            return _add_months(base, sign * count)
        return base + timedelta(days=sign * count * units[unit])

    result = moved(due_date)
    # A weekday name means its next occurrence. When counting back a few
    # days from that lands in the past, the occurrence after it is
    # meant: on a Thursday, "3 days before friday" is next week's
    # Tuesday. A week or more back is left as written.
    named = [tok for tok in tokens[direction_idx + 1 :] if tok.end <= date_span.end]
    within_a_week = unit not in month_units and count * units[unit] < 7
    if within_a_week and len(named) == 1 and _is_day_name(named[0].text) and result < today:
        result = moved(due_date + timedelta(days=7))

    tracker.release(date_span.start, date_span.end)
    tracker.reserve(
        EntitySpan(amount_start, date_span.end, EntityKind.DATE, result.strftime("%b %d, %Y"))
    )
    return result, estimate is not None


def _is_day_name(word: str) -> bool:
    return word in _weekday_numbers()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def parse(
    text: str,
    today: date | None = None,
    *,
    now: _datetime | None = None,
    time_blocks: TimeBlockConfig | None = None,
    default_recurrence_date: date | None = None,
    priority_words: Mapping[str, bool] | None = None,
) -> ParseResult:
    """Parse a natural language task description into structured fields.

    Uses intent dictionaries + fuzzy matching + dateparser.
    No regex for NLP patterns (only @/# tag syntax).

    Args:
        text: Raw user input, e.g. "Buy groceries tomorrow at 3pm @errands"
        today: Override for today's date (for testing). Defaults to date.today().
        now: The reference for relative times and for dating a clock time
            or time block without a date. Defaults to the current time, or to
            the start of ``today`` when only ``today`` is given, so that
            a caller fixing the date gets that date back.
        time_blocks: Time block boundaries. Defaults to the configured ones.
        default_recurrence_date: First possible day for a repeat with no
            start date in the text. Does not change what "tomorrow" means.
        priority_words: What was decided for words of this text that may
            be a priority, by the words as typed (``EntitySpan.text``):
            True reads them as the priority, False keeps them in the
            name.

    Returns:
        ParseResult with extracted fields and remainder as the reminder.
    """
    if now is None:
        now = _datetime.now() if today is None else _datetime.combine(today, time.min)
    if today is None:
        today = now.date()

    text = _sanitize(text)
    if not text:
        return ParseResult(reminder="")

    tokens = _tokenize(text)
    tracker = _SpanTracker()

    # 1. Tags (most unambiguous)
    tags = _extract_tags(text, tokens, tracker)

    # Advance reminder ("remind me 3 days before"). Before everything
    # that reads numbers or cadence words, so the phrase is taken whole.
    remind_before_days, reminder_cadence, advance_span = _extract_advance_reminder(
        text, tokens, tracker
    )

    # 2. Priority, where the words can mean nothing else ("p1", "high
    # priority"). The others are read once the dates are known.
    priority_reader = _PriorityReader(text, tokens, tracker, priority_words or {})
    priority = priority_reader.read_explicit()

    # 3. Recurrence (before dates — "every Monday" contains a day name)
    frequency, rec_interval, times_anno, rec_time, weekday = _extract_frequency(tokens, tracker)
    rec_type, rec_end_date, rec_end_count, rec_length = _extract_recurrence_end(
        text, tokens, tracker, today, frequency, rec_interval
    )

    # 4. Pomodoro estimate
    pomodoro = _extract_pomodoro(tokens, tracker)

    # 5. Estimated minutes (~90m, ~2h)
    estimated_minutes = _extract_estimated_minutes(tokens, tracker)

    # 6. Work duration ("session length N minutes")
    work_duration = _extract_work_duration(tokens, tracker)

    # 7. Dates and times
    dt_result = _extract_dates_and_times(
        text,
        tokens,
        tracker,
        today,
        now=now,
        every_year=rec_type == "yearly" and rec_interval == 1,
        allow_yearly_prefix=frequency is None,
        repeats=rec_type is not None,
        weekday_named=weekday is not None,
    )
    due_date = dt_result.due_date
    due_time = dt_result.due_time
    due_time_end = dt_result.due_time_end
    due_time_block = dt_result.due_time_block
    event_date = dt_result.event_date
    if (every := dt_result.yearly_prefix) is not None:
        # A length was read before we knew which date won. With a yearly
        # date "for 3 days" is an estimate, "for 3 years" a count and
        # "for 18 months" a limit measured from the first occurrence.
        tracker.unreserve_kind(EntityKind.RECURRENCE)
        tracker.unreserve_kind(EntityKind.ESTIMATE)
        tracker.reserve(EntitySpan(every.start, every.end, EntityKind.RECURRENCE, "Yearly"))
        rec_type, rec_end_date, rec_end_count, rec_length = _extract_recurrence_end(
            text, tokens, tracker, today, "yearly", 1
        )
        estimated_minutes = _extract_estimated_minutes(tokens, tracker)

    # An amount written before the date moves it ("3 days before
    # friday"). If the amount had been taken as an estimate, look for
    # another.
    due_date, estimate_given_up = _apply_date_offset(text, tokens, tracker, due_date, today)
    # A date that was moved is no longer the last of February in place
    # of the 29th.
    recurrence_day = dt_result.recurrence_day if due_date == dt_result.due_date else None
    if estimate_given_up:
        estimated_minutes = _extract_estimated_minutes(tokens, tracker)

    # Apply recurrence time hint (e.g., "every morning" → 9:00)
    if rec_time is not None and due_time is None:
        due_time = rec_time

    # A relative time fixes the day too. A calendar cell must not
    # move "in 30 minutes" back to today when it crosses midnight.
    due_date_inferred = False
    if due_date is None and dt_result.relative_date is not None:
        due_date = dt_result.relative_date

    # A weekly repeat can start today if its time has not passed.
    # Align the first occurrence before measuring any length.
    if weekday is not None:
        start = (
            due_date
            or default_recurrence_date
            or _next_occurrence_date(due_time_block, due_time, now, time_blocks)
        )
        due_date = start + timedelta(days=(weekday - start.weekday()) % 7)
        for span in tracker.spans:
            if span.kind == EntityKind.DATE:
                span.display = due_date.strftime("%b %d, %Y")
    elif rec_type is not None and due_date is None:
        due_date = default_recurrence_date or today

    # A clock time or time block given without a date means its next
    # occurrence. Without a date the item would appear in no date-based
    # view and get no reminder.
    if due_date is None and (due_time is not None or due_time_block is not None):
        due_date = _next_occurrence_date(due_time_block, due_time, now, time_blocks)
        due_date_inferred = True

    # "daily for 2 weeks" ends on the last of the 14 days. An "until"
    # beside it says the day itself.
    if rec_end_date is not None:
        rec_length = None
    elif rec_length is not None:
        rec_end_date = rec_length.after(due_date or today) - timedelta(days=1)
        for span in tracker.spans:
            if span.end == tokens[rec_length.last].end:
                span.display = f"until {rec_end_date}"

    if advance_span is not None and due_date is None:
        advance_span.display = advance_reminder_label(
            remind_before_days, reminder_cadence, has_due_date=False
        )

    # Priority words that stand apart from the rest of the name. After
    # the dates, so that "urgent" ends the text in "call bob urgent
    # tomorrow".
    priority, priority_suggestions = priority_reader.read_set_apart(priority)

    # 8. Conditions (after all other extraction so span boundaries are settled)
    conditions = _extract_conditions(tokens, tracker)

    # 9. Subtask extraction (before filler so the delimiter+items tail is
    # claimed as a single SUBTASK span and filler matching never reaches
    # into the items list).
    subtask_reminders = _extract_subtasks(text, tracker)

    # 10. Filler / connective phrases left in unclaimed text. Runs last so
    # entity-claimed regions act as natural delimiters.
    _extract_fillers(text, tracker)

    # Build reminder from unclaimed text
    reminder = _build_reminder(text, tracker.spans)

    # Append times_annotation if present (e.g. "3 times a day" -> "(3x/day)")
    if times_anno and reminder:
        reminder = f"{reminder} {times_anno}"
    elif times_anno:
        reminder = times_anno

    spans = tracker.spans
    for span in (*spans, *priority_suggestions):
        span.text = text[span.start : span.end]

    return ParseResult(
        reminder=reminder,
        due_date=due_date,
        due_date_inferred=due_date_inferred,
        due_time=due_time,
        due_time_end=due_time_end,
        due_time_block=due_time_block,
        priority=priority,
        tags=tags,
        recurrence_type=rec_type,
        recurrence_interval=rec_interval,
        recurrence_end_date=rec_end_date,
        _recurrence_length=rec_length,
        recurrence_end_count=rec_end_count,
        recurrence_day=recurrence_day,
        pomodoro_estimate=pomodoro,
        estimated_minutes=estimated_minutes,
        work_duration=work_duration,
        event_date=event_date,
        conditions=conditions,
        subtask_reminders=subtask_reminders,
        remind_before_days=remind_before_days,
        reminder_cadence=reminder_cadence,
        spans=spans,
        priority_suggestions=priority_suggestions,
    )


# ---------------------------------------------------------------------------
# Span-aware text mutation helper for quick-action UI
# ---------------------------------------------------------------------------


def replace_or_append_category(
    text: str,
    spans: list[EntitySpan],
    kind: EntityKind,
    replacement: str,
    *,
    append_only: bool = False,
) -> str:
    """Replace the first span of ``kind`` (for a priority the last, which
    is the one that holds) with ``replacement``, or append ``replacement`` (with a leading space) if no such span
    exists in ``text``.

    Used by the smart-add quick-action UI in AddTodoDialog: when the
    user clicks a preset like "Priority: High", the existing priority
    span in the input (e.g. ``"low priority"``) is replaced in place
    with ``"high priority"``, preserving the surrounding reminder
    text. If no priority span exists yet, the replacement is
    appended.

    ``append_only=True`` bypasses the replace step and always appends.
    Tags use this mode because a single task can have multiple tags —
    picking a tag preset must never remove an existing one.

    This function is pure: it does not mutate ``spans`` or touch any
    parser state. The caller is responsible for re-parsing the new
    text (the smart input's debounced re-parse handles that when the
    text field is updated via ``set_text``).
    """
    if not append_only:
        matching = [s for s in spans if s.kind is kind]
        # Of two priorities the later one holds, so that is the one to
        # replace.
        last = -1 if kind is EntityKind.PRIORITY else 0
        target = matching[last] if matching else None
        if target is not None:
            before = text[: target.start].rstrip()
            after = text[target.end :].lstrip()
            parts = [p for p in (before, replacement, after) if p]
            return " ".join(parts)
    sep = " " if text and not text.endswith(" ") else ""
    return text + sep + replacement
