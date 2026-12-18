"""counted.py

A number of tasks in words, for the messages of a sync: "1 item" and not
"1 items".
"""

from __future__ import annotations

from PyQt6.QtCore import QCoreApplication


def _tr(text: str) -> str:
    return QCoreApplication.translate("Counted", text)


def items(count: int) -> str:
    """The number with its noun: "1 item", "3 items", "0 items"."""
    if count == 1:
        return _tr("1 item")
    return _tr("{count} items").format(count=count)


def newer_here(count: int) -> str:
    """The sentence for a sync that took nothing because this device has
    the newer ones."""
    if count == 1:
        return _tr("No items merged - 1 local item is newer.")
    return _tr("No items merged - {count} local items are newer.").format(count=count)
