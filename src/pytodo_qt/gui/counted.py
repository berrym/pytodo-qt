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


def taken(tasks: int, lists: int = 0, sessions: int = 0) -> str:
    """What a sync took, in words: "1 item", "2 items and 1 list",
    "1 item, 1 list and 3 focus sessions". Nothing at all is "0 items"."""
    parts = [items(tasks)] if tasks or not (lists or sessions) else []
    if lists:
        parts.append(_tr("1 list") if lists == 1 else _tr("{count} lists").format(count=lists))
    if sessions:
        parts.append(
            _tr("1 focus session")
            if sessions == 1
            else _tr("{count} focus sessions").format(count=sessions)
        )
    if len(parts) == 3:
        return _tr("{first}, {second} and {third}").format(
            first=parts[0], second=parts[1], third=parts[2]
        )
    if len(parts) == 2:
        return _tr("{first} and {second}").format(first=parts[0], second=parts[1])
    return parts[0]


def newer_here(count: int) -> str:
    """The sentence for a sync that took nothing because this device has
    the newer ones."""
    if count == 1:
        return _tr("No items merged - 1 local item is newer.")
    return _tr("No items merged - {count} local items are newer.").format(count=count)
