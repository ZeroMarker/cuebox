"""Internet Archive public API provider: zero-key public domain & CC audio archive."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any
from urllib.error import URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from ..lineage import classify_variant, make_work_id
from ..models import Track
from . import MusicProvider

SEARCH_URL = "https://archive.org/advancedsearch.php"
METADATA_URL = "https://archive.org/metadata"
DOWNLOAD_BASE = "https://archive.org/download"
USER_AGENT = "cuebox/0.1 (https://github.com/cuebox)"
AUDIO_EXTS = (".mp3", ".ogg", ".flac", ".wav", ".m4a")


def _parse_length(raw: Any) -> float | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if ":" in text:
        parts = text.split(":")
        try:
            if len(parts) == 2:
                return float(parts[0]) * 60.0 + float(parts[1])
            if len(parts) == 3:
                return float(parts[0]) * 3600.0 + float(parts[1]) * 60.0 + float(parts[2])
        except ValueError:
            return None
    try:
        return float(text)
    except ValueError:
        return None


def _as_list(val: Any) -> list[str]:
    if not val:
        return []
    if isinstance(val, list):
        return [str(v).strip() for v in val if str(v).strip()]
    return [str(val).strip()] if str(val).strip() else []


def _pick_archive_audio(files: list[dict[str, Any]]) -> dict[str, Any] | None:
    candidates = [
        f for f in files
        if isinstance(f, dict) and str(f.get("name", "")).lower().endswith(AUDIO_EXTS)
    ]
    if not candidates:
        return None

    def _score(f: dict[str, Any]) -> tuple[int, int]:
        name = str(f.get("name", "")).lower()
        is_orig = 0 if f.get("source") == "original" else 1
        ext_rank = next((i for i, ext in enumerate(AUDIO_EXTS) if name.endswith(ext)), len(AUDIO_EXTS))
        # Prefer mp3/ogg derivatives or originals cleanly; avoid 64kbps low-bitrate if VBR/original exists
        is_64k = 1 if "64kb" in name else 0
        return (is_64k, ext_rank + is_orig)

    candidates.sort(key=_score)
    return candidates[0]


def _safe_filename(identifier: str, ext: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", identifier).strip("_") or "item"
    return f"archive_{cleaned}{ext}"


class InternetArchiveProvider(MusicProvider):
    name = "archive"

    def __init__(self, timeout: float = 15.0) -> None:
        self.timeout = timeout

    def _get_json(self, url: str) -> Any:
        req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        with urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _to_track_from_doc(self, doc: dict[str, Any]) -> Track:
        identifier = str(doc["identifier"])
        title_raw = doc.get("title")
        title = title_raw[0] if isinstance(title_raw, list) and title_raw else str(title_raw or identifier)
        creator_list = _as_list(doc.get("creator"))
        artist = ", ".join(creator_list) if creator_list else "Internet Archive"
        subjects = _as_list(doc.get("subject"))

        variant_type, vocals = classify_variant(title, tags=subjects)
        work_id, _ = make_work_id(title)

        lic = doc.get("licenseurl")
        license_note = str(lic) if lic else "Internet Archive (verify item license on page_url)"

        return Track(
            id=f"{self.name}:{identifier}",
            work_id=work_id,
            source=self.name,
            source_id=identifier,
            title=title,
            artist=artist,
            variant_type=variant_type,
            mood=subjects[:4],
            vocals=vocals,
            page_url=f"https://archive.org/details/{identifier}",
            license_note=license_note,
            extra={"tags": subjects},
        )

    def search(self, query: str, limit: int = 10) -> list[Track]:
        q_expr = f"mediatype:audio AND ({query})"
        params = [
            ("q", q_expr),
            ("fl[]", "identifier"),
            ("fl[]", "title"),
            ("fl[]", "creator"),
            ("fl[]", "subject"),
            ("fl[]", "licenseurl"),
            ("rows", str(limit)),
            ("output", "json"),
        ]
        data = self._get_json(f"{SEARCH_URL}?{urlencode(params)}")
        docs = (data.get("response") or {}).get("docs") or []
        return [self._to_track_from_doc(doc) for doc in docs[:limit] if doc.get("identifier")]

    def get_track(self, source_id: str) -> Track | None:
        try:
            meta = self._get_json(f"{METADATA_URL}/{quote(source_id)}")
        except (URLError, TimeoutError, ValueError):
            return None
        info = meta.get("metadata") or {}
        if not info:
            return None
        chosen = _pick_archive_audio(meta.get("files") or [])
        preview_url = (
            f"{DOWNLOAD_BASE}/{quote(source_id)}/{quote(str(chosen['name']))}"
            if chosen and chosen.get("name")
            else None
        )
        duration = _parse_length(chosen.get("length")) if chosen else None

        doc = {
            "identifier": source_id,
            "title": info.get("title") or source_id,
            "creator": info.get("creator"),
            "subject": info.get("subject"),
            "licenseurl": info.get("licenseurl"),
        }
        track = self._to_track_from_doc(doc)
        track.preview_url = preview_url
        track.duration = duration
        if chosen and chosen.get("name"):
            track.extra["audio_file"] = chosen["name"]
        return track

    def get_related(self, source_id: str, limit: int = 10) -> list[Track]:
        base = self.get_track(source_id)
        if not base:
            return []
        terms = (base.extra.get("tags") or [])[:2] or [base.artist]
        query = " ".join(terms)
        results = self.search(query, limit=limit + 1)
        return [t for t in results if t.id != base.id][:limit]

    def download(self, track: Track, dest_dir: Path) -> Path:
        url = track.preview_url
        audio_name = track.extra.get("audio_file")
        if not url:
            refreshed = self.get_track(track.source_id)
            if refreshed:
                url = refreshed.preview_url
                audio_name = refreshed.extra.get("audio_file")
                track.preview_url = url
                if refreshed.duration is not None and track.duration is None:
                    track.duration = refreshed.duration
        if not url:
            raise ValueError(f"Internet Archive item '{track.source_id}' has no downloadable audio file")
        ext = Path(str(audio_name or url)).suffix.lower() or ".mp3"
        if ext not in AUDIO_EXTS:
            ext = ".mp3"
        dest_dir.mkdir(parents=True, exist_ok=True)
        out_path = dest_dir / _safe_filename(track.source_id, ext)
        req = Request(url, headers={"User-Agent": USER_AGENT})
        with urlopen(req, timeout=max(self.timeout, 45.0)) as resp, out_path.open("wb") as handle:
            while chunk := resp.read(256 * 1024):
                handle.write(chunk)
        return out_path
