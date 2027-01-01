"""Personal iPhone routing, with no hardware, network or desktop access."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_harness import admin, cloud, config, run, transport, wireless
from phone_harness.remote import Remote


class PersonalPhone(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        home = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.dict(os.environ, PHONE_HARNESS_HOME=home, LOCALAPPDATA=home))
        os.environ["XDG_STATE_HOME"] = str(Path(home) / "state")
        for key in ("PLATFORM", "IOS_BACKEND", "BETTERMIRRORING_SESSION", "SESSION"):
            os.environ.pop("PHONE_HARNESS_" + key, None)
        self.attached = stack.enter_context(patch.object(cloud, "attached", return_value=None))
        stack.enter_context(patch.object(cloud, "lost", return_value=None))

    @patch.object(sys, "platform", "darwin")
    def test_mac_no_implicit_app_or_permission_request(self):
        for value in ("", "unknown"):
            with patch.dict(os.environ, PHONE_HARNESS_IOS_BACKEND=value), \
                    patch.object(transport.importlib, "import_module") as load, \
                    patch.object(admin, "_doctor_ios") as apple, contextlib.redirect_stdout(io.StringIO()) as output:
                for platform in ("iphone", "ios"):
                    with self.assertRaisesRegex(RuntimeError, "Choose a Mac"):
                        transport.connect(platform).send("input.tap", x=1, y=2)
                    self.assertEqual(admin.run_doctor(platform), 1)
                self.assertIn("ios.backend apple", output.getvalue())
                self.assertIn("ios.backend bettermirroring", output.getvalue())
                load.assert_not_called()
                apple.assert_not_called()

    @patch.object(sys, "platform", "darwin")
    def test_mac_choice_is_explicit_and_reversible(self):
        with contextlib.redirect_stdout(io.StringIO()), patch.object(admin, "_doctor_ios") as apple:
            self.assertEqual(config.cli(["set", "ios.backend", "unknown"]), 2)
            self.assertEqual(config.cli(["set", "ios.backend", "apple"]), 0)
            self.assertEqual(admin.run_doctor("ios"), 0)
            apple.assert_called_once()
            self.assertEqual(config.cli(["set", "ios.backend", "bettermirroring"]), 0)
            self.assertEqual(transport.connect("iphone").name, "bettermirroring")
            with patch("phone_harness.mac_mirror.socket.socket") as opened:
                self.assertEqual(admin.run_doctor("ios"), 1)  # no access code
                opened.assert_not_called()
            apple.assert_called_once()
            self.assertEqual(config.cli(["unset", "ios.backend"]), 0)
            self.assertEqual(transport.connect("ios").name, "unselected")

    @patch.object(sys, "platform", "darwin")
    def test_mac_conflicting_grant_never_falls_through(self):
        os.environ["PHONE_HARNESS_BETTERMIRRORING_SESSION"] = "AABBCCDDEEFF"
        for backend, platform, cloud_id in (("apple", "ios", ""), ("bettermirroring", "", ""),
                                            ("bettermirroring", "ios", "cloud-id")):
            with patch.dict(os.environ, PHONE_HARNESS_PLATFORM=platform, PHONE_HARNESS_SESSION=cloud_id,
                            PHONE_HARNESS_IOS_BACKEND=backend), contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(RuntimeError, "BetterMirroring grant"):
                    transport.connect()
                self.assertEqual(admin.run_doctor(), 1)
        self.attached.assert_not_called()

    def test_same_iphone_choice_selects_only_the_host_backend(self):
        config.set("ios.backend", "apple")
        config.set("platform", "ios")
        for os_name, module, cls in (("darwin", ".ios", "IPhone"),
                                     ("linux", ".wireless", "Wireless"),
                                     ("win32", ".wireless", "Wireless")):
            for choice in (None, "ios", "iPhone"):
                with self.subTest(host=os_name, choice=choice), patch.object(sys, "platform", os_name), \
                        patch.object(transport.importlib, "import_module") as load:
                    phone = transport.connect(choice)
                    load.assert_called_once_with(module, "phone_harness")
                    self.assertIs(phone, getattr(load.return_value, cls).return_value)

    def test_wireless_override_is_rejected_on_unsupported_hosts(self):
        for host in ("darwin", "freebsd"):
            with self.subTest(host=host), patch.object(sys, "platform", host), \
                    patch.object(transport.importlib, "import_module") as load:
                with self.assertRaisesRegex(ValueError, "unknown platform"):
                    transport.connect("wireless")
                with patch.dict(os.environ, PHONE_HARNESS_PLATFORM="wireless"), \
                        self.assertRaisesRegex(ValueError, "unknown platform"):
                    transport.connect()
                load.assert_not_called()

    @patch.object(sys, "platform", "win32")
    def test_active_cloud_keeps_precedence_unless_personal_is_explicit(self):
        config.set("platform", "ios")
        self.attached.return_value = {"link": {"kind": "control", "url": "https://example.invalid",
                                               "token": "test"}}
        self.assertIs(type(transport.connect()), Remote)
        with patch.object(wireless, "Wireless") as local:
            self.assertIs(transport.connect("ios"), local.return_value)
            os.environ["PHONE_HARNESS_PLATFORM"] = "ios"
            self.assertIs(transport.connect(), local.return_value)

    @patch.object(sys, "platform", "win32")
    def test_windows_android_and_expired_cloud_do_not_switch_to_iphone(self):
        with patch.object(transport.importlib, "import_module") as load:
            config.set("platform", "android")
            self.assertIs(transport.connect(), load.return_value.Android.return_value)
            load.assert_called_once_with(".android", "phone_harness")
        config.set("platform", "ios")
        with patch.object(cloud, "lost", return_value={"sid": "ended"}), \
                patch.object(cloud, "report_ended"), patch.object(cloud, "ended_message", return_value="ended"):
            with self.assertRaisesRegex(cloud.CloudPhoneError, "ended"):
                transport.connect()

    @patch.object(sys, "platform", "win32")
    def test_disconnected_iphone_gives_installed_command_without_starting(self):
        with patch.object(wireless, "run_receiver", return_value=0) as receiver:
            with self.assertRaisesRegex(RuntimeError, "phone-harness iphone start"):
                transport.connect("ios")
            receiver.assert_not_called()
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(admin.run_doctor("ios"), 1)
            receiver.assert_called_once_with("doctor")

    @patch.object(sys, "platform", "win32")
    def test_bad_windows_override_never_requests_mac_permissions(self):
        os.environ["PHONE_HARNESS_PLATFORM"] = ""
        with patch.object(admin, "_doctor_ios") as mac, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(admin.run_doctor(), 1)
            mac.assert_not_called()

    @patch.object(sys, "platform", "win32")
    def test_windows_start_runs_receiver_with_touch_in_separate_environment(self):
        with patch.object(wireless.shutil, "which", return_value="uv"), \
                patch.object(wireless.subprocess, "run") as launch:
            launch.return_value.returncode = 0
            with self.assertRaises(SystemExit) as result:
                run._run(["iphone", "start"])
            self.assertEqual(result.exception.code, 0)
            command, = launch.call_args.args
            self.assertEqual(command[:6], ["uv", "run", "--no-project", "--python", "3.12", "--script"])
            self.assertTrue(Path(command[6]).is_file())
            self.assertEqual(command[7:], ["start", "--touch"])

    @patch.object(sys, "platform", "win32")
    def test_preview_uses_the_receiver_without_starting_a_cli_session(self):
        with patch.object(wireless.shutil, "which", return_value="uv"), \
                patch.object(wireless.subprocess, "run") as launch:
            launch.return_value.returncode = 0
            with self.assertRaises(SystemExit) as result:
                run._run(["iphone", "preview"])
            self.assertEqual(result.exception.code, 0)
            command, = launch.call_args.args
            self.assertEqual(Path(command[6]).name, "receiver.py")
            self.assertEqual(command[7:], ["preview"])
            self.assertNotIn("creationflags", launch.call_args.kwargs)

            with patch.object(sys, "__stderr__", None), \
                    patch.object(wireless.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True):
                wireless.run_receiver("preview")
                launch.assert_called_with(command, creationflags=0x08000000)

    @patch.object(sys, "platform", "darwin")
    def test_mac_diagnostics_for_explicit_apple_choice(self):
        config.set("ios.backend", "apple")
        with patch.object(admin, "_doctor_ios") as mac, patch.object(wireless, "doctor") as win, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(admin.run_doctor("ios"), 0)
            mac.assert_called_once_with()
            win.assert_not_called()

    @patch.object(sys, "platform", "win32")
    def test_preview_launcher_keeps_only_the_last_abnormal_exit_code(self):
        log = Path(os.environ["LOCALAPPDATA"]) / "phone-harness" / "preview-last-exit.log"
        with patch.object(wireless.shutil, "which", return_value="uv"), \
                patch.object(wireless.subprocess, "run") as launch:
            launch.return_value.returncode = 0
            self.assertEqual(wireless.run_receiver("preview"), 0)
            self.assertFalse(log.exists())
            for code in (3, 17):
                launch.return_value.returncode = code
                self.assertEqual(wireless.run_receiver("preview"), code)
            self.assertRegex(log.read_text(), r"^\S+Z exit=17\n$")

    def test_receiver_help_is_available_before_download_or_diagnostics(self):
        for host, label in (("win32", "Windows"), ("linux", "Linux")):
            with self.subTest(host=host), patch.object(sys, "platform", host), \
                    patch.object(wireless, "run_receiver") as launch:
                parser, _ = run._build_parser()
                for action in ("start", "preview"):
                    self.assertIn("phone-harness iphone " + action, parser.format_help())
                with contextlib.redirect_stdout(io.StringIO()) as text, self.assertRaises(SystemExit) as status:
                    run._run(["iphone", "--help"])
                self.assertEqual(status.exception.code, 0)
                help_text = " ".join(text.getvalue().split())
                self.assertIn("BetterMirroring on " + label, help_text)
                self.assertIn("doctor ios", help_text)
                self.assertIn("ten-minute agent session", help_text)
                self.assertIn("manual control", help_text)
                self.assertIn(label, wireless.Wireless._session_detail(None))
                launch.assert_not_called()

    def test_missing_adb_also_points_to_personal_iphone_without_starting_it(self):
        for host in ("win32", "linux"):
            with self.subTest(host=host), patch.object(sys, "platform", host), \
                    patch.object(admin, "_doctor_android", side_effect=lambda: admin._check("adb found", False)), \
                    patch.object(wireless, "run_receiver") as launch, contextlib.redirect_stdout(io.StringIO()) as text:
                self.assertEqual(admin.run_doctor("android"), 1)
                self.assertIn("phone-harness iphone --help", text.getvalue())
                self.assertNotIn("needs macOS", text.getvalue())
                launch.assert_not_called()

    def test_receiver_command_is_hidden_on_unsupported_hosts(self):
        for host in ("darwin", "freebsd"):
            with self.subTest(host=host), patch.object(sys, "platform", host):
                parser, _ = run._build_parser()
                self.assertNotIn("phone-harness iphone start", parser.format_help())
                self.assertNotIn("iphone", parser._subparsers._group_actions[0].choices)
        with patch.object(sys, "platform", "freebsd"), self.assertRaises(RuntimeError):
            transport.connect("ios")

    @patch.object(sys, "platform", "linux")
    def test_linux_commands_select_only_the_linux_entry_point(self):
        with patch.object(wireless.shutil, "which", return_value="uv"), \
                patch.object(wireless.subprocess, "run") as launch:
            launch.return_value.returncode = 0
            for args in (["start"], ["preview"], ["preview", "--no-browser"]):
                with self.assertRaises(SystemExit) as result:
                    run._run(["iphone", *args])
                self.assertEqual(result.exception.code, 0)
                command, = launch.call_args.args
                self.assertEqual(Path(command[6]).name, "linux_receiver.py")
                self.assertTrue(Path(command[6]).is_file())
                self.assertEqual(command[7:], args)
                self.assertFalse(launch.call_args.kwargs)
            with self.assertRaises(SystemExit) as error, contextlib.redirect_stderr(io.StringIO()):
                run._run(["iphone", "start", "--no-browser"])
            self.assertEqual(error.exception.code, 2)
            self.assertEqual(launch.call_count, 3)

    @patch.object(sys, "platform", "linux")
    def test_disconnected_linux_iphone_explains_the_airplay_workflow(self):
        with patch.object(wireless, "run_receiver") as launch:
            with self.assertRaisesRegex(RuntimeError, "phone-harness iphone start.*Screen Mirroring.*AirPlay"):
                transport.connect("ios")
            launch.assert_not_called()

    @patch.object(sys, "platform", "linux")
    def test_relative_linux_state_never_reads_a_working_directory_session(self):
        with patch.dict(os.environ, XDG_STATE_HOME="relative"), \
                patch.object(Path, "home", return_value=Path(os.environ["PHONE_HARNESS_HOME"])), \
                patch.object(Path, "read_text", autospec=True, side_effect=FileNotFoundError) as read:
            with self.assertRaisesRegex(RuntimeError, "iphone start"):
                wireless.Wireless()
            self.assertEqual(read.call_args.args[0],
                             Path.home() / ".local/state/phone-harness/wireless-session.json")

    @patch.object(sys, "platform", "linux")
    def test_linux_uses_private_state_and_keeps_android_and_cloud_precedence(self):
        config.set("platform", "android")
        with patch.object(transport.importlib, "import_module") as load:
            self.assertIs(transport.connect(), load.return_value.Android.return_value)
        with patch.object(wireless, "run_receiver") as receiver, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(admin.run_doctor("ios"), 1)
            receiver.assert_called_once_with("doctor")
        root = Path(os.environ["XDG_STATE_HOME"]) / "phone-harness"
        root.mkdir(parents=True)
        (root / "wireless-session.json").write_text(json.dumps(
            {"id": "a"*24, "token": "test", "port": 45890}))
        self.attached.return_value = {"link": {"kind": "control", "url": "https://example.invalid",
                                               "token": "test"}}
        self.assertIs(type(transport.connect()), Remote)
        self.assertEqual(transport.connect("ios").port, 45890)
        self.assertEqual(transport.connect("wireless").session_id, "a"*24)
        with self.assertRaisesRegex(RuntimeError, "only supports iPhone"):
            transport.connect("ipad")
