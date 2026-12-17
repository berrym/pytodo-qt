"""A widget given to `qtbot` is destroyed whole, and only after its test.

See `qtbot` and `pytest_runtest_teardown` in `tests/conftest.py`.
"""

from __future__ import annotations

import gc
import weakref

import pytest
from PyQt6.QtWidgets import QWidget


@pytest.mark.parametrize("name", ["addWidget", "add_widget"])
def test_a_widget_is_kept_when_the_test_has_no_reference_to_it(qtbot, name):
    """This is so once the test function has returned."""
    closed = []
    widget = QWidget()
    getattr(qtbot, name)(widget, before_close_func=closed.append)
    reference = weakref.ref(widget)
    del widget
    gc.collect()
    assert reference() is not None
    assert closed == []


def test_a_widget_is_destroyed_after_its_test(request, qtbot):
    from PyQt6 import sip

    from .conftest import _KEPT_WIDGETS, pytest_runtest_teardown

    widget = QWidget()
    qtbot.addWidget(widget)
    assert request.node.stash[_KEPT_WIDGETS] == [widget]

    hook = pytest_runtest_teardown(request.node)
    next(hook)
    widget.deleteLater()
    with pytest.raises(StopIteration):
        hook.send(None)
    assert sip.isdeleted(widget)
    assert request.node.stash[_KEPT_WIDGETS] == []
