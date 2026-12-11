import subprocess
from unittest.mock import Mock, patch

import pytest

from scripts import setup_device_farm as farm


def test_parse_devices():
    devices = farm.parse_devices("""List of devices attached
usb device product:test model:Pixel_8 transport_id:7
wifi:5555 unauthorized transport_id:8
emulator-5554 offline
linux no permissions (user in plugdev group)
""")
    assert [(d.serial, d.state) for d in devices] == [
        ("usb", "device"), ("wifi:5555", "unauthorized"),
        ("emulator-5554", "offline"), ("linux", "no permissions")]
    assert devices[0].model == "Pixel_8"
    assert devices[0].transport_id == "7"


def test_commands_have_timeout():
    with patch.object(farm.subprocess, "run", return_value=Mock(returncode=0, stdout="ok", stderr="")) as run:
        farm.root_command(farm.Device("usb", "device"), "echo root_ok")
    assert run.call_args.args[0] == ["adb", "-s", "usb", "shell", "su", "-c", "'echo root_ok'"]
    assert run.call_args.kwargs["timeout"] == 10
    assert run.call_args.kwargs["capture_output"] is True
    assert run.call_args.kwargs["text"] is True


@pytest.mark.parametrize("error", [FileNotFoundError(), subprocess.TimeoutExpired("adb", 10)])
def test_missing_adb_or_timeout(error):
    with patch.object(farm.subprocess, "run", side_effect=error):
        assert farm.main([]) == 1


def test_filter_and_missing_device(capsys):
    def prepare(device):
        device.root = device.minitouch = device.settings_ok = device.scrcpy = True
    with patch.object(farm, "run", side_effect=["ADB", "", "", "List of devices attached\na device model:A\nb device"]), \
         patch.object(farm, "prepare", side_effect=prepare) as prepare_mock:
        assert farm.main(["--devices", "b,missing"]) == 1
    assert [c.args[0].serial for c in prepare_mock.call_args_list] == ["b"]
    assert "not found" in capsys.readouterr().out


def test_no_root_skips_settings():
    device = farm.Device("usb", "device")
    with patch.object(farm, "root_command", side_effect=farm.CommandError("denied")), \
         patch.object(farm, "configure_settings") as settings, \
         patch.object(farm, "install_minitouch", return_value=False), \
         patch.object(farm, "run", return_value="scrcpy 4"):
        farm.prepare(device)
    settings.assert_not_called()
    assert not device.ready


def test_setting_readback_failure():
    with patch.object(farm, "adb", return_value="0"):
        assert not farm.configure_settings(farm.Device("usb", "device"))


def test_missing_binary():
    with patch.object(farm.Path, "is_file", return_value=False), patch.object(farm, "adb") as adb:
        assert not farm.install_minitouch(farm.Device("usb", "device"))
        adb.assert_not_called()


def test_report_colors_and_ready(capsys):
    devices = [farm.Device("ready", "device", root=True, minitouch=True, settings_ok=True, scrcpy=True),
               farm.Device("bad", "unauthorized")]
    farm.report(devices, True)
    output = capsys.readouterr().out
    assert "\033[31m" in output
    assert "1 / 2" in output


def test_empty_scan():
    with patch.object(farm, "run", side_effect=["ADB", "", "", "List of devices attached\n"]), \
         patch.object(farm, "prepare") as prepare:
        assert farm.main([]) == 1
        prepare.assert_not_called()
