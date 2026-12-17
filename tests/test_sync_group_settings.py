"""Which devices a list syncs with stays as it was set."""

from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from PyQt6.QtWidgets import QMessageBox

from pytodo_qt.core.database import SCHEMA_VERSION, DatabaseStorage
from pytodo_qt.core.models import (
    Database,
    create_device,
    create_pending_sync,
    create_sync_group,
    create_todo_item,
    create_todo_list,
)
from pytodo_qt.gui.device_approvals import DeviceApprovals
from pytodo_qt.gui.dialogs.device_manager import DeviceManagerDialog
from pytodo_qt.gui.dialogs.list_sync_settings import ListSyncSettingsDialog
from pytodo_qt.gui.main_window import MainWindow


@pytest.fixture
def world(tmp_path):
    """Two devices, the laptop in the group "Work", and a list of that group."""
    storage = DatabaseStorage(tmp_path / "test.db")
    database = Database()
    plans = create_todo_list("Plans")
    plans.add_item(create_todo_item("Budget"))
    database.add_list(plans)
    storage.save_database(database)

    laptop, tablet = create_device("laptop-key", "Laptop"), create_device("tablet-key", "Tablet")
    work, home = create_sync_group("Work"), create_sync_group("Home")
    for device in (laptop, tablet):
        storage.save_device(device)
    for group in (work, home):
        storage.save_sync_group(group)
    storage.add_device_to_group(laptop.id, work.id)
    storage.set_groups_for_list(plans.id, {work.id})

    yield SimpleNamespace(
        storage=storage,
        database=database,
        plans=plans,
        laptop=laptop,
        tablet=tablet,
        work=work,
        home=home,
        devices=lambda: {
            device.name
            for device in storage.get_all_devices()
            if plans.id not in storage.get_withheld_list_ids(device.id)
        },
    )
    storage.close()


class TestGroupsOfAList:
    def test_three_states(self, world):
        storage, plans = world.storage, world.plans
        assert storage.get_groups_for_list(plans.id) == {world.work.id}
        assert world.devices() == {"Laptop"}

        storage.set_groups_for_list(plans.id, None)
        assert storage.get_groups_for_list(plans.id) is None
        assert world.devices() == {"Laptop", "Tablet"}

        storage.set_groups_for_list(plans.id, ())
        assert storage.get_groups_for_list(plans.id) == set()
        assert world.devices() == set()

    def test_new_groups_replace_the_old(self, world):
        world.storage.set_groups_for_list(world.plans.id, [world.home.id, world.home.id])
        assert world.storage.get_groups_for_list(world.plans.id) == {world.home.id}
        assert world.devices() == set()
        world.storage.add_device_to_group(world.tablet.id, world.home.id)
        assert world.devices() == {"Tablet"}

    def test_a_failed_change_changes_nothing(self, world):
        with pytest.raises(Exception, match="FOREIGN KEY"):
            world.storage.set_groups_for_list(world.plans.id, {UUID(int=1)})
        assert world.storage.get_groups_for_list(world.plans.id) == {world.work.id}

    def test_a_private_list_goes_to_no_device(self, world):
        world.storage.set_groups_for_list(world.plans.id, None)
        world.plans.private = True
        world.storage.save_list(world.plans)
        assert world.devices() == set()

    def test_a_deleted_list_goes_where_it_went_before(self, world):
        """Otherwise it would stay there."""
        before = world.devices()
        world.plans.deleted = True
        world.storage.save_list(world.plans)
        assert world.devices() == before != set()

    def test_deleting_the_last_group(self, world):
        world.storage.delete_sync_group(world.work.id)
        assert world.storage.get_groups_for_list(world.plans.id) == set()
        assert world.devices() == set()

    def test_clear(self, world):
        world.storage.clear()
        assert world.storage.get_groups_for_list(world.plans.id) is None


