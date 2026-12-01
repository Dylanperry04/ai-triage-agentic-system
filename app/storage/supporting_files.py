"""Case-bound file receipts for the synthetic-data workflow."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
from typing import BinaryIO
from uuid import uuid4

from app.security.identity import AuthContext, azure_supervisor_demo_mode
from app.security.local_paths import credentialed_artifact_path, local_credentialed_research_mode, patient_data_mode
from app.security.redaction import redact_text

MAX_BYTES = 50 * 1024 * 1024
_CHUNK_BYTES = 1024 * 1024
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
_UPLOAD_ID = re.compile(r"[0-9a-f]{32}\Z")
_TYPES = {
    "application/dicom": (".dcm", ".dicom"),
    "application/pdf": (".pdf",),
    "image/bmp": (".bmp",),
    "image/heic": (".heic",),
    "image/heif": (".heif",),
    "image/jpeg": (".jpg", ".jpeg"),
    "image/png": (".png",),
    "image/tiff": (".tiff", ".tif"),
    "image/webp": (".webp",),
}


class InvalidSupportingFile(ValueError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def supporting_file_handoff_available(ctx: AuthContext, client_host: str | None) -> bool:
    if (patient_data_mode() or local_credentialed_research_mode() or not ctx.authenticated
            or os.environ.get("REAL_PATIENT_DATA", "").lower() == "true"):
        return False
    if not ctx.is_demo_stub:
        return ctx.source == "azure_trusted_header"
    if os.environ.get("WEBSITE_SITE_NAME") or azure_supervisor_demo_mode():
        return False
    try:
        return ipaddress.ip_address(client_host or "").is_loopback
    except ValueError:
        return False


def _case_directory(case_uid: str) -> Path:
    from app.config import settings

    root = credentialed_artifact_path(settings.processed_dir / "supporting_uploads", purpose="supporting files")
    return root / hashlib.sha256(case_uid.encode("utf-8")).hexdigest()


def _filename(name: str, media_type: str) -> str:
    raw = name.replace("\\", "/").split("/")[-1].strip()
    safe = _SAFE_NAME.sub("_", redact_text(raw)[:128]).strip("._-") or "supporting-file"
    extensions = _TYPES[media_type]
    return safe if Path(safe).suffix.lower() in extensions else safe[:120] + extensions[0]


def _signature(data: bytes) -> str | None:
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data[128:132] == b"DICM":
        return "application/dicom"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"BM") and len(data) >= 14:
        return "image/bmp"
    if data[4:8] == b"ftyp":
        if data[8:12] in (b"heic", b"heix", b"hevc", b"hevx"):
            return "image/heic"
        if data[8:12] in (b"mif1", b"msf1"):
            return "image/heif"
    return None


def store_supporting_file(case_uid: str, stream: BinaryIO, filename: str, content_type: str) -> dict:
    header = stream.read(512)
    if not header:
        raise InvalidSupportingFile(422, "Uploaded file was empty.")
    detected = _signature(header)
    declared = "application/dicom" if content_type == "image/dicom" else content_type
    heif_alias = {declared, detected} == {"image/heif", "image/heic"}
    if detected is None or (declared not in {detected, "application/octet-stream"} and not heif_alias):
        raise InvalidSupportingFile(415, "Choose a supported image, DICOM file or PDF with a matching file type.")

    upload_id = uuid4().hex
    filename = _filename(filename, detected)
    directory = _case_directory(case_uid)
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"{upload_id}_{filename}"
    pending = directory / f".{upload_id}.upload"
    manifest = directory / f"{upload_id}.json"
    pending_manifest = directory / f".{upload_id}.json"
    digest, size = hashlib.sha256(), 0
    try:
        with pending.open("xb") as out:
            chunk = header
            while chunk:
                size += len(chunk)
                if size > MAX_BYTES:
                    raise InvalidSupportingFile(413, "Supporting file exceeds the 50MB upload limit.")
                digest.update(chunk)
                out.write(chunk)
                chunk = stream.read(_CHUNK_BYTES)
        record = {
            "upload_id": upload_id, "filename": filename, "content_type": detected,
            "size_bytes": size, "sha256": digest.hexdigest(), "bytes_stored": True,
            "analysis_status": "uploaded_pending_clinician_review",
        }
        with pending_manifest.open("x", encoding="utf-8") as file:
            json.dump(record, file)
        pending.replace(destination)
        pending_manifest.replace(manifest)
        return record
    except Exception:
        pending.unlink(missing_ok=True)
        pending_manifest.unlink(missing_ok=True)
        destination.unlink(missing_ok=True)
        raise


def stored_supporting_file(case_uid: str, upload_id: str) -> tuple[dict, Path] | None:
    if not _UPLOAD_ID.fullmatch(upload_id):
        return None
    directory = _case_directory(case_uid)
    try:
        with (directory / f"{upload_id}.json").open(encoding="utf-8") as file:
            record = json.load(file)
        filename, media_type = record["filename"], record["content_type"]
        if (record.get("upload_id") != upload_id or record.get("bytes_stored") is not True
                or media_type not in _TYPES or _filename(filename, media_type) != filename):
            return None
        path = directory / f"{upload_id}_{filename}"
        if path.stat().st_size != record["size_bytes"]:
            return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return record, path


def public_supporting_file(record: dict) -> dict:
    return {key: record[key] for key in ("upload_id", "filename", "content_type", "size_bytes")}


def attached_supporting_file_ids(state: dict) -> list[str]:
    return list(dict.fromkeys(item["upload_id"] for item in state.get("scan_uploads") or []
                             if isinstance(item, dict) and item.get("bytes_stored") is True
                             and isinstance(item.get("upload_id"), str)))
