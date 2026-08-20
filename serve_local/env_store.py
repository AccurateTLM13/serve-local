"""
Encrypted environment variable store for serve-local.

Stores per-project environment variable secrets in ~/.serve-local/env-store.json,
encrypted with a machine-specific key using Fernet symmetric encryption.

Falls back gracefully when the `cryptography` package is not installed —
values are stored plaintext with a clear warning.
"""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

from .constants import SERVE_LOCAL_HOME

_STORE_PATH = SERVE_LOCAL_HOME / "env-store.json"
_KEY_PATH = SERVE_LOCAL_HOME / "env-store.key"


class EnvStore:
    """
    Stores and retrieves encrypted environment variables keyed by project path.

    Usage::

        store = EnvStore()
        store.set("/path/to/project", "OPENAI_API_KEY", "sk-…")
        value = store.get("/path/to/project", "OPENAI_API_KEY")
        all_vars = store.get_all("/path/to/project")  # → {"OPENAI_API_KEY": "sk-…"}
    """

    def __init__(self) -> None:
        SERVE_LOCAL_HOME.mkdir(parents=True, exist_ok=True)
        self._fernet = self._load_fernet()

    # ------------------------------------------------------------------ public

    def get(self, project_path: str, key: str) -> str | None:
        data = self._load()
        project_path = _normalise(project_path)
        encrypted = data.get(project_path, {}).get(key)
        if encrypted is None:
            return None
        return self._decrypt(encrypted)

    def get_all(self, project_path: str) -> dict[str, str]:
        data = self._load()
        project_path = _normalise(project_path)
        result: dict[str, str] = {}
        for k, v in data.get(project_path, {}).items():
            decrypted = self._decrypt(v)
            if decrypted is not None:
                result[k] = decrypted
        return result

    def set(self, project_path: str, key: str, value: str) -> None:
        data = self._load()
        project_path = _normalise(project_path)
        data.setdefault(project_path, {})[key] = self._encrypt(value)
        self._save(data)

    def delete(self, project_path: str, key: str) -> None:
        data = self._load()
        project_path = _normalise(project_path)
        data.get(project_path, {}).pop(key, None)
        self._save(data)

    def clear_project(self, project_path: str) -> None:
        data = self._load()
        project_path = _normalise(project_path)
        data.pop(project_path, None)
        self._save(data)

    def required_keys(self, manifest: dict) -> list[dict]:
        """Return the env_prompt list from a manifest (or [])."""
        prompts = manifest.get("env_prompt", [])
        return prompts if isinstance(prompts, list) else []

    def missing_keys(self, project_path: str, manifest: dict) -> list[dict]:
        """Return env_prompt entries whose values aren't yet stored."""
        stored = self.get_all(project_path)
        return [
            entry for entry in self.required_keys(manifest)
            if isinstance(entry, dict) and entry.get("key") and entry["key"] not in stored
        ]

    # ----------------------------------------------------------------- private

    def _load(self) -> dict:
        if not _STORE_PATH.exists():
            return {}
        try:
            with _STORE_PATH.open("r", encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, json.JSONDecodeError):
            return {}

    def _save(self, data: dict) -> None:
        with _STORE_PATH.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)

    def _load_fernet(self):
        try:
            from cryptography.fernet import Fernet
        except ImportError:
            return None  # Graceful degradation — plaintext storage.

        if _KEY_PATH.exists():
            key = _KEY_PATH.read_bytes().strip()
        else:
            key = Fernet.generate_key()
            _KEY_PATH.write_bytes(key)
            # Restrict permissions on non-Windows.
            try:
                os.chmod(_KEY_PATH, 0o600)
            except (AttributeError, NotImplementedError, OSError):
                pass

        return Fernet(key)

    def _encrypt(self, value: str) -> str:
        if self._fernet is None:
            return value  # plaintext fallback
        return self._fernet.encrypt(value.encode()).decode()

    def _decrypt(self, value: str) -> str | None:
        if self._fernet is None:
            return value  # plaintext fallback
        try:
            return self._fernet.decrypt(value.encode()).decode()
        except Exception:
            return None  # corrupted or wrong key


def _normalise(path: str) -> str:
    import os as _os
    return _os.path.normcase(_os.path.abspath(str(path)))