class TestSavingLosesNothing:
    def test_the_lists(self, world):
        world.plans.name = "Plans 2027"
        for _ in range(2):
            world.storage.save_database(world.database)
        assert world.devices() == {"Laptop"}
        saved = world.storage.get_list(world.plans.id)
        assert (saved.name, len(saved.items)) == ("Plans 2027", 1)

    def test_every_field_of_a_list_is_updated(self, world):
        plans = world.plans
        plans.name, plans.created_at, plans.updated_at = "New", 11, 12
        plans.deleted = plans.private = True
        plans.board_columns, plans.wip_limits = ["A", "B"], {"A": 3}
        world.storage.save_list(plans)
        saved = world.storage.get_list(plans.id)
        saved.items = plans.items
        assert saved == plans

    def test_a_device(self, world):
        laptop = world.laptop
        pending = create_pending_sync(laptop.id, [world.plans.id])
        world.storage.save_pending_sync(pending)
        laptop.fingerprint, laptop.name, laptop.trust_level = "new-key", "Work laptop", "trusted"
        laptop.first_seen, laptop.last_seen, laptop.last_address = 11, 12, "10.0.0.2:5364"
        laptop.approved = True
        world.storage.save_device(laptop)
        assert world.storage.get_device(laptop.id) == laptop
        assert [g.name for g in world.storage.get_groups_for_device(laptop.id)] == ["Work"]
        assert [p.id for p in world.storage.get_pending_syncs_for_device(laptop.id)] == [pending.id]

    def test_a_connection(self, world):
        """The device is recorded as seen each time it connects."""
        DeviceApprovals(world.storage).seen("laptop-key", "10.0.0.2:5364")
        assert world.storage.get_device(world.laptop.id).last_address == "10.0.0.2:5364"
        assert world.devices() == {"Laptop"}

    def test_a_second_record_of_a_known_key(self, world):
        world.laptop.trust_level = "blocked"
        world.storage.save_device(world.laptop)
        again = create_device("laptop-key", "Somebody")
        again.last_seen, again.last_address = 99, "10.0.0.9:5364"
        world.storage.save_device(again)
        kept = world.storage.get_device_by_fingerprint("laptop-key")
        assert (kept.id, kept.name, kept.trust_level) == (world.laptop.id, "Laptop", "blocked")
        assert (kept.last_seen, kept.last_address) == (99, "10.0.0.9:5364")
        assert world.storage.get_device(again.id) is None
        assert [g.name for g in world.storage.get_groups_for_device(kept.id)] == ["Work"]

    def test_a_group(self, world):
        work = world.work
        work.name, work.created_at, work.updated_at = "Office", 11, 12
        world.storage.save_sync_group(work)
        assert world.storage.get_sync_group(work.id) == work
        assert [d.name for d in world.storage.get_devices_in_group(work.id)] == ["Laptop"]
        assert world.devices() == {"Laptop"}


class TestFilesOfOtherVersions:
    def test_a_file_of_the_version_before(self, world):
        storage = world.storage
        everywhere = create_todo_list("Groceries")
        storage.save_list(everywhere)
        storage.connection.execute("DROP TABLE selected_group_lists")
        storage.set_schema_version(29)
        storage.close()
        storage.open()
        assert storage.get_schema_version() == SCHEMA_VERSION
        assert storage.get_groups_for_list(world.plans.id) == {world.work.id}
        assert storage.get_groups_for_list(everywhere.id) is None

    def test_an_earlier_version_saved_the_list(self, world):
        """It replaces the row, and the groups go with it. Not the mark."""
        storage = world.storage
        storage.connection.execute(
            "INSERT OR REPLACE INTO lists (id, name, created_at, updated_at) VALUES (?, 'P', 1, 1)",
            (str(world.plans.id),),
        )
        storage.close()
        storage.open()
        assert storage.get_groups_for_list(world.plans.id) == set()
        assert world.devices() == set()

    def test_an_earlier_version_added_a_group(self, world):
        """It knows of no mark, and the file has this version's number already."""
        storage = world.storage
        storage.set_groups_for_list(world.plans.id, None)
        storage.connection.execute(
            "INSERT INTO list_sync_rules (list_id, group_id) VALUES (?, ?)",
            (str(world.plans.id), str(world.work.id)),
        )
        storage.close()
        storage.open()
        assert world.devices() == {"Laptop"}
        storage.delete_sync_group(world.work.id)
        assert world.devices() == set()


