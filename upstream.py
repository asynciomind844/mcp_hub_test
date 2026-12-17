import os
from pathlib import Path

import httpx
from cryptography.fernet import Fernet

from auth import DB, sql

KEY_FILE = Path(DB + ".upstream.key")
HEADERS = {"bearer": "Authorization", "api_key": "X-API-Key"}


def setup():
    if "credential" not in {row[1] for row in sql("PRAGMA table_info(servers)")}:
        sql("ALTER TABLE servers ADD COLUMN credential BLOB")


def cipher(create=False):
    if create and not KEY_FILE.exists():
        if sql("SELECT 1 FROM servers WHERE credential IS NOT NULL LIMIT 1"):
            raise ValueError("Отсутствует файл шифрования")
        with open(KEY_FILE, "wb", opener=lambda path, flags: os.open(path, flags, 0o600)) as file:
            file.write(Fernet.generate_key())
    return Fernet(KEY_FILE.read_bytes())


def allowed(url):
    try:
        address = httpx.URL(url)
    except httpx.InvalidURL:
        return False
    if not address.host or address.userinfo or address.fragment or address.scheme not in ("http", "https"):
        return False
    if "HUB_URLS" in os.environ:
        return url in os.environ["HUB_URLS"].split()
    return address.scheme == "https" or address.host in ("localhost", "127.0.0.1", "::1")


def seal(url, mode, key):
    if mode == "none":
        return None
    if mode not in HEADERS or not 1 <= len(key) <= 4096 or not key.isascii() or not key.isprintable():
        raise ValueError("Некорректный ключ")
    return cipher(create=True).encrypt(f"{url}\n{mode}\n{key}".encode())


def headers(url, credential):
    if credential is None:
        return {}
    address, mode, key = cipher().decrypt(credential).decode().split("\n")
    if url != address:
        raise ValueError("Адрес ключа изменился")
    return {HEADERS[mode]: "Bearer " + key if mode == "bearer" else key}
