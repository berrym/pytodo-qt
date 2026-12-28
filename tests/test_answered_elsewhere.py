"""A notification goes once its task was dealt with, here or on another
device, and the other devices hear of it at once (#199).

Two computers, each with its own database, notifier and window methods.
What passes between them is the message a sync sends, merged as a sync
merges it; the clock and the screen are the test's.
"""

from __future__ import annotations

import asyncio
from datetime import date, time, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from PyQt6.QtGui import QUndoCommand

from pytodo_qt.core.list_sharing import data_for_device
from pytodo_qt.core.models import Device, TodoItem, was_moved_by_hand
from pytodo_qt.core.notification_policy import PolicySettings
from pytodo_qt.gui import main_window as main_window_module
from pytodo_qt.gui.main_window import MainWindow

from .computer import DAY, Computer, at

NINE = at(9)
NO_SUMMARY = PolicySettings(summary_enabled=False, lead_enabled=False)


class Screen:
    """In place of the banners: what is shown, and the notices that leave
    by themselves."""

    def __init__(self) -> None:
        self.reminders: dict[str, str] = {}
        self.notices: list[tuple[str, str]] = []

    def show(self, title, body, *, tag=None, **_options) -> None:
        if tag is None:
            self.notices.append((title, body))
        else:
            self.reminders[tag] = title

    def dismiss_tagged(self, tag: str) -> None:
        self.reminders.pop(tag, None)


class Machine(Computer):
    """A computer with a screen, which can sync."""

    def __init__(self, clock, path, name: str) -> None:
        super().__init__(clock, path)
        self.name = name
        self.settings = NO_SUMMARY
        self.focused = False
        self.screen = Screen()
        window = self.window
        window._notifier = None
        window._notification_manager = self.screen
        window._actionable = []
        window._arriving = []
        window._ACTIONABLE_KEPT = MainWindow._ACTIONABLE_KEPT
        window._web_server = None
        window._auto_scheduler = MagicMock()
        window._on_auto_push = MagicMock()
        for method in (
            "_deliver_task_notification",
            "_actions_for",
            "_notify",
            "_notify_actionable",
            "_show_actionable",
            "_withdraw_actionable",
            "_forget_actionable",
            "_reminder_tags",
            "_settle_reminders",
            "_after_change_here",
            "_on_undo_index_changed",
            "_merge_sync_data_internal",
        ):
            setattr(window, method, getattr(MainWindow, method).__get__(window))
        window._task_notifier._deliver = window._deliver_task_notification
        window._task_notifier._focus_active = lambda: self.focused
        window._undo_stack.indexChanged.connect(lambda _index: window._on_undo_index_changed())

    @property
    def pushed_at_once(self) -> int:
        return self.window._on_auto_push.call_count

    def item(self, item_id) -> TodoItem:
        return next(
            lst.items[item_id]
            for lst in self.window._database.lists.values()
            if item_id in lst.items
        )

    def change(self, item_id, how) -> None:
        """Change a task as a person does, by a step of the undo stack."""
        item = self.item(item_id)
        how(item)
        item.updated_at = int(self.clock.now.timestamp() * 1000) + 1000
        self.window._undo_stack.push(QUndoCommand())

    def takes_from(self, other: Machine) -> None:
        sent = data_for_device(other.window._database, other.window._storage, self.name)
        self.window._merge_sync_data_internal(sent, other.name, other.name)


async def settled() -> None:
    for _ in range(8):
        await asyncio.sleep(0)


@pytest.fixture
def auto_sync(monkeypatch):
    """The setting to sync with trusted devices by itself, on."""
    discovery = SimpleNamespace(auto_sync_trusted=True)
    monkeypatch.setattr(
        main_window_module, "get_config", lambda: SimpleNamespace(discovery=discovery)
    )
    return discovery


@pytest.fixture
def machines(clock, qtbot, tmp_path, auto_sync):
    """A Mac and a laptop that know each other."""
    clock.now = NINE
    mac = Machine(clock, tmp_path / "mac.db", "mac")
    laptop = Machine(clock, tmp_path / "laptop.db", "laptop")
    for one, other in ((mac, laptop), (laptop, mac)):
        one.window._storage.save_device(
            Device(name=other.name, fingerprint=other.name, trust_level="trusted")
        )
    yield mac, laptop
    for machine in (mac, laptop):
        # It signals once more when it goes.
        machine.window._undo_stack.indexChanged.disconnect()
        machine.window._storage.close()