class TestSyncSettingsDialog:
    @pytest.fixture
    def dialog(self, world, qtbot):
        def make():
            dialog = ListSyncSettingsDialog(None, world.plans, world.storage)
            qtbot.addWidget(dialog)
            return dialog

        return make

    @staticmethod
    def _ticked(dialog):
        return {cb.text().split(" (")[0] for cb in dialog._group_checkboxes if cb.isChecked()}

    def test_selected_groups_with_none_ticked(self, world, dialog):
        first = dialog()
        for checkbox in first._group_checkboxes:
            checkbox.setChecked(False)
        assert "not sync to any" in first._preview_label.text()
        first._on_save()
        assert world.devices() == set()
        again = dialog()
        assert again._selected_groups_radio.isChecked()
        assert self._ticked(again) == set()

    def test_saved_and_shown_again(self, world, dialog):
        first = dialog()
        assert first._selected_groups_radio.isChecked()
        assert self._ticked(first) == {"Work"}
        first._all_devices_radio.setChecked(True)
        first._on_save()
        assert world.devices() == {"Laptop", "Tablet"}
        second = dialog()
        assert second._all_devices_radio.isChecked()
        second._selected_groups_radio.setChecked(True)
        next(c for c in second._group_checkboxes if c.text().startswith("Home")).setChecked(True)
        second._on_save()
        assert world.storage.get_groups_for_list(world.plans.id) == {world.home.id}

    def test_private_and_back(self, world, dialog):
        """ "Toggle Private" makes a list public again without this dialog."""
        first = dialog()
        first._private_radio.setChecked(True)
        first._on_save()
        world.storage.save_list(world.plans)
        assert world.plans.private
        assert world.devices() == set()
        again = dialog()
        assert again._private_radio.isChecked()
        assert self._ticked(again) == {"Work"}
        world.plans.toggle_private()
        world.storage.save_list(world.plans)
        assert world.devices() == {"Laptop"}

    def test_the_groups_are_set_before_the_list_is_public(self, world, dialog):
        world.plans.private = True
        private_then = []
        set_groups = world.storage.set_groups_for_list
        world.storage.set_groups_for_list = lambda *args: (
            private_then.append(world.plans.private),
            set_groups(*args),
        )
        shown = dialog()
        shown._selected_groups_radio.setChecked(True)
        shown._on_save()
        assert private_then == [True]
        assert not world.plans.private

    @pytest.mark.parametrize(
        ("groups", "said"),
        [(None, "all devices"), (["work"], "selected groups"), ([], "no device")],
    )
    def test_the_message_says_what_was_set(self, world, monkeypatch, groups, said):
        from pytodo_qt.gui import main_window

        dialog = MagicMock()
        dialog.exec.return_value = ListSyncSettingsDialog.DialogCode.Accepted
        dialog.get_updated_list.return_value = world.plans
        kind = MagicMock(return_value=dialog, DialogCode=ListSyncSettingsDialog.DialogCode)
        monkeypatch.setattr(main_window, "ListSyncSettingsDialog", kind)
        world.storage.set_groups_for_list(
            world.plans.id, groups and [getattr(world, name).id for name in groups]
        )
        world.database.set_active_list(world.plans.id)
        window = MagicMock(_storage=world.storage, _database=world.database)
        window.tr = str
        MainWindow._on_list_sync_settings(window)
        assert said in window.status_bar_widget.show_message.call_args.args[0]


class TestDeletingAGroup:
    @pytest.mark.parametrize("case", ["only", "another group", "private", "deleted"])
    def test_it_names_the_lists_left_without_a_device(self, world, qtbot, monkeypatch, case):
        if case == "another group":
            world.storage.set_groups_for_list(world.plans.id, {world.work.id, world.home.id})
        world.plans.private = case == "private"
        world.plans.deleted = case == "deleted"
        world.storage.save_list(world.plans)
        dialog = DeviceManagerDialog(None, world.database, world.storage)
        qtbot.addWidget(dialog)
        asked = []

        def question(*args):
            asked.append(args[2])
            return QMessageBox.StandardButton.No

        monkeypatch.setattr(QMessageBox, "question", question)
        dialog._selected_group_id = world.work.id
        dialog._on_delete_group()
        assert ("no device: Plans." in asked[0]) is (case == "only")
        assert world.storage.get_sync_group(world.work.id) is not None
