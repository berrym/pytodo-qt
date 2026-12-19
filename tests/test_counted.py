"""A number of tasks in words."""

import pytest

from pytodo_qt.gui import counted


@pytest.mark.parametrize(("count", "text"), [(0, "0 items"), (1, "1 item"), (2, "2 items")])
def test_items(count, text):
    assert counted.items(count) == text


@pytest.mark.parametrize(
    ("counts", "text"),
    [
        ((0, 0, 0), "0 items"),
        ((1, 0, 0), "1 item"),
        ((2, 0, 0), "2 items"),
        ((0, 1, 0), "1 list"),
        ((0, 2, 0), "2 lists"),
        ((0, 0, 1), "1 focus session"),
        ((0, 0, 3), "3 focus sessions"),
        ((1, 1, 0), "1 item and 1 list"),
        ((2, 0, 1), "2 items and 1 focus session"),
        ((0, 2, 2), "2 lists and 2 focus sessions"),
        ((1, 1, 3), "1 item, 1 list and 3 focus sessions"),
    ],
)
def test_taken(counts, text):
    assert counted.taken(*counts) == text


def test_taken_counts_tasks_alone_when_given_no_more():
    assert counted.taken(1) == "1 item"


@pytest.mark.parametrize(
    ("count", "text"),
    [
        (1, "No items merged - 1 local item is newer."),
        (3, "No items merged - 3 local items are newer."),
    ],
)
def test_newer_here(count, text):
    assert counted.newer_here(count) == text
