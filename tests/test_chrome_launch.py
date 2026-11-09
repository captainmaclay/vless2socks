"""chrome_launch.py: Chrome of a proxy / SystemProfile with an IP check (SYSTEM_PROFILE_SPEC.md 19)."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import chrome_launch as cl


class ChromeLaunchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.inst = self.dir / "instances.json"
        self.inst.write_text(json.dumps([{"listen": "127.0.0.1:1015"}, {"listen": "127.0.0.1:1234"}]), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_proxy_ports_from_instances(self):
        self.assertEqual(cl.proxy_ports(self.inst), {1015, 1234})
        self.assertEqual(cl.proxy_ports(self.dir / "missing.json"), set())

    def test_chrome_args_port_profile_and_webrtc(self):
        args = cl.chrome_args("chrome.exe", 1234, ["https://x"])
        self.assertIn("--proxy-server=socks5://127.0.0.1:1234", args)
        self.assertTrue(any(a.startswith("--user-data-dir=") and a.endswith("Proxy1234") for a in args))
        self.assertIn("--force-webrtc-ip-handling-policy=disable_non_proxied_udp", args)
        self.assertEqual(args[-1], "https://x")

    def test_launch_refuses_unknown_port(self):
        with mock.patch.object(cl, "proxy_ports", return_value={1015}):
            with self.assertRaises(cl.ChromeLaunchError):
                cl.launch(9999, check_ip=False)

    def test_launch_blocked_by_failed_ip_check(self):
        with mock.patch.object(cl, "proxy_ports", return_value={1015}), \
             mock.patch.object(cl, "chrome_exe", return_value="chrome.exe"), \
             mock.patch.object(cl, "running_proxy_port", return_value=None), \
             mock.patch.object(cl, "verify", return_value=False) as ver, \
             mock.patch.object(cl.subprocess, "Popen") as popen:
            with self.assertRaises(cl.ChromeLaunchError):
                cl.launch(1015, profile_id=1)
            ver.assert_called_once()
            self.assertEqual(ver.call_args[0][2], 1)        # SystemProfile gate is asked for
            popen.assert_not_called()

    def test_launch_refuses_instance_open_with_other_port(self):
        with mock.patch.object(cl, "proxy_ports", return_value={1015}), \
             mock.patch.object(cl, "chrome_exe", return_value="chrome.exe"), \
             mock.patch.object(cl, "running_proxy_port", return_value=1016), \
             mock.patch.object(cl, "verify", return_value=True) as ver, \
             mock.patch.object(cl.subprocess, "Popen") as popen:
            with self.assertRaises(cl.ChromeLaunchError):
                cl.launch(1015)
            ver.assert_not_called()
            popen.assert_not_called()

    def test_work_proxy_ports(self):
        self.inst.write_text(json.dumps([
            {"listen": "127.0.0.1:1015"}, {"listen": "127.0.0.1:1030", "work_proxy": True},
            {"listen": "127.0.0.1:1031", "Work_Proxy": True}, {"listen": "127.0.0.1:1032", "name": "WorProxy-2"},
            {"listen": "127.0.0.1:1030", "work_proxy": False, "name": "x"}]), encoding="utf-8")
        self.assertEqual(cl.work_proxy_ports(self.inst), {1030, 1031, 1032})
        self.assertTrue(cl.is_work_proxy_cfg({"listen": "127.0.0.1:1030"}))          # same default as the GUI
        self.assertFalse(cl.is_work_proxy_cfg({"listen": "127.0.0.1:1030", "work_proxy": False}))

    def test_work_proxy_starts_chrome_without_ip_check(self):
        """User's decision 02.11.2026: WorkProxy (work network) - Chrome opens without the IP check."""
        with mock.patch.object(cl, "proxy_ports", return_value={1015, 1030}), \
             mock.patch.object(cl, "work_proxy_ports", return_value={1030}), \
             mock.patch.object(cl, "chrome_exe", return_value="chrome.exe"), \
             mock.patch.object(cl, "running_proxy_port", return_value=None), \
             mock.patch.object(cl, "verify", return_value=False) as ver, \
             mock.patch.object(cl.subprocess, "Popen") as popen:
            self.assertIn("без проверки IP", cl.launch(1030))
            ver.assert_not_called()
            popen.assert_called_once()
            with self.assertRaises(cl.ChromeLaunchError):          # other proxies are still checked
                cl.launch(1015)
            ver.assert_called_once()

    def test_launch_ok_starts_chrome_with_clean_env(self):
        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://127.0.0.1:1018"}), \
             mock.patch.object(cl, "proxy_ports", return_value={1015}), \
             mock.patch.object(cl, "chrome_exe", return_value="chrome.exe"), \
             mock.patch.object(cl, "running_proxy_port", return_value=None), \
             mock.patch.object(cl, "verify", return_value=True), \
             mock.patch.object(cl.subprocess, "Popen") as popen:
            cl.launch(1015)
            args, kw = popen.call_args
            self.assertIn("--proxy-server=socks5://127.0.0.1:1015", args[0])
            self.assertNotIn("HTTPS_PROXY", {k.upper() for k in kw["env"]})

    def test_verify_command_gate(self):
        with mock.patch.object(cl.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            self.assertTrue(cl.verify(1030, "Chrome"))
            self.assertIn("--no-profile-gate", run.call_args[0][0])
            cl.verify(1015, "Chrome", 1)
            cmd = run.call_args[0][0]
            self.assertIn("--profile", cmd)
            self.assertNotIn("--no-profile-gate", cmd)

    def test_bat_goes_through_launcher(self):
        bat = cl.bat_content(1234)
        self.assertIn("chrome_launch.py\" --port 1234", bat)
        self.assertNotIn("chrome.exe", bat)
        self.assertTrue(bat.endswith("\r\n"))

    def test_ensure_instance_creates_missing_only(self):
        bats = [self.dir / "a", self.dir / "b"]
        inks = [self.dir / "a" / "ink"]
        with mock.patch.object(cl, "BAT_DIRS", bats), mock.patch.object(cl, "INK_DIRS", inks), \
             mock.patch.object(cl, "_make_icon"), \
             mock.patch("vless2socks.ink.shortcuts.create_or_update_shortcut", return_value=True) as mk:
            made = cl.ensure_instance(1234)
            self.assertTrue((self.dir / "a" / "Chrome_Socket_1234.bat").exists())
            self.assertTrue((self.dir / "b" / "Chrome_Socket_1234.bat").exists())
            self.assertEqual(mk.call_count, 1)
            self.assertEqual(len(made), 3)
            (inks[0]).mkdir(parents=True, exist_ok=True)
            (inks[0] / "Chrome Socket 1234.lnk").write_bytes(b"x")
            self.assertEqual(cl.ensure_instance(1234), [])

    # ── Chrome of a chain (SPEC 19.5) ──
    CHAINS = {"version": 1, "counter": 3, "chains": [
        {"id": "chain-2", "name": "discord.wireguard", "port": 1901, "hops": [{"kind": "proxy", "ref": "Proxy-1"}]},
        {"id": "chain-3", "name": "новая", "port": 0, "hops": [{"kind": "proxy", "ref": "Proxy-1"}]}]}

    def load_chains(self):
        import chains_model
        return chains_model.normalize(self.CHAINS)

    def test_chain_instance_is_keyed_by_the_service_id(self):
        self.assertEqual(cl.chain_number("chain-2"), 2)
        self.assertTrue(cl.chain_user_data_dir("chain-2").endswith(str(Path("Google") / "Chrome" / "Chain2")))
        for bad in ("chain-", "Proxy-2", "", "chain-2 x"):
            with self.assertRaises(cl.ChromeLaunchError):
                cl.chain_number(bad)
        bat = cl.chain_bat_content("chain-2")
        self.assertIn("--chain chain-2", bat)
        self.assertNotIn("--port", bat)                                   # the port is read at launch
        self.assertTrue(bat.endswith("\r\n"))

    def test_launch_chain_uses_its_port_and_profile(self):
        with mock.patch.object(cl, "chrome_exe", return_value="chrome.exe"), \
             mock.patch.object(cl, "running_proxy_port", return_value=None) as rpp, \
             mock.patch.object(cl, "verify", return_value=True) as ver, \
             mock.patch.object(cl.subprocess, "Popen") as popen:
            text = cl.launch_chain("chain-2", ["https://example.org"], load=self.load_chains)
        self.assertIn(":1901", text)
        args = popen.call_args[0][0]
        self.assertIn("--proxy-server=socks5://127.0.0.1:1901", args)
        self.assertIn(f"--user-data-dir={cl.chain_user_data_dir('chain-2')}", args)
        self.assertIn("--force-webrtc-ip-handling-policy=disable_non_proxied_udp", args)
        self.assertEqual(args[-1], "https://example.org")
        ver.assert_called_once_with(1901, "Chrome ⛓ discord.wireguard")
        rpp.assert_called_once_with(cl.chain_user_data_dir("chain-2"))

    def test_launch_chain_refusals(self):
        with mock.patch.object(cl, "chrome_exe", return_value="chrome.exe"), \
             mock.patch.object(cl.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(cl.ChromeLaunchError, "нет цепочки"):
                cl.launch_chain("chain-9", load=self.load_chains)
            with self.assertRaisesRegex(cl.ChromeLaunchError, "нет порта"):
                cl.launch_chain("chain-3", load=self.load_chains)
            with mock.patch.object(cl, "running_proxy_port", return_value=1262):
                with self.assertRaisesRegex(cl.ChromeLaunchError, "уже открыт с прокси :1262"):
                    cl.launch_chain("chain-2", load=self.load_chains)
            with mock.patch.object(cl, "running_proxy_port", return_value=None), \
                 mock.patch.object(cl, "verify", return_value=False):
                with self.assertRaisesRegex(cl.ChromeLaunchError, "проверка IP"):
                    cl.launch_chain("chain-2", load=self.load_chains)
            popen.assert_not_called()

    def test_ensure_chain_instance_creates_missing_only(self):
        bats = [self.dir / "a", self.dir / "b"]
        inks = [self.dir / "a" / "ink"]
        with mock.patch.object(cl, "BAT_DIRS", bats), mock.patch.object(cl, "INK_DIRS", inks), \
             mock.patch.object(cl, "_make_icon"), \
             mock.patch("vless2socks.ink.shortcuts.create_or_update_shortcut", return_value=True) as mk:
            made = cl.ensure_chain_instance("chain-2")
            self.assertEqual((self.dir / "a" / "Chrome_Chain_2.bat").read_bytes(),
                             cl.chain_bat_content("chain-2").encode("utf-8"))
            self.assertTrue((self.dir / "b" / "Chrome_Chain_2.bat").exists())
            self.assertEqual(mk.call_args[0][0], inks[0] / "Chrome Chain 2.lnk")
            self.assertEqual(len(made), 3)
            inks[0].mkdir(parents=True, exist_ok=True)
            (inks[0] / "Chrome Chain 2.lnk").write_bytes(b"x")
            self.assertEqual(cl.ensure_chain_instance("chain-2"), [])

    def test_rewrite_bats_backs_up_and_is_idempotent(self):
        d = self.dir / "bats"
        d.mkdir()
        (d / "Chrome_Socket_1015.bat").write_text('start "" chrome.exe --proxy-server=socks5://127.0.0.1:1015', encoding="utf-8")
        n, backup = cl.rewrite_bats([d], self.dir / "bk")
        self.assertEqual(n, 1)
        self.assertIn("chrome_launch.py", (d / "Chrome_Socket_1015.bat").read_text(encoding="utf-8"))
        self.assertTrue((backup / "0_bats" / "Chrome_Socket_1015.bat").exists())
        self.assertEqual(cl.rewrite_bats([d], self.dir / "bk2")[0], 0)


if __name__ == "__main__":
    unittest.main()
