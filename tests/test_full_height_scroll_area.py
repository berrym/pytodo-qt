"""A scroll area that scrolls only where there is no room."""

from PyQt6.QtWidgets import QLabel, QVBoxLayout, QWidget

from pytodo_qt.gui.widgets.full_height_scroll_area import FullHeightScrollArea


def area_with(qtbot, labels: int) -> tuple[FullHeightScrollArea, QWidget]:
    content = QWidget()
    layout = QVBoxLayout(content)
    for n in range(labels):
        layout.addWidget(QLabel(f"Line {n}"))
    area = FullHeightScrollArea()
    area.setWidgetResizable(True)
    area.setWidget(content)
    qtbot.addWidget(area)
    return area, content


def test_it_asks_for_the_full_size_of_what_it_holds(qtbot):
    area, content = area_with(qtbot, 12)
    frame = 2 * area.frameWidth()
    assert area.sizeHint().height() == content.sizeHint().height() + frame
    assert area.minimumSizeHint().width() >= content.minimumSizeHint().width() + frame


def test_what_it_holds_is_not_squeezed_where_there_is_no_room(qtbot):
    """A layout would shrink each row to its least before the area scrolls."""
    area, content = area_with(qtbot, 12)
    full = content.sizeHint().height()
    area.resize(area.sizeHint().width(), full // 3)
    area.show()
    qtbot.waitUntil(lambda: content.height() == full)
    assert content.minimumHeight() == full
    assert area.verticalScrollBar().maximum() > 0


def test_what_grows_afterward_is_not_squeezed_either(qtbot):
    area, content = area_with(qtbot, 4)
    area.resize(area.sizeHint().width(), content.sizeHint().height() // 2)
    area.show()
    before = content.sizeHint().height()
    qtbot.waitUntil(lambda: content.minimumHeight() == before)
    for n in range(8):
        content.layout().addWidget(QLabel(f"Later {n}"))
    qtbot.waitUntil(lambda: content.sizeHint().height() > before)
    qtbot.waitUntil(lambda: content.minimumHeight() == content.sizeHint().height())
    assert content.height() == content.sizeHint().height()


def test_without_anything_in_it_it_is_a_plain_scroll_area(qtbot):
    area = FullHeightScrollArea()
    qtbot.addWidget(area)
    area.show()
    assert area.sizeHint().isValid()
    assert area.minimumSizeHint().isValid()
