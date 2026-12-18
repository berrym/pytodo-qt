"""A number of tasks in words."""

import pytest

from pytodo_qt.gui import counted


@pytest.mark.parametrize(("count", "text"), [(0, "0 items"), (1, "1 item"), (2, "2 items")])
def test_items(count, text):
    assert counted.items(count) == text


@pytest.mark.parametrize(
    ("count", "text"),
    [
        (1, "No items merged - 1 local item is newer."),
        (3, "No items merged - 3 local items are newer."),
    ],
)
def test_newer_here(count, text):
    assert counted.newer_here(count) == text
