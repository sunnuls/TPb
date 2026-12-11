"""Prepare a rooted Android device: python scripts/prepare_real_device.py SERIAL.

Uses scripts/bin/<ABI>/minitouch or scripts/bin/minitouch when compatible.
Otherwise downloads the latest official @devicefarmer/minitouch-prebuilt package.
Settings persist on the device; an error stops preparation without rollback.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import logging
import shlex
import subprocess
import tarfile
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

LOG = logging.getLogger(__name__)
BIN_DIR = Path(__file__).resolve().parent / "bin"
PACKAGE_URL = "https://registry.npmjs.org/@devicefarmer/minitouch-prebuilt/latest"
MACHINES = {"arm64-v8a": 183, "x86_64": 62}
DEVICE_BINARY = "/data/local/tmp/minitouch"
MAX_DOWNLOAD = 32 * 1024 * 1024


class PreparationError(RuntimeError):
    """A required preparation step failed."""


class ADB:
    def __init__(self, serial: str, executable: str = "adb") -> None:
        self.serial = serial
        self.executable = executable

    def run(self, *args: str, timeout: float = 30) -> str:
        command = [self.executable, "-s", self.serial, *args]
        LOG.info("ADB: %s", shlex.join(command))
        try:
            result = subprocess.run(
                command, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=timeout, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PreparationError(f"Не удалось выполнить ADB: {exc}") from exc
        if result.returncode:
            raise PreparationError(
                f"ADB завершился с кодом {result.returncode}: "
                f"{result.stderr.strip() or result.stdout.strip()}"
            )
        return result.stdout.strip()

    def root(self, command: str) -> str:
        # Quote the whole -c argument for the remote Android shell.
        return self.run("shell", "su", "-c", shlex.quote(command))


def validate_binary(data: bytes, abi: str) -> None:
    """Reject HTML downloads, truncated files and binaries for another ABI."""
    if (len(data) < 64 or data[:6] != b"\x7fELF\x02\x01"
            or int.from_bytes(data[18:20], "little") != MACHINES[abi]):
        raise PreparationError(f"minitouch не является ELF64 для {abi}")


def fetch(url: str) -> bytes:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != "registry.npmjs.org":
        raise PreparationError("Недопустимый URL пакета minitouch")
    request = urllib.request.Request(url, headers={"User-Agent": "prepare-real-device/1"})
    with urllib.request.urlopen(request, timeout=30) as response:
        data = response.read(MAX_DOWNLOAD + 1)
    if len(data) > MAX_DOWNLOAD:
        raise PreparationError("Пакет minitouch превышает допустимый размер")
    return data


def get_minitouch(abi: str, bin_dir: Path = BIN_DIR) -> Path:
    for candidate in (bin_dir / abi / "minitouch", bin_dir / "minitouch"):
        if candidate.is_file():
            try:
                validate_binary(candidate.read_bytes(), abi)
            except PreparationError as exc:
                LOG.warning("Пропускаю %s: %s", candidate, exc)
                continue
            LOG.info("Используется локальный minitouch: %s", candidate)
            return candidate

    LOG.info("Загрузка официального @devicefarmer/minitouch-prebuilt (latest)")
    metadata = json.loads(fetch(PACKAGE_URL))
    if metadata.get("name") != "@devicefarmer/minitouch-prebuilt":
        raise PreparationError("Неверное имя пакета minitouch")
    dist = metadata["dist"]
    archive = fetch(dist["tarball"])
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(archive).digest()).decode("ascii")
    if integrity not in dist.get("integrity", "").split():
        raise PreparationError("Проверка SHA-512 пакета minitouch не пройдена")
    # Read one exact member; never extract untrusted paths to the filesystem.
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as package:
        member = package.getmember(f"package/prebuilt/{abi}/bin/minitouch")
        if not member.isfile() or member.size > MAX_DOWNLOAD:
            raise PreparationError("Недопустимый файл minitouch в архиве")
        stream = package.extractfile(member)
        if stream is None:
            raise PreparationError("minitouch отсутствует в архиве")
        with stream:
            binary = stream.read(MAX_DOWNLOAD + 1)
    validate_binary(binary, abi)
    destination = bin_dir / abi / "minitouch"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(binary)
    LOG.info("Сохранён minitouch %s (%s): %s", metadata["version"], abi, destination)
    return destination


def set_setting(adb: ADB, namespace: str, name: str, value: str) -> None:
    adb.run("shell", "settings", "put", namespace, name, value)
    actual = adb.run("shell", "settings", "get", namespace, name)
    if actual != value:
        raise PreparationError(f"Настройка {name}: ожидалось {value}, получено {actual!r}")


def prepare_device(adb: ADB) -> None:
    LOG.info("Проверка root; при запросе на телефоне разрешите доступ su")
    if adb.root("echo OK") != "OK" or adb.root("id -u") != "0":
        raise PreparationError("Root-доступ не подтверждён; подготовка прервана")
    abi = adb.run("shell", "getprop", "ro.product.cpu.abi")
    if abi not in MACHINES:
        raise PreparationError(f"Неподдерживаемая архитектура: {abi!r}")
    binary = get_minitouch(abi)
    adb.run("push", str(binary), "/data/local/tmp/")
    adb.root(f"chmod 755 {DEVICE_BINARY}")
    if adb.root(f"test -x {DEVICE_BINARY} && echo OK") != "OK":
        raise PreparationError("minitouch не установлен или не исполняемый")
    adb.root(f"{DEVICE_BINARY} -h")

    set_setting(adb, "global", "heads_up_notifications_enabled", "0")
    set_setting(adb, "system", "screen_brightness_mode", "0")
    set_setting(adb, "system", "screen_brightness", "50")
    adb.run("shell", "svc", "power", "stayon", "true")
    stayon = adb.run("shell", "settings", "get", "global", "stay_on_while_plugged_in")
    if not stayon.isdecimal() or int(stayon) == 0:
        raise PreparationError("Не удалось включить постоянную работу экрана при зарядке")

    LOG.info("Если установлен Magisk/KernelSU:")
    LOG.warning("Убедитесь, что приложение покера добавлено в DenyList Zygisk и установлен Hide My Applist")
    LOG.info("Устройство %s успешно подготовлено для фермы", adb.serial)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("serial", metavar="SERIAL", help="ADB serial или IP:PORT")
    parser.add_argument("--adb", default="adb", help="Путь к adb (по умолчанию: PATH)")
    args = parser.parse_args(argv)
    if not args.serial.strip():
        parser.error("SERIAL не может быть пустым")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    try:
        prepare_device(ADB(args.serial, args.adb))
    except (PreparationError, OSError, ValueError, KeyError, tarfile.TarError) as exc:
        LOG.warning("Подготовка прервана: %s", exc)
        return 1
    except KeyboardInterrupt:
        LOG.warning("Подготовка отменена пользователем")
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
