"""Isolated per-source credential custody (ADR-0004, ADR-0006)."""

from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path
import tempfile
from types import MappingProxyType

from beaverlife.core.models import ValidationError, SOURCE_RE


class CredentialStore:
    """Local 0600 JSON store exposing each source only its own secrets."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _validate(self, source: str, key: str | None = None) -> None:
        if not SOURCE_RE.match(source):
            raise ValidationError(f"Invalid credential source: {source!r}")
        if key is not None and (not isinstance(key, str) or not key.strip()):
            raise ValidationError("Credential key must be a non-empty string")

    def _load_all(self) -> dict[str, dict[str, str]]:
        if not self.path.exists():
            return {}
        raw = json.loads(self.path.read_text("utf-8"))
        if not isinstance(raw, dict):
            return {}
        return {
            str(src): {str(k): str(v) for k, v in entries.items()}
            for src, entries in raw.items()
            if isinstance(entries, dict)
        }

    def _save_all(self, data: dict[str, dict[str, str]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=self.path.parent, prefix=".cred-", suffix=".tmp")
        try:
            os.chmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2, sort_keys=True)
            os.replace(tmp_name, self.path)
            os.chmod(self.path, 0o600)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    def set(self, source: str, key: str, value: str) -> None:
        self._validate(source, key)
        data = self._load_all()
        data.setdefault(source, {})[key] = value
        self._save_all(data)

    def delete(self, source: str, key: str) -> bool:
        self._validate(source, key)
        data = self._load_all()
        bucket = data.get(source)
        if not bucket or key not in bucket:
            return False
        del bucket[key]
        if not bucket:
            del data[source]
        self._save_all(data)
        return True

    def list_keys(self, source: str) -> list[str]:
        self._validate(source)
        data = self._load_all()
        return sorted(data.get(source, {}).keys())

    def get_for_source(self, source: str) -> Mapping[str, str]:
        self._validate(source)
        data = self._load_all()
        return MappingProxyType(dict(data.get(source, {})))
