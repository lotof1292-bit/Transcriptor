"""Biblioteca local de perfiles de voz y paquetes Qwen para Transcriptor."""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any

VOICE_PACKS = {
    "clone-base": {
        "name": "Clonación de voz",
        "description": "Modelo Qwen3-TTS Base de 0.6B para clonar voces desde audios.",
        "repo_id": "Qwen/Qwen3-TTS-12Hz-0.6B-Base",
        "mode": "clone",
    },
    "voice-design": {
        "name": "Diseño de voz",
        "description": "Modelo Qwen3-TTS VoiceDesign de 1.7B para crear voces descritas por texto.",
        "repo_id": "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign",
        "mode": "design",
    },
}


def _safe_id(value: str) -> str:
    if not re.fullmatch(r"[a-f0-9]{32}", value or ""):
        raise ValueError("Identificador de perfil no válido")
    return value


class VoiceLibrary:
    """Almacena muestras y metadatos localmente; nunca sincroniza ni sube audios."""

    def __init__(self, root: str | Path | None = None):
        self.root = Path(root or os.environ.get(
            "STUDIO_VOICE_HOME", str(Path.home() / ".transcriptor" / "voices")
        )).expanduser().resolve()
        self.profiles_dir = self.root / "profiles"
        self.models_dir = self.root / "models"
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        self.models_dir.mkdir(parents=True, exist_ok=True)

    def _metadata_path(self, profile_id: str) -> Path:
        return self.profiles_dir / _safe_id(profile_id) / "profile.json"

    def list_profiles(self) -> list[dict[str, Any]]:
        profiles = []
        for metadata in self.profiles_dir.glob("*/profile.json"):
            try:
                data = json.loads(metadata.read_text(encoding="utf-8"))
                samples = data.get("samples", [])
                profiles.append({
                    "id": data["id"],
                    "name": data["name"],
                    "created_at": data["created_at"],
                    "sample_count": len(samples),
                    "samples": [
                        {"index": i, "duration_seconds": s["duration_seconds"],
                         "reference_text": s.get("reference_text", "")}
                        for i, s in enumerate(samples)
                    ],
                })
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return sorted(profiles, key=lambda item: item["created_at"], reverse=True)

    def create_profile(self, name: str, samples: list[dict[str, Any]]) -> dict[str, Any]:
        clean_name = " ".join((name or "").split())
        if not clean_name or len(clean_name) > 80:
            raise ValueError("El nombre debe tener entre 1 y 80 caracteres")
        if not samples or len(samples) > 5:
            raise ValueError("Agrega entre 1 y 5 muestras de voz")
        profile_id = uuid.uuid4().hex
        folder = self.profiles_dir / profile_id
        folder.mkdir(parents=True, exist_ok=False)
        stored = []
        try:
            for index, sample in enumerate(samples):
                raw = base64.b64decode(sample["audio_base64"], validate=True)
                if not raw or len(raw) > 8 * 1024 * 1024:
                    raise ValueError("Cada muestra debe ocupar como máximo 8 MB")
                filename = f"sample-{index + 1}.audio"
                (folder / filename).write_bytes(raw)
                stored.append({
                    "file": filename,
                    "duration_seconds": float(sample["duration_seconds"]),
                    "reference_text": str(sample.get("reference_text", ""))[:5000],
                })
            metadata = {
                "id": profile_id,
                "name": clean_name,
                "created_at": __import__("datetime").datetime.now(
                    __import__("datetime").timezone.utc
                ).isoformat(),
                "authorized": True,
                "samples": stored,
            }
            self._write_json(folder / "profile.json", metadata)
            return {
                "id": profile_id,
                "name": clean_name,
                "sample_count": len(stored),
                "created_at": metadata["created_at"],
            }
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    def get_sample(self, profile_id: str, sample_index: int = 0) -> tuple[bytes, str]:
        metadata_path = self._metadata_path(profile_id)
        if not metadata_path.is_file():
            raise FileNotFoundError("No existe ese perfil de voz")
        data = json.loads(metadata_path.read_text(encoding="utf-8"))
        samples = data.get("samples", [])
        if sample_index < 0 or sample_index >= len(samples):
            raise IndexError("La muestra seleccionada no existe")
        item = samples[sample_index]
        raw = (metadata_path.parent / item["file"]).read_bytes()
        return raw, item.get("reference_text", "")

    def add_sample(self, profile_id: str, sample: dict[str, Any]) -> dict[str, Any]:
        metadata_path = self._metadata_path(profile_id)
        if not metadata_path.is_file():
            raise FileNotFoundError("No existe ese perfil de voz")
        data = json.loads(metadata_path.read_text(encoding="utf-8"))
        samples = data.get("samples", [])
        if len(samples) >= 5:
            raise ValueError("Cada perfil admite hasta 5 muestras")
        raw = base64.b64decode(sample["audio_base64"], validate=True)
        if not raw or len(raw) > 8 * 1024 * 1024:
            raise ValueError("La muestra debe ocupar como máximo 8 MB")
        filename = f"sample-{len(samples) + 1}.audio"
        (metadata_path.parent / filename).write_bytes(raw)
        samples.append({
            "file": filename,
            "duration_seconds": float(sample["duration_seconds"]),
            "reference_text": str(sample.get("reference_text", ""))[:5000],
        })
        data["samples"] = samples
        self._write_json(metadata_path, data)
        return {"id": profile_id, "sample_count": len(samples)}

    def delete_profile(self, profile_id: str) -> None:
        metadata_path = self._metadata_path(profile_id)
        if not metadata_path.is_file():
            raise FileNotFoundError("No existe ese perfil de voz")
        shutil.rmtree(metadata_path.parent)

    def pack_path(self, pack_key: str) -> Path:
        if pack_key not in VOICE_PACKS:
            raise KeyError("Paquete de voz desconocido")
        return self.models_dir / pack_key

    def pack_status(self) -> list[dict[str, Any]]:
        result = []
        for key, pack in VOICE_PACKS.items():
            folder = self.pack_path(key)
            # A model is considered present only when it has actual weight files.
            weights = list(folder.rglob("*.safetensors")) if folder.is_dir() else []
            result.append({
                "id": key, "name": pack["name"], "description": pack["description"],
                "repo_id": pack["repo_id"], "mode": pack["mode"],
                "installed": bool(weights) and all(p.stat().st_size > 0 for p in weights),
                "local_path": str(folder) if folder.is_dir() else None,
            })
        return result

    @staticmethod
    def _write_json(path: Path, data: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=path.name, dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
