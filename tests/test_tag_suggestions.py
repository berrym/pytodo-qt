"""The tags in use are suggested while one is typed in Add Todo (#188).

The keys go to the window that has the focus, as the system sends them,
so that a list that takes them from the text is noticed.
"""

from __future__ import annotations

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from pytodo_qt.gui.dialogs.add_todo import AddTodoDialog
from pytodo_qt.gui.styles.themes import Theme, get_stylesheet
from pytodo_qt.gui.widgets.smart_input import SmartInputWidget

Key = Qt.Key
TAGS = ["@work", "@hotel", "@errands", "@home", "@House"]


class Typist:
    def __init__(self, dialog: AddTodoDialog) -> None:
        self.dialog = dialog
        self.edit = dialog._smart_input._text_edit
        self.list = dialog._smart_input._tag_list

    def press(self, *keys: str | Key) -> Typist:
        for key in keys:
            window = QApplication.focusWindow()
            assert window is not None
            QTest.keyClick(window, key)
            QApplication.processEvents()
        return self

    def type(self, text: str) -> Typist:
        return self.press(*text)

    def text(self) -> str:
        return self.edit.toPlainText()

    def suggested(self) -> list[str]:
        if not self.list.isVisible():
            return []
        model = self.list.model()
        assert model is not None
        return [model.index(row, 0).data() for row in range(model.rowCount())]

    def current(self) -> str:
        return self.list.currentIndex().data()


@pytest.fixture
def typist(qtbot):
    dialog = AddTodoDialog(known_tags=TAGS)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitExposed(dialog)
    dialog._smart_input.set_focus()
    qtbot.waitUntil(lambda: dialog._smart_input._text_edit.hasFocus())
    yield Typist(dialog)
    dialog._smart_input._tag_list.hide()


class TestTheListOpens:
    @pytest.mark.parametrize("sign", ["@", "#"])
    def test_at_the_first_letter(self, typist, sign):
        typist.type(f"buy milk {sign}")
        assert typist.suggested() == []
        typist.type("h")
        assert typist.suggested() == ["@House", "@home", "@hotel"]
        assert typist.current() == "@House"

    @pytest.mark.parametrize("sheet", ["", get_stylesheet(Theme.LIGHT)], ids=["plain", "theme"])
    def test_below_the_field_where_the_tag_begins(self, typist, sheet):
        """And it stays there. With the theme the text scrolls a little
        in the field while one types."""
        typist.dialog.setStyleSheet(sheet)
        QApplication.processEvents()
        typist.type("buy milk @")
        for letter in "ho":
            typist.type(letter)
            cursor = typist.edit.textCursor()
            cursor.setPosition(len("buy milk "))
            tag = typist.edit.viewport().mapToGlobal(typist.edit.cursorRect(cursor).topLeft())
            field = typist.edit.mapToGlobal(typist.edit.rect().bottomLeft())
            assert (typist.list.x(), typist.list.y()) == (tag.x(), field.y() + 1)

    @pytest.mark.parametrize("text", ["me@h", "h", "@x", "@h ", "@ h"])
    def test_not_where_no_known_tag_is_typed(self, typist, text):
        assert typist.type(text).suggested() == []

    def test_not_for_a_text_that_is_not_typed(self, typist):
        typist.dialog._smart_input.set_text("buy milk @h")
        assert typist.suggested() == []

    def test_not_while_the_text_is_not_the_one_in_use(self, typist):
        typist.edit.clearFocus()
        typist.edit.insertPlainText("buy milk @h")
        assert typist.suggested() == []

    def test_not_without_tags_in_use(self, typist):
        typist.dialog._smart_input.set_known_tags([])
        assert typist.type("@h").suggested() == []


class TestTypingGoesOn:
    def test_and_the_list_follows_it(self, typist):
        typist.type("@ho")
        assert typist.text() == "@ho"
        assert typist.suggested() == ["@House", "@home", "@hotel"]
        typist.type("t")
        assert (typist.text(), typist.suggested()) == ("@hot", ["@hotel"])
        typist.press(Key.Key_Backspace)
        assert (typist.text(), typist.suggested()) == ("@ho", ["@House", "@home", "@hotel"])

    def test_a_space_ends_the_tag(self, typist):
        typist.type("@h pack")
        assert (typist.text(), typist.suggested()) == ("@h pack", [])

    def test_a_tag_typed_in_full_has_nothing_to_suggest(self, typist):
        assert typist.type("@hote").suggested() == ["@hotel"]
        assert typist.type("l").suggested() == []

    def test_the_list_closes_when_the_cursor_leaves_the_tag(self, typist):
        typist.type("a @h")
        assert typist.suggested()
        typist.press(Key.Key_Left, Key.Key_Left)
        assert (typist.text(), typist.suggested()) == ("a @h", [])


