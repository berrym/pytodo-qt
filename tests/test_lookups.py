"""Tasks and lists are looked up by get_item() and get_list().

A type checker may accept a key of any type for ``dict.get()``, and an id
given as text finds nothing there without a word. The two methods say
that they take a UUID, which every checker holds a caller to.
"""

import ast
from pathlib import Path

import pytest

SOURCE = Path(__file__).parent.parent / "src" / "pytodo_qt"

# The methods themselves, by the function the lookup is in.
ALLOWED = {("core/models.py", "get_item"), ("core/models.py", "get_list")}


def _direct_lookups(source: str) -> list[tuple[str, int]]:
    """Each ``….items.get`` and ``….lists.get``: the function and the line."""
    found: list[tuple[str, int]] = []

    def look(node: ast.AST, function: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "get"
            and isinstance(node.value, ast.Attribute)
            and node.value.attr in ("items", "lists")
        ):
            found.append((function, node.lineno))
        for child in ast.iter_child_nodes(node):
            look(child, function)

    look(ast.parse(source), "")
    return found


@pytest.mark.parametrize(
    ("source", "count"),
    [
        ("def f(db, i):\n    return db.lists.get(i)", 1),
        ("def f(self, i):\n    return self._list.items.get(i, None)", 1),
        ("def f(db, i):\n    look = db.lists.get\n    return look(i)", 1),
        ("def f(db, i):\n    return db.get_list(i)", 0),
        ("def f(d):\n    return [d.get(k) for k, _ in d.items()]", 0),
    ],
)
def test_what_counts_as_a_direct_lookup(source, count):
    assert len(_direct_lookups(source)) == count


def test_nothing_looks_tasks_or_lists_up_directly():
    direct = {
        (path.relative_to(SOURCE).as_posix(), function, line)
        for path in SOURCE.rglob("*.py")
        for function, line in _direct_lookups(path.read_text(encoding="utf-8"))
    }
    assert {(path, function) for path, function, _ in direct} >= ALLOWED
    others = sorted(found for found in direct if found[:2] not in ALLOWED)
    assert others == [], "use get_item() or get_list()"
