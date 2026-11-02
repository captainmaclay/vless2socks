"""▶ / ■ next to a group header in the group tab and the "By groups" view: start / stop the whole group."""

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gui
import proxy_groups
from tests.test_proxy_groups import _buttons
from tests.test_system_profile_gui import _Base


class GroupStartStopTest(_Base):
    def setUp(self):
        super().setUp()
        self.g = proxy_groups.create_group("Finland2")
        self.a = self.add_proxy(1155, "FINLAND 1", system=False)
        self.b = self.add_proxy(1156, "FINLAND 2", system=False)
        for inst in (self.a, self.b):
            inst.set_group_membership(self.g["id"], True)

    def test_header_has_start_and_stop_in_group_tab_and_grouped_view(self):
        for mode in (proxy_groups.group_view_mode(self.g["id"]), proxy_groups.VIEW_GROUPS):
            self.app.overview_view_mode = mode
            self.app.refresh_overview()
            self.app.update_idletasks()
            self.assertEqual(len(_buttons(self.app, "group_start", self.g["id"])), 1, mode)
            self.assertEqual(len(_buttons(self.app, "group_stop", self.g["id"])), 1, mode)
        # no buttons for the profile section (profiles run no processes)
        self.assertEqual(_buttons(self.app, "group_start", proxy_groups.PROFILE_CATEGORY_ID), [])

    def test_start_button_starts_only_stopped_members(self):
        self.b.running = True
        self.app.overview_view_mode = proxy_groups.group_view_mode(self.g["id"])
        self.app.refresh_overview()
        self.app.update_idletasks()
        with mock.patch.object(self.app, "start_proxies_throttled", return_value=1, create=True) as start:
            self.app.overview_view.invoke(_buttons(self.app, "group_start", self.g["id"])[0])
        self.assertEqual(set(start.call_args[0][0]), {self.a, self.b})   # the queue skips running ones itself

    def test_stop_button_stops_running_members(self):
        self.a.running = True
        self.app.overview_view_mode = proxy_groups.group_view_mode(self.g["id"])
        self.app.refresh_overview()
        self.app.update_idletasks()
        with mock.patch.object(gui.ProxyInstance, "stop_async") as stop, \
             mock.patch.object(gui.messagebox, "askyesno") as ask:
            self.app.overview_view.invoke(_buttons(self.app, "group_stop", self.g["id"])[0])
        self.assertEqual(stop.call_count, 1)
        ask.assert_not_called()                                  # no SystemProxy in the group

    def test_stopping_systemproxy_nodes_asks_first(self):
        node = self.add_proxy(1018, "SystemProxy4", system=True)
        node.set_group_membership(self.g["id"], True)
        node.running = self.a.running = True
        members = [self.a, self.b, node]
        with mock.patch.object(gui.ProxyInstance, "stop_async") as stop, \
             mock.patch.object(gui.messagebox, "askyesno", return_value=False) as ask:
            self.assertEqual(self.app.stop_group(members), 0)
        ask.assert_called_once()
        stop.assert_not_called()
        with mock.patch.object(gui.ProxyInstance, "stop_async") as stop, \
             mock.patch.object(gui.messagebox, "askyesno", return_value=True):
            self.assertEqual(self.app.stop_group(members), 2)
        self.assertEqual(stop.call_count, 2)


if __name__ == "__main__":
    unittest.main()