class TestTakingATag:
    @pytest.mark.parametrize("key", [Key.Key_Return, Key.Key_Enter, Key.Key_Tab])
    def test_with_the_keyboard(self, typist, key):
        accepted = []
        typist.dialog._smart_input.accepted.connect(lambda: accepted.append(True))
        typist.type("milk @h").press(Key.Key_Down)
        assert typist.current() == "@home"
        typist.press(Key.Key_Down, Key.Key_Up, key)
        assert (typist.text(), typist.suggested()) == ("milk @home ", [])
        assert typist.dialog.isVisible() and not accepted
        assert typist.type("p1").text() == "milk @home p1"

    def test_up_and_down_stop_at_the_ends(self, typist):
        typist.type("@h").press(Key.Key_Up)
        assert typist.current() == "@House"
        typist.press(*[Key.Key_Down] * 5)
        assert typist.current() == "@hotel"

    def test_with_one_click(self, typist):
        typist.type("milk #h")
        model = typist.list.model()
        place = typist.list.visualRect(model.index(2, 0)).center()
        QTest.mouseClick(
            typist.list.viewport(),
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
            place,
        )
        QApplication.processEvents()
        assert (typist.text(), typist.suggested()) == ("milk @hotel ", [])
        assert typist.type("p1").text() == "milk @hotel p1"

    def test_the_pointer_moves_the_choice(self, typist):
        typist.type("@h")
        model = typist.list.model()
        for row in (2, 1):
            place = typist.list.visualRect(model.index(row, 0)).center()
            QTest.mouseMove(typist.list.viewport(), place)
            QApplication.processEvents()
            assert typist.current() == model.index(row, 0).data()

    @pytest.mark.parametrize("theme", [Theme.LIGHT, Theme.DARK])
    def test_one_row_is_colored(self, typist, theme):
        """With the pointer at rest on another row than the one chosen."""
        typist.dialog.setStyleSheet(get_stylesheet(theme))
        typist.list.setStyleSheet(get_stylesheet(theme))
        typist.type("@h")
        places = [typist.list.visualRect(typist.list.model().index(row, 0)) for row in range(3)]
        QTest.mouseMove(typist.list.viewport(), places[2].center())
        QApplication.processEvents()
        typist.press(Key.Key_Up, Key.Key_Up)
        assert typist.current() == "@House"
        image = typist.list.viewport().grab().toImage()
        scale = image.devicePixelRatio()
        # Beside the text, where a row has its background only.
        colors = [
            image.pixelColor(int((p.right() - 3) * scale), int(p.center().y() * scale)).name()
            for p in places
        ]
        assert colors[1] == colors[2] != colors[0]

    def test_inside_the_text(self, typist):
        typist.type("milk  now").press(*[Key.Key_Left] * 4).type("@h").press(Key.Key_Return)
        assert typist.text() == "milk @House now"

    def test_the_rest_of_a_tag_is_replaced(self, typist):
        typist.type("@xome").press(*[Key.Key_Left] * 3, Key.Key_Backspace).type("h")
        typist.press(Key.Key_Down, Key.Key_Return)
        assert typist.text() == "@home "

    def test_undo_takes_it_back(self, typist):
        typist.type("milk @h").press(Key.Key_Return)
        typist.edit.undo()
        assert typist.text() == "milk @h"


class TestEscape:
    def test_it_closes_the_list_and_not_the_dialog(self, typist):
        typist.type("milk @h").press(Key.Key_Escape)
        assert (typist.text(), typist.suggested()) == ("milk @h", [])
        assert typist.dialog.isVisible()
        typist.press(Key.Key_Escape)
        assert not typist.dialog.isVisible()

    def test_return_then_adds_the_task_as_typed(self, typist):
        accepted = []
        typist.dialog._smart_input.accepted.connect(lambda: accepted.append(True))
        typist.type("milk @h").press(Key.Key_Escape, Key.Key_Return)
        assert accepted == [True]


class TestAPauseChangesNothing:
    """The text is read and colored a moment after it is typed, and Qt
    reports that as a change of the text."""

    @pytest.fixture
    def pause(self, qtbot, typist):
        def wait():
            widget = typist.dialog._smart_input
            qtbot.waitUntil(lambda: not widget._debounce_timer.isActive())
            # A pause no longer colors the text over and over. Exercise
            # the same Qt notification explicitly, also after a choice.
            with qtbot.waitSignal(typist.edit.textChanged, timeout=2000):
                widget._highlighter.rehighlight()

        return wait

    def test_the_choice_stays(self, typist, pause):
        typist.type("milk @h")
        pause()
        typist.press(Key.Key_Down)
        pause()
        assert typist.current() == "@home"
        assert typist.press(Key.Key_Return).text() == "milk @home "

    def test_the_choice_of_the_pointer_stays(self, typist, pause):
        typist.type("milk @h")
        place = typist.list.visualRect(typist.list.model().index(2, 0)).center()
        QTest.mouseMove(typist.list.viewport(), place)
        pause()
        assert typist.current() == "@hotel"

    def test_a_closed_list_stays_closed(self, typist, pause):
        typist.type("milk @h").press(Key.Key_Escape)
        pause()
        assert typist.suggested() == []
        assert typist.type("o").suggested() == ["@House", "@home", "@hotel"]


def test_the_list_belongs_to_the_input(qtbot):
    smart_input = SmartInputWidget()
    qtbot.addWidget(smart_input)
    assert smart_input._tag_completer.parent() is smart_input
    assert smart_input._tag_list.accessibleName() == "Tag suggestions"
