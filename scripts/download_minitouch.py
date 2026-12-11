"""Download an ARM64 Android minitouch binary without running it.

openstf currently publishes no GitHub releases. If no matching release asset
exists, use the official DeviceFarmer npm distribution (verified by SHA-512).
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import sys
import tarfile
import urllib.error
import urllib.request

BIN_DIR = Path(__file__).resolve().parent / "bin"
LIMIT = 32 * 1024 * 1024


def download(url: str) -> bytes:
    print(f"Загрузка: {url}", flush=True)
    request = urllib.request.Request(url, headers={"User-Agent": "minitouch-downloader/1"})
    with urllib.request.urlopen(request, timeout=30) as response:
        data = response.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("Размер загрузки превышает 32 MiB")
    return data


def github_binary() -> bytes | None:
    for repository in ("openstf/minitouch", "DeviceFarmer/minitouch"):
        try:
            release = json.loads(download(f"https://api.github.com/repos/{repository}/releases/latest"))
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            print(f"У {repository} нет опубликованного релиза.", flush=True)
            continue
        for asset in release.get("assets", []):
            if asset["name"] == "minitouch-arm64-v8a.gz":
                url = asset["browser_download_url"]
                if not url.startswith(f"https://github.com/{repository}/releases/download/"):
                    raise ValueError("Неожиданный URL GitHub-архива")
                archive = download(url)
                with gzip.GzipFile(fileobj=io.BytesIO(archive)) as stream:
                    binary = stream.read(LIMIT + 1)
                if len(binary) > LIMIT:
                    raise ValueError("Распакованный файл слишком большой")
                return binary
        print(f"Релиз {repository} {release['tag_name']} не содержит ARM64 .gz.", flush=True)
    return None


def official_package_binary() -> bytes:
    metadata = json.loads(download("https://registry.npmjs.org/@devicefarmer/minitouch-prebuilt/latest"))
    if metadata.get("name") != "@devicefarmer/minitouch-prebuilt":
        raise ValueError("Неожиданный пакет")
    dist = metadata["dist"]
    if not dist["tarball"].startswith("https://registry.npmjs.org/"):
        raise ValueError("Неожиданный URL npm-архива")
    archive = download(dist["tarball"])
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(archive).digest()).decode("ascii")
    if integrity not in dist.get("integrity", "").split():
        raise ValueError("Контрольная сумма SHA-512 не совпадает")
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as package:
        member = package.getmember("package/prebuilt/arm64-v8a/bin/minitouch")
        if not member.isfile() or member.size > LIMIT:
            raise ValueError("Недопустимый бинарник в архиве")
        stream = package.extractfile(member)
        if stream is None:
            raise ValueError("Бинарник отсутствует в архиве")
        with stream:
            binary = stream.read(LIMIT + 1)
    print(f"DeviceFarmer minitouch {metadata['version']}; SHA-512 проверен.", flush=True)
    return binary


def main() -> int:
    try:
        BIN_DIR.mkdir(parents=True, exist_ok=True)
        binary = github_binary()
        if binary is None:
            binary = official_package_binary()
        if (len(binary) < 64 or binary[:6] != b"\x7fELF\x02\x01"
                or int.from_bytes(binary[18:20], "little") != 183):
            raise ValueError("Скачанный файл не является Android ARM64 ELF-бинарником")
        destination = BIN_DIR / "minitouch"
        temporary = BIN_DIR / "minitouch.download"
        try:
            temporary.write_bytes(binary)
            if os.name != "nt":
                temporary.chmod(temporary.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
        print(f"Файл: {destination} ({destination.stat().st_size} байт)")
        print("minitouch успешно скачан и размещен в scripts/bin/minitouch")
        return 0
    except (OSError, ValueError, KeyError, tarfile.TarError, EOFError) as exc:
        print(f"Ошибка загрузки minitouch: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
