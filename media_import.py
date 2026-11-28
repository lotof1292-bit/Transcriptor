"""Safe temporary media import helpers for Transcriptor.

Only public HTTP(S) URLs are accepted. Downloads are stored in the caller's
temporary directory and are never kept as permanent user files.
"""
from __future__ import annotations

import ipaddress
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

MIN_FREE_BYTES = 100 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 1024 * 1024 * 1024


class MediaImportError(RuntimeError):
    """A user-facing error while importing a remote media URL."""


def validate_public_media_url(url: str) -> str:
    """Validate and normalize a public HTTP(S) media URL."""
    value = (url or "").strip()
    if not value:
        raise MediaImportError("Pega un enlace antes de iniciar la descarga.")

    try:
        parsed = urlsplit(value)
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").rstrip(".").lower()
        if scheme not in {"http", "https"}:
            raise MediaImportError("Solo se admiten enlaces públicos HTTP o HTTPS.")
        if not host or parsed.username or parsed.password:
            raise MediaImportError("El enlace no es válido o contiene credenciales.")
        if host == "localhost" or host.endswith((".localhost", ".local")):
            raise MediaImportError("Por seguridad, no se admiten direcciones locales.")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None and (not address.is_global):
            raise MediaImportError("Por seguridad, no se admiten direcciones IP privadas o locales.")
        if any(ord(char) < 32 for char in value):
            raise MediaImportError("El enlace contiene caracteres no válidos.")
        return urlunsplit((scheme, parsed.netloc, parsed.path, parsed.query, ""))
    except MediaImportError:
        raise
    except Exception as exc:
        raise MediaImportError("No se pudo interpretar el enlace.") from exc


def download_media_to_temp(url: str, destination: str, status_callback=None):
    """Download one public media item with yt-dlp into a temporary folder."""
    safe_url = validate_public_media_url(url)
    target_dir = Path(destination)
    target_dir.mkdir(parents=True, exist_ok=True)
    free_bytes = shutil.disk_usage(target_dir).free
    if free_bytes < MIN_FREE_BYTES:
        raise MediaImportError(
            "Hay menos de 100 MB libres. Libera espacio antes de descargar el contenido."
        )

    def report_progress(data):
        state = data.get("status")
        if state == "downloading":
            downloaded = int(data.get("downloaded_bytes") or 0)
            if downloaded > MAX_DOWNLOAD_BYTES:
                raise MediaImportError("La descarga superó el límite temporal de 1 GB y se canceló.")
            if shutil.disk_usage(target_dir).free < MIN_FREE_BYTES:
                raise MediaImportError("Queda poco espacio libre; se canceló la descarga para proteger el equipo.")
            if status_callback:
                percent = (data.get("_percent_str") or "").strip()
                speed = (data.get("_speed_str") or "").strip()
                status_callback(f"Descargando temporalmente… {percent} {speed}".strip())
        elif state == "finished" and status_callback:
            status_callback("Descarga recibida. Verificando archivo…")

    try:
        import yt_dlp

        options = {
            "format": "bestaudio/best",
            "outtmpl": str(target_dir / "media.%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "restrictfilenames": True,
            "socket_timeout": 30,
            "retries": 2,
            "fragment_retries": 2,
            "max_filesize": MAX_DOWNLOAD_BYTES,
            "progress_hooks": [report_progress],
        }
        with yt_dlp.YoutubeDL(options) as downloader:
            info = downloader.extract_info(safe_url, download=True)

        candidates = []
        if info.get("filepath"):
            candidates.append(info["filepath"])
        for item in info.get("requested_downloads") or []:
            if item.get("filepath"):
                candidates.append(item["filepath"])
        try:
            candidates.append(downloader.prepare_filename(info))
        except Exception:
            pass

        media_path = next(
            (Path(candidate) for candidate in candidates if candidate and Path(candidate).is_file()),
            None,
        )
        if media_path is None:
            matches = [path for path in target_dir.iterdir() if path.is_file()]
            media_path = matches[0] if len(matches) == 1 else None
        if media_path is None or media_path.stat().st_size == 0:
            raise MediaImportError("La plataforma no entregó un archivo descargable.")
        if media_path.stat().st_size > MAX_DOWNLOAD_BYTES:
            raise MediaImportError("El archivo supera el límite temporal de 1 GB.")
        return str(media_path), info
    except MediaImportError:
        raise
    except Exception as exc:
        detail = str(exc).strip()
        raise MediaImportError(
            "No se pudo obtener el contenido desde ese enlace. Puede ser privado, "
            "requerir acceso, estar restringido o haber cambiado la plataforma. "
            "También puedes importar el archivo manualmente.\n\n"
            f"Detalle: {detail[:700]}"
        ) from exc


def extract_audio_for_transcription(media_path: str, destination: str, status_callback=None) -> str:
    """Convert media to mono 16 kHz WAV when FFmpeg is installed.

    If FFmpeg is unavailable or cannot decode this source, return the original
    media path; faster-whisper can decode common audio/video formats itself.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        if status_callback:
            status_callback("FFmpeg no está disponible; Whisper procesará el archivo original.")
        return media_path

    source = Path(media_path)
    output = Path(destination) / "audio_16khz_mono.wav"
    if status_callback:
        status_callback("Extrayendo audio con FFmpeg…")
    command = [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(source), "-vn", "-ac", "1", "-ar", "16000",
        "-c:a", "pcm_s16le", str(output),
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode == 0 and output.is_file() and output.stat().st_size > 44:
            return str(output)
        output.unlink(missing_ok=True)
        if status_callback:
            status_callback("No se pudo convertir con FFmpeg; se intentará transcribir el archivo original.")
        return media_path
    except (OSError, subprocess.TimeoutExpired):
        output.unlink(missing_ok=True)
        if status_callback:
            status_callback("La extracción tardó demasiado o FFmpeg no pudo iniciarse; se usará el original.")
        return media_path
