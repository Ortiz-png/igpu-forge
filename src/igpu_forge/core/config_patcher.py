"""Parcheador seguro, atomico y 100% reversible de configuraciones externas."""

from __future__ import annotations

import configparser
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from igpu_forge.core.models import ConfigBackupRecord

ALLOWED_EXTENSIONS = frozenset({".json", ".ini", ".cfg", ".conf", ".txt"})
FORBIDDEN_EXTENSIONS = frozenset(
    {
        ".exe",
        ".dll",
        ".sys",
        ".drv",
        ".ocx",
        ".com",
        ".bat",
        ".cmd",
        ".ps1",
        ".sav",
        ".save",
        ".dat",
        ".pak",
        ".vpk",
        ".bsa",
        ".esm",
        ".esp",
    }
)


class UnsafePathError(ValueError):
    """Error lanzado cuando se intenta modificar un archivo protegido o no permitido."""


def sha256_file(path: Path) -> str:
    """Calcula SHA-256 en streaming de un archivo."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_safe_config_path(target: Path) -> None:
    """Valida que la ruta sea un archivo de configuracion de texto permitido."""
    suffix = target.suffix.lower()
    if suffix in FORBIDDEN_EXTENSIONS:
        raise UnsafePathError(f"Extension prohibida por politica de seguridad: {target.name}")
    if suffix not in ALLOWED_EXTENSIONS:
        raise UnsafePathError(
            f"Extension no permitida '{suffix}' para parcheo seguro. Permitidas: {sorted(ALLOWED_EXTENSIONS)}"
        )

    normalized = str(target.resolve()).lower()
    protected_prefixes = ("c:\\windows\\", "c:\\program files\\windowsapps\\")
    if any(normalized.startswith(prefix) for prefix in protected_prefixes):
        raise UnsafePathError(f"Ruta del sistema protegida: {target}")


def atomic_write_text(target: Path, content: str, encoding: str = "utf-8") -> None:
    """Escribe contenido de forma atomica mediante archivo temporal y os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".igpu_forge_", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _deep_merge(base: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, val in updates.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = val
    return merged


class ConfigPatcher:
    """Gestiona respaldos con SHA-256, parcheo seguro y restauracion integra."""

    @staticmethod
    def backup_file(target: Path, backup_dir: Path) -> ConfigBackupRecord:
        validate_safe_config_path(target)
        resolved = target.resolve()
        if not resolved.exists():
            return ConfigBackupRecord(
                target_path=str(resolved),
                backup_path=None,
                existed_before=False,
                original_sha256=None,
            )

        backup_dir.mkdir(parents=True, exist_ok=True)
        original_hash = sha256_file(resolved)
        safe_name = f"{resolved.stem}_{original_hash[:12]}{resolved.suffix}.bak"
        backup_path = (backup_dir / safe_name).resolve()
        shutil.copy2(resolved, backup_path)
        return ConfigBackupRecord(
            target_path=str(resolved),
            backup_path=str(backup_path),
            existed_before=True,
            original_sha256=original_hash,
        )

    @classmethod
    def patch_json(
        cls,
        target: Path,
        updates: dict[str, Any],
        backup_dir: Path,
        merge: bool = True,
    ) -> ConfigBackupRecord:
        validate_safe_config_path(target)
        record = cls.backup_file(target, backup_dir)

        current: dict[str, Any] = {}
        if merge and target.exists():
            raw = target.read_text(encoding="utf-8").strip()
            if raw:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    current = parsed

        new_payload = _deep_merge(current, updates) if merge else dict(updates)
        serialized = json.dumps(new_payload, indent=2, ensure_ascii=False) + "\n"
        atomic_write_text(target, serialized)
        record.patched_sha256 = sha256_file(target)
        return record

    @classmethod
    def patch_ini(
        cls,
        target: Path,
        updates: dict[str, dict[str, Any]],
        backup_dir: Path,
    ) -> ConfigBackupRecord:
        validate_safe_config_path(target)
        record = cls.backup_file(target, backup_dir)

        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str  # Preservar capitalizacion original de claves INI
        if target.exists():
            parser.read(target, encoding="utf-8")

        for section, kv_map in updates.items():
            if not parser.has_section(section):
                parser.add_section(section)
            for key, val in kv_map.items():
                parser.set(section, str(key), str(val))

        from io import StringIO

        buf = StringIO()
        parser.write(buf)
        atomic_write_text(target, buf.getvalue())
        record.patched_sha256 = sha256_file(target)
        return record

    @staticmethod
    def restore_backup(record: ConfigBackupRecord) -> dict[str, Any]:
        target = Path(record.target_path)
        validate_safe_config_path(target)

        if not record.existed_before:
            removed = False
            if target.exists():
                target.unlink()
                removed = True
            return {"target": str(target), "action": "removed_created_file", "changed": removed, "ok": True}

        if not record.backup_path:
            return {"target": str(target), "action": "missing_backup_path", "ok": False}

        backup = Path(record.backup_path)
        if not backup.exists():
            if target.exists() and record.original_sha256 and sha256_file(target) == record.original_sha256:
                return {"target": str(target), "action": "already_original", "ok": True}
            return {"target": str(target), "action": "backup_not_found", "ok": False}

        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_copy = target.with_name(f".restore_{target.name}.tmp")
        shutil.copy2(backup, tmp_copy)
        os.replace(tmp_copy, target)

        restored_hash = sha256_file(target)
        integrity_ok = (record.original_sha256 is None) or (restored_hash == record.original_sha256)
        return {
            "target": str(target),
            "action": "restored_from_backup",
            "ok": integrity_ok,
            "sha256": restored_hash,
        }

    @classmethod
    def restore_all(cls, records: list[ConfigBackupRecord]) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for record in reversed(records):
            results.append(cls.restore_backup(record))
        return results
