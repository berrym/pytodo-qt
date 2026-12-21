"""What a search finds, by the cases the web page is held to as well.

The server filters a list it is asked for (``_apply_filters``). The web
page filters a list stored on the device by the same rules, in
JavaScript, for a search made without the server (#143).
``tests/data/search_cases.json`` has the cases both are tested with:
here the server's rules, in ``tests/js/search.test.js`` the page's.
"""

from __future__ import annotations

import json
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

import pytest
from multidict import MultiDict

from pytodo_qt.core import models
from pytodo_qt.core.models import TodoItem, create_todo_item
from pytodo_qt.web.api import _apply_filters, _item_to_json

TABLE = json.loads((Path(__file__).parent / "data" / "search_cases.json").read_text("utf-8"))
CASES = TABLE["cases"]


def _item(row: dict[str, Any]) -> TodoItem:
    item = create_todo_item(row["reminder"], priority=row["priority"])
    item.complete = row["complete"]
    item.due_date = date.fromisoformat(row["due_date"]) if row["due_date"] else None
    item.due_time = time.fromisoformat(row["due_time"]) if row["due_time"] else None
    item.tags = list(row["tags"])
    return item


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch):
    """Sets the time ``core.models`` goes by."""

    def set_to(text: str) -> None:
        now = datetime.fromisoformat(text)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return now

        class Today(date):
            @classmethod
            def today(cls):
                return now.date()

        monkeypatch.setattr(models, "datetime", Clock)
        monkeypatch.setattr(models, "date", Today)

    return set_to


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_the_server_finds_what_the_case_says(case: dict[str, Any], clock) -> None:
    clock(case.get("now", TABLE["now"]))
    items = {row["id"]: _item(row) for row in TABLE["items"]}
    names = {item.id: name for name, item in items.items()}
    query = MultiDict(parse_qsl(case["address"], keep_blank_values=True))
    found = _apply_filters(list(items.values()), query)
    assert [names[item.id] for item in found] == case["expected"]


class TestTheTable:
    """The table stands for what the server sends and the page keeps."""

    def test_a_task_of_the_table_has_the_fields_as_the_server_sends_them(self) -> None:
        for row in TABLE["items"]:
            sent = _item_to_json(_item(row))
            for field in ("reminder", "priority", "complete", "due_date", "due_time", "tags"):
                assert sent[field] == row[field], (row["id"], field)

    def test_every_case_names_tasks_of_the_table(self) -> None:
        ids = [row["id"] for row in TABLE["items"]]
        assert len(set(ids)) == len(ids)
        for case in CASES:
            assert set(case["expected"]) <= set(ids), case["name"]

    def test_the_names_of_the_cases_are_their_own(self) -> None:
        names = [case["name"] for case in CASES]
        assert len(set(names)) == len(names)

    def test_every_filter_has_a_case(self) -> None:
        for field in ("text", "priority", "tags", "due"):
            assert any(case["wanted"][field] for case in CASES), field
        for status in ("active", "completed"):
            assert any(case["wanted"]["status"] == status for case in CASES), status
        for due in ("overdue", "today", "week", "none"):
            assert any(case["wanted"]["due"] == due for case in CASES), due