async def reminded(mac: Machine, laptop: Machine, due=NINE, **fields) -> TodoItem:
    """A task both machines have just given a notification about."""
    values = {"recurrence_type": None, "recurrence_interval": 1, **fields}
    item = mac.every(1, due, "Lock up", **values)
    laptop.takes_from(mac)
    for machine in (mac, laptop):
        machine.tick()
    await settled()
    for machine in (mac, laptop):
        assert machine.screen.reminders == {str(item.id): "Lock up"}
    return item


def done(item: TodoItem) -> None:
    item.set_complete(True)


def deleted(item: TodoItem) -> None:
    item.deleted = True


def to(due_date: date | None, due_time: time | None = None, **fields):
    def move(item: TodoItem) -> None:
        item.due_date, item.due_time = due_date, due_time
        for name, value in fields.items():
            setattr(item, name, value)

    return move


def renamed(item: TodoItem) -> None:
    item.reminder = "Lock the shed"


def made_urgent(item: TodoItem) -> None:
    item.priority = 1


TOMORROW = DAY + timedelta(days=1)
DEALT_WITH = [
    pytest.param(done, "is done", "", id="done"),
    pytest.param(deleted, "was deleted", "", id="deleted"),
    pytest.param(to(DAY, time(17)), "was moved", "Now due today at 17:00\n", id="later today"),
    pytest.param(to(DAY, time(8)), "was moved", "Now due today at 08:00\n", id="earlier"),
    pytest.param(
        to(TOMORROW, time(9)), "was moved", "Now due tomorrow at 09:00\n", id="tomorrow at a time"
    ),
    pytest.param(to(TOMORROW), "was moved", "Now due tomorrow\n", id="tomorrow"),
    pytest.param(
        to(TOMORROW, due_time_block="late_evening"),
        "was moved",
        "Now due tomorrow, late evening\n",
        id="a part of the day",
    ),
    pytest.param(
        to(date(2026, 12, 3), time(9)), "was moved", "Now due on Thu, Dec 03 at 09:00\n", id="a day"
    ),
    pytest.param(
        to(date(2027, 1, 5)), "was moved", "Now due on Jan 05, 2027\n", id="a day of next year"
    ),
    pytest.param(
        to(TOMORROW, time(9), due_time_end=time(10)),
        "was moved",
        "Now starts tomorrow at 09:00\n",
        id="an event",
    ),
    pytest.param(to(None), "was moved", "No due date now\n", id="no date"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("how", "became", "due_now"), DEALT_WITH)
async def test_both_notifications_go_and_the_other_machine_says_why(machines, how, became, due_now):
    mac, laptop = machines
    item = await reminded(mac, laptop)
    laptop.change(item.id, how)
    await settled()
    assert (laptop.screen.reminders, laptop.screen.notices) == ({}, [])
    assert laptop.pushed_at_once == 1
    mac.takes_from(laptop)
    await settled()
    assert mac.screen.reminders == {}
    assert mac.screen.notices == [(f'"Lock up" {became}', f"{due_now}This came from laptop")]
    # What came from another device is not sent on.
    assert mac.pushed_at_once == 0
    mac.takes_from(laptop)
    laptop.change(item.id, made_urgent)
    await settled()
    assert len(mac.screen.notices) == laptop.pushed_at_once == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("how", [renamed, made_urgent])
async def test_another_change_leaves_the_notification(machines, how):
    mac, laptop = machines
    item = await reminded(mac, laptop)
    laptop.change(item.id, how)
    mac.takes_from(laptop)
    await settled()
    for machine in machines:
        assert machine.screen.reminders == {str(item.id): "Lock up"}
        assert (machine.screen.notices, machine.pushed_at_once) == ([], 0)


@pytest.mark.asyncio
async def test_the_name_is_the_one_the_notification_had(machines):
    mac, laptop = machines
    item = await reminded(mac, laptop)
    laptop.change(item.id, renamed)
    laptop.change(item.id, done)
    mac.takes_from(laptop)
    await settled()
    assert mac.screen.notices == [('"Lock up" is done', "This came from laptop")]


@pytest.mark.asyncio
async def test_a_long_name_leaves_room_for_what_became_of_the_task(machines):
    """A title is cut at its end, so the name is cut before that, and the
    whole of it comes below."""
    mac, laptop = machines
    name = "Water the plants on the balcony and in the kitchen"
    item = mac.every(1, NINE, name, recurrence_type=None)
    laptop.takes_from(mac)
    mac.tick()
    await settled()
    laptop.change(item.id, to(TOMORROW))
    mac.takes_from(laptop)
    await settled()
    assert mac.screen.notices == [
        ('"Water the plants on…" was moved', f"{name}\nNow due tomorrow\nThis came from laptop")
    ]


@pytest.mark.asyncio
async def test_a_notification_kept_for_the_start_is_not_shown_after_that(machines):
    """The window was still being made when the laptop's data came in."""
    mac, laptop = machines
    item = mac.every(1, NINE, "Lock up", recurrence_type=None)
    laptop.takes_from(mac)
    mac.screen.show = MagicMock()
    mac.window._kept_for_start = []
    mac.tick()
    assert len(mac.window._kept_for_start) == 1
    laptop.change(item.id, done)
    mac.takes_from(laptop)
    mac.window._look_after_start()
    await settled()
    mac.screen.show.assert_not_called()


@pytest.mark.asyncio
async def test_a_list_deleted_takes_the_notifications_of_its_tasks(machines):
    mac, laptop = machines
    await reminded(mac, laptop)
    theirs = laptop.window._database.lists[mac.list.id]
    theirs.deleted = True
    theirs.updated_at = mac.list.updated_at + 1000
    mac.takes_from(laptop)
    await settled()
    assert mac.screen.reminders == {}
    assert mac.screen.notices == [('"Lock up" was deleted', "This came from laptop")]


@pytest.mark.asyncio
async def test_a_press_on_done_goes_out_at_once(machines):
    mac, laptop = machines
    item = await reminded(mac, laptop)
    target = laptop.window._task_notifier._unanswered[item.id][0]
    laptop.window._forget_actionable(str(item.id))
    laptop.window._on_notification_action("done", target)
    assert laptop.pushed_at_once == 1
    mac.takes_from(laptop)
    await settled()
    assert mac.screen.notices == [('"Lock up" is done', "This came from laptop")]


@pytest.mark.asyncio
@pytest.mark.parametrize("on", [True, False])
async def test_at_once_only_where_devices_sync_by_themselves(machines, auto_sync, on):
    mac, laptop = machines
    auto_sync.auto_sync_trusted = on
    item = await reminded(mac, laptop)
    laptop.change(item.id, done)
    await settled()
    assert laptop.pushed_at_once == on
    assert laptop.screen.reminders == {}


@pytest.mark.asyncio
async def test_a_notification_closed_before_leaves_nothing_to_say(machines):
    """Closed on both: no notice there, but the tick still goes out at once."""
    mac, laptop = machines
    item = await reminded(mac, laptop)
    for machine in machines:
        machine.window._forget_actionable(str(item.id))
        machine.screen.reminders.clear()
    laptop.change(item.id, done)
    assert laptop.pushed_at_once == 1
    mac.takes_from(laptop)
    await settled()
    assert mac.screen.notices == []


@pytest.mark.asyncio
async def test_a_task_nobody_was_reminded_of_waits_for_the_delay(machines):
    mac, _laptop = machines
    item = mac.every(1, at(17), "Later", recurrence_type=None)
    mac.tick()
    mac.change(item.id, done)
    assert mac.pushed_at_once == 0
    mac.window._auto_scheduler.notify_change.assert_called_once_with()


@pytest.mark.asyncio
async def test_a_task_out_of_a_notification_about_many_goes_out_at_once(machines):
    mac, _laptop = machines
    items = [mac.every(1, NINE, f"Task {n}", recurrence_type=None) for n in range(4)]
    mac.tick()
    await settled()
    assert mac.screen.reminders == {}
    mac.change(items[0].id, done)
    assert mac.pushed_at_once == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("held_by", ["quiet hours", "a focus session"])
async def test_a_notice_does_not_interrupt(machines, clock, held_by):
    mac, laptop = machines
    item = await reminded(mac, laptop)
    if held_by == "quiet hours":
        clock.now = at(23)
    else:
        mac.focused = True
    laptop.change(item.id, done)
    mac.takes_from(laptop)
    await settled()
    assert (mac.screen.reminders, mac.screen.notices) == ({}, [])


@pytest.mark.asyncio
async def test_a_device_without_a_name(machines):
    mac, laptop = machines
    item = await reminded(mac, laptop)
    mac.change(item.id, renamed)
    mac.item(item.id).complete = True
    mac.window._settle_reminders(came_from="")
    await settled()
    assert mac.screen.notices == [('"Lock up" is done', "This came from another device")]


@pytest.mark.asyncio
async def test_a_notification_on_its_way_is_taken_away_when_it_arrives(machines):
    """An operating system takes a moment to show one."""
    mac, laptop = machines
    item = mac.every(1, NINE, "Lock up", recurrence_type=None)
    laptop.takes_from(mac)
    shown, taken_away = asyncio.Event(), []

    async def send(**_options) -> str:
        await shown.wait()
        return "number 7"

    async def clear(identifier: str) -> None:
        taken_away.append(identifier)

    mac.tick()
    mac.window._notifier = SimpleNamespace(send=send, clear=clear)
    mac.window._OS_BUTTONS = MainWindow._OS_BUTTONS
    mac.window._notify = AsyncMock()
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(main_window_module, "sys", SimpleNamespace(platform="linux"))
        await settled()
        assert mac.window._arriving == [str(item.id)]
        laptop.change(item.id, done)
        mac.takes_from(laptop)
        await settled()
        assert taken_away == []
        shown.set()
        await settled()
    assert taken_away == ["number 7"]
    assert (mac.window._actionable, mac.window._arriving) == ([], [])
    mac.window._notify.assert_awaited_once_with('"Lock up" is done', "This came from laptop")


# --- Repeating tasks ---

EVENING = at(21, 55)
DAILY = {"recurrence_type": "daily"}


@pytest.mark.asyncio
async def test_a_daily_task_that_moves_on_by_itself_keeps_its_notification(machines, clock):
    """Nobody has answered it. Done elsewhere the next morning, it goes."""
    mac, laptop = machines
    clock.now = EVENING
    item = await reminded(mac, laptop, EVENING, **DAILY)
    clock.now = at(0, 1, day=1)
    laptop.tick()
    mac.takes_from(laptop)
    mac.tick()
    await settled()
    assert mac.item(item.id).due_date == TOMORROW
    assert mac.screen.reminders == {str(item.id): "Lock up"}
    assert (mac.screen.notices, mac.pushed_at_once) == ([], 0)

    clock.now = at(8, 0, day=1)
    target = laptop.window._task_notifier._unanswered[item.id][0]
    laptop.window._on_notification_action("done", target)
    laptop.item(item.id).updated_at = int(clock.now.timestamp() * 1000)
    assert laptop.pushed_at_once == 1
    mac.takes_from(laptop)
    await settled()
    assert mac.screen.reminders == {}
    assert mac.screen.notices == [('"Lock up" is done', "This came from laptop")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("repeats", "later"),
    [
        (DAILY, at(0, 1, day=1)),
        ({"recurrence_type": "minutely", "recurrence_interval": 25}, at(22, 20)),
    ],
    ids=["daily", "by the minute"],
)
async def test_a_count_from_another_device_does_not_look_like_a_move(
    machines, clock, repeats, later
):
    """The laptop counted fewer missed ones than the Mac had."""
    mac, laptop = machines
    clock.now = EVENING
    item = await reminded(mac, laptop, EVENING, **repeats, missed_recurrences=5)
    laptop.item(item.id).missed_recurrences = 2
    clock.now = later
    laptop.tick()
    mac.takes_from(laptop)
    await settled()
    assert mac.item(item.id).missed_recurrences == 3
    assert mac.screen.reminders == {str(item.id): "Lock up"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("days", "said"),
    [
        (1, "Now due tomorrow at 21:55"),
        (3, "Now due on Sun, Nov 15 at 21:55"),
    ],
)
async def test_a_daily_task_moved_by_hand_loses_its_notification(machines, clock, days, said):
    mac, laptop = machines
    clock.now = EVENING
    item = await reminded(mac, laptop, EVENING, **DAILY)
    laptop.change(item.id, to(DAY + timedelta(days=days), EVENING.time()))
    mac.takes_from(laptop)
    await settled()
    assert mac.screen.reminders == {}
    assert mac.screen.notices == [('"Lock up" was moved', f"{said}\nThis came from laptop")]


@pytest.mark.asyncio
async def test_a_task_by_the_minute(machines, clock):
    """It moves on by itself, and its next notification takes the place of
    the last. Done on the laptop, the one on the Mac goes."""
    mac, laptop = machines
    item = await reminded(mac, laptop, recurrence_type="minutely", recurrence_interval=25)
    clock.now = at(9, 25)
    for machine in machines:
        machine.tick()
    mac.takes_from(laptop)
    await settled()
    assert mac.screen.reminders == {str(item.id): "Lock up"}
    laptop.change(item.id, lambda task: (done(task), setattr(task, "recurrence_count", 1)))
    mac.takes_from(laptop)
    await settled()
    assert (mac.screen.reminders, mac.pushed_at_once) == ({}, 0)
    assert mac.screen.notices == [('"Lock up" is done', "This came from laptop")]


def test_an_occurrence_of_another_time_was_moved_by_hand():
    item = TodoItem(
        reminder="Lock up", due_date=DAY, due_time=time(17), recurrence_type="daily", updated_at=0
    )
    assert not was_moved_by_hand(item, at(17), at(17), 0)
    assert was_moved_by_hand(item, at(9), at(17), 0)
    assert was_moved_by_hand(item, at(17, day=-1), at(17), 0)
    item.missed_recurrences = 1
    assert not was_moved_by_hand(item, at(17, day=-1), at(17), 0)


# --- Where changes come in ---


def test_a_change_from_the_web_page_counts_as_made_here():
    window = MagicMock()
    MainWindow._web_save_and_refresh(window)
    window._after_change_here.assert_called_once_with()


@pytest.mark.parametrize("handler", ["_on_peer_sync_received", "_on_device_sync_received"])
def test_a_sync_from_a_dialog_names_its_device(handler):
    window = MagicMock()
    getattr(MainWindow, handler)(window, b"", "laptop")
    window._settle_reminders.assert_called_once_with(came_from="laptop")


@pytest.mark.parametrize("accepted", [True, False])
def test_new_settings_settle_what_they_change(monkeypatch, accepted):
    dialog = MagicMock()
    dialog.return_value.exec.return_value = dialog.DialogCode.Accepted if accepted else None
    monkeypatch.setattr(main_window_module, "SettingsDialog", dialog)
    window = MagicMock(_restart_pending=False)
    MainWindow._on_settings(window)
    # Without a device's name: it is not to say that one did it.
    assert window._settle_reminders.call_args_list == ([call()] if accepted else [])


@pytest.mark.asyncio
async def test_a_time_block_set_to_begin_later_is_not_laid_to_a_device(machines):
    """The setting is the Mac's own, and settles the notification there."""
    mac, laptop = machines
    fields = {"due_time": None, "due_time_block": "morning"}
    mac.settings = laptop.settings = PolicySettings(summary_enabled=False)
    item = mac.every(1, NINE, "Lock up", recurrence_type=None, **fields)
    laptop.takes_from(mac)
    blocks = mac.window._task_notifier._time_blocks()
    start = blocks.block_range("morning")[0]
    mac.clock.now = at(start // 60, start % 60) - timedelta(minutes=5)
    mac.tick()
    await settled()
    assert mac.screen.reminders == {str(item.id): "Lock up"}
    later = SimpleNamespace(block_range=lambda _name: (start + 60, start + 240))
    mac.window._task_notifier._time_blocks = lambda: later
    assert mac.window._settle_reminders()
    mac.takes_from(laptop)
    await settled()
    assert (mac.screen.reminders, mac.screen.notices, mac.pushed_at_once) == ({}, [], 0)
