# SPDX-License-Identifier: GPL-3.0-only
"""No phone, credentials or local ADB server needed for these tests."""
import threading
import unittest
from unittest.mock import patch

import charge
import wireless as wifi
from tests.test_ui_and_export import _pump, HAS_PYSIDE6

IP = "192.168.3.12"
PAIR = IP + ":31111"
END = IP + ":36666"
NAME = "adb-example-AbCd12"
ALIAS = NAME + wifi.TLS
ONLINE = {"serial": ALIAS, "state": "device", "model": "Sample", "server_port": wifi.PORT}
LINK = wifi.Service(NAME, False, END)


class Protocol(unittest.TestCase):
    def setUp(self):
        self.client = wifi.Client("adb")

    def test_input_rejects_ambiguous_or_invalid_addresses(self):
        self.assertEqual(wifi.address(" 192.168.3.12：36666 "), END)
        self.assertEqual(wifi.address("[fd00::2]:5555"), "[fd00::2]:5555")
        for bad in ("", "1.2.3.4:0", "1.2.3.4:65536", "-s", "host:123", "0.0.0.0:22",
                    "127.0.0.1:5037", "adb connect " + END, END + " && dir"):
            with self.assertRaises(wifi.WirelessError):
                wifi.address(bad)
        with self.assertRaises(wifi.WirelessError):
            self.client.pair_code(PAIR, "1234", print)

    def test_mdns_parse_and_duplicate_records(self):
        line = f"{NAME}\t_adb-tls-connect._tcp\t{END}\n"
        services = wifi.parse_services("List of discovered mdns services\n" + line*2 +
                                       f"studio-x _adb-tls-pairing._tcp. {PAIR}\n"
                                       "junk _adb-tls-connect._tcp :66666\n"
                                       "other _printer._tcp 192.168.3.1:9999")
        self.assertEqual(services, [LINK, wifi.Service("studio-x", True, PAIR)])

    def test_pair_code_passed_on_stdin_and_port_switch(self):
        success = (0, f"Successfully paired to {PAIR} [guid={NAME}]".encode(), b"")
        c = self.client
        with patch.object(c.adb, "_execute", return_value=success) as run, \
             patch.object(c, "services", return_value=[wifi.Service("x", True, PAIR), LINK]), \
             patch.object(c, "devices", return_value=[]), \
             patch.object(c, "connect", return_value=END) as connect:
            self.assertEqual(c.pair_code(PAIR, "012345", lambda _: None), END)
            self.assertEqual(run.call_args.args[0], ["adb", "-P", str(wifi.PORT), "pair", PAIR])
            self.assertEqual(run.call_args.kwargs["stdin_data"], b"012345\n")
            connect.assert_called_once_with(END, NAME)

    def test_pair_errors_hide_secrets(self):
        with patch.object(self.client.adb, "_execute", return_value=(1, b"", b"bad code 012345")):
            with self.assertRaises(wifi.WirelessError) as error:
                self.client.pair_code(PAIR, "012345", print)
            self.assertNotIn("012345", str(error.exception))

    def test_qr_only_accepts_its_own_service(self):
        c = self.client
        with patch.object(c, "services", return_value=[LINK, wifi.Service("studio-other", True, END),
                                                        wifi.Service("studio-match", True, PAIR)]), \
             patch.object(c, "_pair", return_value=NAME) as pair, \
             patch.object(c, "devices", return_value=[ONLINE]):
            self.assertEqual(c.pair_qr("studio-match", "example", lambda _: None), ALIAS)
            pair.assert_called_once_with(PAIR, "example")
        self.assertNotEqual(wifi.qr_credentials(), wifi.qr_credentials())

    def test_paired_without_connection_does_not_select_unrelated_device(self):
        c = self.client
        with patch.object(c, "_pair", return_value="other"), patch.object(c, "pause"), \
             patch.object(c, "services", return_value=[LINK]), patch.object(c, "devices", return_value=[ONLINE]), \
             patch.object(c, "connect") as connect:
            with self.assertRaises(wifi.PairedOnly):
                c.pair_code(PAIR, "012345", lambda _: None)
            connect.assert_not_called()

    def test_adb_zero_exit_without_online_device(self):
        c = self.client
        with patch.object(c, "devices", return_value=[dict(ONLINE, state="offline")]), \
             patch.object(c.adb, "run", return_value=(0, "failed: refused (10061)", "")):
            with self.assertRaisesRegex(wifi.WirelessError, "拒绝"):
                c.connect(END, NAME)

    def test_all_devices_includes_usb_claimed_by_shared_server(self):
        out = ("List of devices attached\n"
               "TESTUSB000000001\tdevice product:PACM00 model:PACM00 device:PACM00 transport_id:1\n"
               f"{ALIAS}\tdevice product:Sample model:Sample device:Sample transport_id:2\n")
        with patch.object(self.client.adb, "run", return_value=(0, out, "")):
            all_devices = self.client.all_devices()
            self.assertEqual({d["serial"] for d in all_devices}, {"TESTUSB000000001", ALIAS})
            self.assertTrue(all(d["server_port"] == wifi.PORT for d in all_devices))
            self.assertEqual([d["serial"] for d in self.client.devices()], [ALIAS])

    def test_manual_connection_when_multicast_is_blocked(self):
        c = self.client
        with patch.object(c, "services", side_effect=wifi.WirelessError), \
             patch.object(c, "devices", side_effect=[[], [dict(ONLINE, serial=END)]]), \
             patch.object(c.adb, "run", return_value=(0, "connected", "")) as run:
            self.assertEqual(c.connect(END), END)
            run.assert_called_once_with(["connect", END], timeout=15)

    def test_only_targeted_wireless_disconnect(self):
        c = self.client
        with patch.object(c, "devices", side_effect=[[ONLINE], []]), \
             patch.object(c.adb, "run") as run:
            for serial in ("", "USB-111", "emulator-5554"):
                with self.assertRaises(wifi.WirelessError):
                    c.disconnect(serial)
            self.assertTrue(c.disconnect(ALIAS))
            run.assert_called_once_with(["disconnect", ALIAS], timeout=6)

    def test_usb_history_unchanged_and_same_wireless_phone(self):
        props = {"ro.serialno": "TEST1234", "ro.product.model": "Sample"}
        usb = charge._device_dict_from_props("TEST1234", props)
        self.assertNotIn("history_serial", usb)
        for serial in (END, ALIAS):
            record = charge._device_dict_from_props(serial, props)
            self.assertEqual(record["serial"], serial)
            self.assertEqual(record["history_serial"], usb["serial"])
        self.assertEqual(charge.Adb("adb", "USB")._base(), ["adb", "-s", "USB"])
        self.assertEqual(charge.Adb("adb", END, server_port=wifi.PORT)._base(),
                         ["adb", "-P", str(wifi.PORT), "-s", END])

    def test_cancel_discovery(self):
        stop = threading.Event()
        stop.set()
        with patch("subprocess.Popen") as popen, self.assertRaises(wifi.WirelessError):
            wifi.Client("adb", stop).discover()
        popen.assert_not_called()


