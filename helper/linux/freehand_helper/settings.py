"""What the Helper remembers once it is paired: which FreeHand, which computer, and its key.

The key (the device token) is the secret. It goes in the desktop's own secret store (GNOME
Keyring, through libsecret) where there is one, and otherwise in a file only this person's
user can read, as FreeHand does for its own key (design note, "Safety"). The rest (the
address, the id and the name) is not secret and sits in a small settings file.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "freehand-helper"


@dataclass(frozen=True)
class Settings:
    server: str = ""
    device_id: str = ""
    name: str = ""

    @property
    def paired(self) -> bool:
        return bool(self.server and self.device_id)


class TokenStore(Protocol):
    def get(self) -> str: ...
    def set(self, token: str) -> None: ...
    def clear(self) -> None: ...


def _private_dir(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass


def _write_private(path: Path, text: str) -> None:
    """Write a file that only this user can read, with no moment when anyone else could."""
    _private_dir(path.parent)
    temporary = path.with_name(path.name + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(temporary, path)


class FileTokens:
    """The key in a file that only this user can read."""

    def __init__(self, directory: Path | None = None):
        self.path = (directory or config_dir()) / "token"

    def get(self) -> str:
        try:
            return self.path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def set(self, token: str) -> None:
        _write_private(self.path, token)

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


class KeyringTokens:
    """The key in the desktop's secret store (GNOME Keyring), through libsecret."""

    ATTRIBUTES = {"application": "freehand-helper", "what": "device token"}

    def __init__(self, secret=None):
        if secret is None:
            import gi
            gi.require_version("Secret", "1")
            from gi.repository import Secret as secret
        self.secret = secret
        self.schema = secret.Schema.new("org.freehand.Helper", secret.SchemaFlags.NONE,
                                        {"application": secret.SchemaAttributeType.STRING,
                                         "what": secret.SchemaAttributeType.STRING})

    def get(self) -> str:
        return self.secret.password_lookup_sync(self.schema, self.ATTRIBUTES, None) or ""

    def set(self, token: str) -> None:
        stored = self.secret.password_store_sync(self.schema, self.ATTRIBUTES, self.secret.COLLECTION_DEFAULT,
                                                 "FreeHand Helper", token, None)
        if not stored:
            raise OSError("The keyring would not keep the key.")

    def clear(self) -> None:
        self.secret.password_clear_sync(self.schema, self.ATTRIBUTES, None)


def choose_tokens(directory: Path | None = None, keyring=KeyringTokens) -> TokenStore:
    """The keyring if this desktop has a working one, otherwise a private file."""
    try:
        store = keyring()
        store.get()  # a locked or missing keyring fails here, before anything depends on it
        return store
    except Exception:
        return FileTokens(directory)


class Store:
    """Settings and the key, kept apart.

    The key lives in one place, but both are always looked in: the desktop's secret store (the first
    choice) and the private file. So a key saved in the file while there was no keyring is still found,
    and cleared, when a keyring works later. A keyring that refuses or fails falls back to the file.
    """

    def __init__(self, directory: Path | None = None, tokens: TokenStore | None = None):
        self.directory = directory or config_dir()
        self.path = self.directory / "settings.json"
        self.tokens = tokens or choose_tokens(self.directory)
        self.file = self.tokens if isinstance(self.tokens, FileTokens) else FileTokens(self.directory)

    def load(self) -> Settings:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return Settings(str(data.get("server", "")), str(data.get("device_id", "")), str(data.get("name", "")))
        except (OSError, ValueError, AttributeError):
            return Settings()

    def token(self) -> str:
        try:
            found = self.tokens.get()
        except Exception:
            found = ""
        return found or self.file.get()

    def save(self, settings: Settings, token: str) -> None:
        # The key first: settings that point at a key that was never kept would look paired.
        try:
            self.tokens.set(token)
            if self.file is not self.tokens:
                self.file.clear()  # never leave an old copy in the other place
        except Exception:
            self.file.set(token)  # the secret store would not keep it: the private file will
        _write_private(self.path, json.dumps({"server": settings.server, "device_id": settings.device_id,
                                              "name": settings.name}, indent=2))

    def forget(self) -> None:
        """Unpair: the key (wherever it is) and the device id go; the address stays, so pairing again is quicker."""
        try:
            self.tokens.clear()
        except Exception:
            pass
        self.file.clear()
        current = self.load()
        _write_private(self.path, json.dumps({"server": current.server, "device_id": "", "name": current.name}, indent=2))
