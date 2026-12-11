"""Offline preparation tests: no device commands or network requests."""
import base64
import hashlib
import io
import json
import subprocess
import tarfile
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from scripts import prepare_real_device as prep


def elf(machine):
    data = bytearray(64)
    data[:6] = b"\x7fELF\x02\x01"
    data[18:20] = machine.to_bytes(2, "little")
    return bytes(data)


@pytest.mark.parametrize("abi,machine", [("arm64-v8a", 183), ("x86_64", 62)])
def test_architecture(abi, machine):
    prep.validate_binary(elf(machine), abi)
    with pytest.raises(prep.PreparationError):
        prep.validate_binary(elf(3), abi)


def test_root_denied_stops_before_download():
    adb = Mock()
    adb.root.return_value = "denied"
    with patch.object(prep, "get_minitouch") as download:
        with pytest.raises(prep.PreparationError):
            prep.prepare_device(adb)
        download.assert_not_called()
        adb.run.assert_not_called()


def test_success_and_settings_verification():
    adb = Mock(serial="phone")
    adb.root.side_effect = ["OK", "0", "", "OK", "Usage"]
    adb.run.side_effect = ["arm64-v8a", "pushed", "", "0", "", "0", "", "50", "", "7"]
    with patch.object(prep, "get_minitouch", return_value=Path("minitouch")):
        prep.prepare_device(adb)
    adb.run.assert_any_call("shell", "svc", "power", "stayon", "true")
    adb.root.assert_any_call("chmod 755 /data/local/tmp/minitouch")


def test_settings_rejected():
    adb = Mock()
    adb.run.side_effect = ["", "1"]
    with pytest.raises(prep.PreparationError):
        prep.set_setting(adb, "system", "screen_brightness_mode", "0")


@pytest.mark.parametrize("failure", [FileNotFoundError(), subprocess.TimeoutExpired("adb", 30)])
def test_adb_errors(failure):
    with patch.object(prep.subprocess, "run", side_effect=failure):
        with pytest.raises(prep.PreparationError):
            prep.ADB("phone").root("echo OK")


def test_remote_shell_quoting():
    with patch.object(prep.subprocess, "run", return_value=Mock(returncode=0, stdout="OK\n")) as run:
        assert prep.ADB("phone").root("echo OK") == "OK"
        assert run.call_args.args[0] == ["adb", "-s", "phone", "shell", "su", "-c", "'echo OK'"]


def test_verified_download():
    binary = elf(183)
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as package:
        member = tarfile.TarInfo("package/prebuilt/arm64-v8a/bin/minitouch")
        member.size = len(binary)
        package.addfile(member, io.BytesIO(binary))
    payload = archive.getvalue()
    metadata = {"name": "@devicefarmer/minitouch-prebuilt", "version": "test", "dist": {
        "tarball": "https://registry.npmjs.org/example.tgz",
        "integrity": "sha512-" + base64.b64encode(hashlib.sha512(payload).digest()).decode(),
    }}
    with patch.object(Path, "is_file", return_value=False), \
         patch.object(Path, "mkdir"), patch.object(Path, "write_bytes") as write, \
         patch.object(prep, "fetch", side_effect=[json.dumps(metadata).encode(), payload]):
        prep.get_minitouch("arm64-v8a")
        write.assert_called_once_with(binary)
    metadata["dist"]["integrity"] = "sha512-invalid"
    with patch.object(Path, "is_file", return_value=False), \
         patch.object(prep, "fetch", side_effect=[json.dumps(metadata).encode(), payload]):
        with pytest.raises(prep.PreparationError, match="SHA-512"):
            prep.get_minitouch("arm64-v8a")


def test_cli_failure_exit_code():
    with patch.object(prep, "prepare_device", side_effect=prep.PreparationError("no root")):
        assert prep.main(["phone"]) == 1