@unittest.skipUnless(HAS_PYSIDE6, "Qt required")
class WirelessUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        cls.app = app
        cls.qa = app.QApplication.instance() or app.QApplication([])
        cls.qa.setStyleSheet(app.theme.STYLESHEET)

    def test_scan_worker_keeps_usb_claimed_by_wireless_server(self):
        shared = [{"serial": "TESTUSB000000001", "state": "device", "model": "PACM00",
                   "server_port": wifi.PORT}]
        worker = self.app.DeviceScanWorker()
        results = []
        worker.done.connect(lambda *args: results.append(args))
        with patch.object(charge, "find_adb", return_value="adb.exe"), \
             patch.object(charge, "scan_devices", return_value=([], "")), \
             patch.object(wifi, "active", return_value=True), \
             patch.object(wifi.Client, "all_devices", return_value=shared):
            worker.run()
        self.assertEqual(len(results), 1)
        devices, adb, error = results[0]
        self.assertEqual(adb, "adb.exe")
        self.assertEqual(error, "")
        self.assertEqual(devices, shared)

        # 两个服务都看不到设备时，不再误报“无线设备离线”，保持中性等待连接
        worker2 = self.app.DeviceScanWorker()
        results2 = []
        worker2.done.connect(lambda *args: results2.append(args))
        with patch.object(charge, "find_adb", return_value="adb.exe"), \
             patch.object(charge, "scan_devices", return_value=([], "")), \
             patch.object(wifi, "active", return_value=True), \
             patch.object(wifi.Client, "all_devices", return_value=[]):
            worker2.run()
        self.assertEqual(results2[0][0], [])
        self.assertEqual(results2[0][2], "")

    def test_usb_claimed_by_wireless_server_is_selected_with_its_port(self):
        win = self.app.MainWindow(demo=True)
        win.demo = False
        dev = {"serial": "TESTUSB000000001", "state": "device", "model": "PACM00",
               "server_port": wifi.PORT}
        with patch.object(win, "refresh") as collect:
            win._on_scanned([dev], "adb.exe")
            self.assertEqual((win.serial, win.server_port), (dev["serial"], wifi.PORT))
            self.assertIn("已连接", win.lbl_footer.text())
            self.assertNotIn("无线", win.lbl_footer.text())
            self.assertGreaterEqual(collect.call_count, 1)
        win.close()

    def test_close_releases_owned_adb_services_and_keeps_foreign_default(self):
        dummy = __file__
        # 本程序拉起的 15037 + 默认 5037：退出时两者都停止
        win = self.app.MainWindow(demo=True)
        win.demo = False
        win.adb_exe = dummy
        win._last_adb_exe = dummy
        win._owned_default_adb = True
        win._owned_wireless_adb = True
        with patch.object(wifi, "active", return_value=True), \
             patch.object(charge, "server_running", return_value=True), \
             patch.object(charge, "stop_adb_server") as stop:
            win.close()
            self.assertEqual([c.args for c in stop.call_args_list],
                             [(dummy, wifi.PORT), (dummy,)])
        with patch.object(charge, "stop_adb_server") as stop2, \
             patch.object(wifi, "active", return_value=True):
            win._release_adb_services()
            stop2.assert_not_called()

        # 默认 5037 在程序启动前就存在（其它工具）：只停 15037，不动 5037
        win2 = self.app.MainWindow(demo=True)
        win2.demo = False
        win2.adb_exe = dummy
        win2._last_adb_exe = dummy
        win2._owned_default_adb = False
        with patch.object(wifi, "active", return_value=True), \
             patch.object(charge, "server_running", return_value=True), \
             patch.object(charge, "stop_adb_server") as stop:
            win2.close()
            stop.assert_not_called()  # foreign 15037/5037 must not be stopped

    def test_auto_target_no_fallback_to_usb_on_loss(self):
        win = self.app.MainWindow(demo=True)
        win.demo = False
        with patch.object(win, "refresh") as collect:
            usb = dict(ONLINE, serial="USB", server_port=None)
            win._wifi_target = ALIAS
            win._on_scanned([usb, ONLINE], "adb")
            self.assertEqual((win.serial, win.server_port), (ALIAS, wifi.PORT))
            win._wifi_target = ALIAS
            win._on_scanned([usb], "adb")
            self.assertEqual(win.serial, "")
            self.assertEqual(collect.call_count, 1)
        win.close()

    def test_dialog_qr_regenerate_cancel_and_code(self):
        d = self.app.WirelessDialog()
        def wait(client, *args):
            client.pause(5)
        with patch.object(charge, "find_adb", return_value="adb"), \
             patch.object(wifi.Client, "discover", return_value=([LINK, wifi.Service(NAME, True, PAIR)], [ONLINE])), \
             patch.object(wifi.Client, "pair_qr", wait), \
             patch.object(wifi.Client, "pair_code", return_value=ALIAS):
            d.show()
            _pump(self.qa, 140)
            self.assertEqual(d.fields[2].text(), END)
            self.assertTrue(d.drop.isEnabled())
            d.tabs.buttons[0].click()
            self.assertFalse(d.qr.pixmap().isNull())
            d.tabs.buttons[0].click()
            _pump(self.qa, 150)
            d.tabs.buttons[1].click()
            _pump(self.qa, 250)
            self.assertEqual(d.fields[1].text(), PAIR)
            d.code.setText("012345")
            d._submit()
            _pump(self.qa, 200)
            self.assertEqual(d.code.text(), "")
            self.assertEqual(d.target, ALIAS)
            self.assertIsNone(d.worker)
            self.assertFalse(d.isVisible())

    def test_close_while_waiting_for_qr(self):
        d = self.app.WirelessDialog()
        with patch.object(charge, "find_adb", return_value="adb"), \
             patch.object(wifi.Client, "pair_qr", lambda c,*args: c.pause(10)):
            d.tabs.buttons[0].click()
            d.reject()
            _pump(self.qa, 220)
            self.assertIsNone(d.worker)

