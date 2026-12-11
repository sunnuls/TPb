"""Configure selected Android devices. Run with --help before use.

Restarts the host ADB server and changes persistent device settings.
Exit status: 0 if every selected device is ready, 1 otherwise.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import shlex
import subprocess
import sys

LOG = logging.getLogger(__name__)
MINITOUCH = Path(__file__).resolve().parent / "bin" / "minitouch"
SCRCPY_HELP = "Установи scrcpy: https://github.com/Genymobile/scrcpy/releases"
USB_HELP = "Подключи телефон по USB кабелем с передачей данных и включи USB-отладку в настройках разработчика."
SETTINGS = (
    ("global", "heads_up_notifications_enabled", "0"),
    ("system", "screen_brightness_mode", "0"),
    ("system", "screen_brightness", "128"),
    ("system", "accelerometer_rotation", "0"),
    ("global", "development_settings_enabled", "1"),
)


class CommandError(RuntimeError):
    pass


@dataclass
class Device:
    serial: str
    state: str
    model: str = "unknown"
    transport_id: str = ""
    root: bool = False
    minitouch: bool = False
    settings_ok: bool = False
    scrcpy: bool = False

    @property
    def ready(self) -> bool:
        return self.state == "device" and self.root and self.minitouch and self.settings_ok and self.scrcpy

    @property
    def status(self) -> str:
        if self.state != "device":
            return self.state
        if self.ready:
            return "READY"
        missing = []
        for name, ok in (("root", self.root), ("minitouch", self.minitouch),
                         ("settings", self.settings_ok), ("scrcpy", self.scrcpy)):
            if not ok:
                missing.append(name)
        return "NOT READY: " + ", ".join(missing)


def run(*command: str) -> str:
    LOG.debug("Команда: %s", shlex.join(command))
    try:
        result = subprocess.run(
            list(command), capture_output=True, text=True, timeout=10,
            encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CommandError(f"{command[0]}: {exc}") from exc
    LOG.debug("stdout: %s; stderr: %s", result.stdout.strip(), result.stderr.strip())
    if result.returncode:
        raise CommandError(f"{shlex.join(command)}: код {result.returncode}; "
                           f"{result.stderr.strip() or result.stdout.strip()}")
    return result.stdout.strip()


def adb(device: Device, *args: str) -> str:
    return run("adb", "-s", device.serial, *args)


def root_command(device: Device, command: str) -> str:
    return adb(device, "shell", "su", "-c", shlex.quote(command))


def parse_devices(output: str) -> list[Device]:
    devices = []
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 2 or line.startswith(("List of devices", "*")):
            continue
        # ADB's 'no permissions' diagnostic is a two-word state.
        state = "no permissions" if parts[1:3] == ["no", "permissions"] else parts[1]
        fields = dict(part.split(":", 1) for part in parts[2:] if ":" in part)
        devices.append(Device(parts[0], state, fields.get("model", "unknown"),
                              fields.get("transport_id", "")))
    return devices


def configure_settings(device: Device) -> bool:
    success = True
    for namespace, name, value in SETTINGS:
        try:
            adb(device, "shell", "settings", "put", namespace, name, value)
            if adb(device, "shell", "settings", "get", namespace, name) != value:
                raise CommandError(f"Настройка {name} не сохранилась")
            LOG.info("%s: %s=%s", device.serial, name, value)
        except CommandError as exc:
            LOG.error("%s: %s", device.serial, exc)
            success = False
    try:
        adb(device, "shell", "svc", "power", "stayon", "true")
        value = adb(device, "shell", "settings", "get", "global", "stay_on_while_plugged_in")
        if not value.isdecimal() or int(value) == 0:
            raise CommandError("Не удалось включить stayon")
    except CommandError as exc:
        LOG.error("%s: %s", device.serial, exc)
        success = False
    return success


def install_minitouch(device: Device) -> bool:
    if not MINITOUCH.is_file():
        LOG.error("КРИТИЧЕСКАЯ ОШИБКА: отсутствует %s. Запусти python scripts/download_minitouch.py", MINITOUCH)
        return False
    try:
        # The downloaded binary is ARM64; never mark an x86 phone ready with it.
        abi = adb(device, "shell", "getprop", "ro.product.cpu.abi")
        machine = {"arm64-v8a": 183, "x86_64": 62}.get(abi)
        with MINITOUCH.open("rb") as stream:
            header = stream.read(64)
        if (machine is None or len(header) < 64 or header[:6] != b"\x7fELF\x02\x01"
                or int.from_bytes(header[18:20], "little") != machine):
            raise CommandError(f"Бинарник minitouch не соответствует архитектуре {abi}")
        adb(device, "push", str(MINITOUCH), "/data/local/tmp/minitouch")
        root_command(device, "chmod 755 /data/local/tmp/minitouch")
        listing = root_command(device, "ls -l /data/local/tmp/minitouch")
        LOG.info("%s: %s", device.serial, listing)
        if root_command(device, "test -x /data/local/tmp/minitouch && echo OK") != "OK":
            raise CommandError("minitouch не исполняемый")
        return True
    except (CommandError, OSError) as exc:
        LOG.error("%s: установка minitouch не удалась: %s", device.serial, exc)
        return False


def prepare(device: Device) -> None:
    try:
        device.root = (root_command(device, "echo root_ok") == "root_ok"
                       and root_command(device, "id -u") == "0")
    except CommandError as exc:
        LOG.debug("Проверка root: %s", exc)
    if device.root:
        LOG.info("%s: root подтверждён", device.serial)
        device.settings_ok = configure_settings(device)
    else:
        LOG.warning("Устройство %s не имеет root. Некоторые функции будут недоступны", device.serial)
    device.minitouch = install_minitouch(device)
    try:
        LOG.info("%s", run("scrcpy", "--version"))
        device.scrcpy = True
    except CommandError as exc:
        LOG.warning("%s (%s)", SCRCPY_HELP, exc)


def report(devices: list[Device], color: bool) -> None:
    rows = [[d.serial, d.model, "yes" if d.root else "no",
             "yes" if d.minitouch else "no", d.status] for d in devices]
    headers = ["serial", "model", "root", "minitouch", "status"]
    widths = [max(len(row[i]) for row in [headers, *rows]) for i in range(5)]
    print("\n" + " | ".join(value.ljust(widths[i]) for i, value in enumerate(headers)))
    for device, row in zip(devices, rows):
        line = " | ".join(value.ljust(widths[i]) for i, value in enumerate(row))
        if color:
            line = ("\033[32m" if device.ready else "\033[31m") + line + "\033[0m"
        print(line)
    print(f"Готовых к работе устройств: {sum(d.ready for d in devices)} / {len(devices)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verbose", action="store_true", help="Подробный журнал команд")
    parser.add_argument("--devices", help="Серийники через запятую; по умолчанию все")
    args = parser.parse_args(argv)
    selected = list(dict.fromkeys(s.strip() for s in args.devices.split(",") if s.strip())) if args.devices is not None else None
    if selected == []:
        parser.error("--devices должен содержать хотя бы один серийник")
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s: %(message)s")
    color = sys.stdout.isatty()
    try:
        from colorama import just_fix_windows_console
        just_fix_windows_console()
    except ImportError:
        if os.name == "nt":
            color = False
            LOG.warning("Для цветного вывода установи colorama: python -m pip install colorama")
    try:
        LOG.info("%s", run("adb", "version"))
    except CommandError as exc:
        LOG.error("ADB недоступен: %s. Установи Android SDK Platform-Tools и добавь adb в PATH: "
                  "https://developer.android.com/tools/releases/platform-tools", exc)
        return 1
    try:
        LOG.info("Перезапуск ADB-сервера")
        run("adb", "kill-server")
        run("adb", "start-server")
        devices = parse_devices(run("adb", "devices", "-l"))
    except CommandError as exc:
        LOG.error("Сканирование устройств не удалось: %s", exc)
        return 1
    if not devices:
        LOG.warning("Устройства не найдены. %s", USB_HELP)
    for device in devices:
        LOG.info("serial=%s state=%s model=%s transport_id=%s",
                 device.serial, device.state, device.model, device.transport_id)
        if device.state == "unauthorized":
            LOG.warning("%s: На телефоне нажми 'Разрешить отладку' и поставь галочку 'Всегда разрешать'", device.serial)
    if selected is not None:
        by_serial = {device.serial: device for device in devices}
        devices = [by_serial.get(serial, Device(serial, "not found")) for serial in selected]
    for device in devices:
        if device.state == "device":
            prepare(device)
        else:
            LOG.warning("%s: пропуск (%s). %s", device.serial, device.state, USB_HELP)
    report(devices, color)
    return 0 if devices and all(device.ready for device in devices) else 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        LOG.warning("Настройка отменена пользователем; выполненные изменения сохраняются")
        raise SystemExit(130)
