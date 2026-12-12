"""ccMixter public API provider: zero-key CC UGC music with native Remix lineage."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from ..lineage import classify_variant, make_work_id
from ..models import Track
from . import MusicProvider

API_ENDPOINT = "http://ccmixter.org/api/query"
USER_AGENT = "cuebox/0.1 (https://github.com/cuebox)"
PREFERRED_EXTS = ("mp3", "ogg", "flac", "wav", "m4a")


def _parse_mmss(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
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


def _pick_audio_file(files: list[dict[str, Any]]) -> dict[str, Any] | None:
    audio_files = [
        f for f in files
        if isinstance(f, dict) and f.get("download_url")
    ]
    if not audio_files:
        return None
    for ext in PREFERRED_EXTS:
        for f in audio_files:
            fmt = (f.get("file_format_info") or {}).get("default-ext", "").lower()
            name = str(f.get("file_name", "")).lower()
            if fmt == ext or name.endswith(f".{ext}"):
                return f
    return audio_files[0]


class CcMixterProvider(MusicProvider):
    name = "ccmixter"

    def __init__(self, timeout: float = 15.0) -> None:
        self.timeout = timeout

    def _query(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        query = {"f": "json", **params}
        url = f"{API_ENDPOINT}?{urlencode(query)}"
        req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        with urlopen(req, timeout=self.timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return payload if isinstance(payload, list) else []

    def _to_track(self, item: dict[str, Any], parent_ids: list[str] | None = None) -> Track:
        source_id = str(item["upload_id"])
        title = item.get("upload_name") or "Untitled"
        artist = item.get("user_real_name") or item.get("user_name") or "Unknown"

        extra_meta = item.get("upload_extra") or {}
        usertags_raw = extra_meta.get("usertags") or ""
        tags = [t.strip() for t in str(usertags_raw).split(",") if t.strip()]

        bpm_raw = extra_meta.get("bpm")
        bpm: float | None = None
        if bpm_raw:
            try:
                bpm_val = float(bpm_raw)
                if bpm_val > 0:
                    bpm = bpm_val
            except (TypeError, ValueError):
                pass

        chosen = _pick_audio_file(item.get("files") or [])
        preview_url = chosen.get("download_url") if chosen else None
        fmt_info = (chosen.get("file_format_info") or {}) if chosen else {}
        duration = _parse_mmss(fmt_info.get("ps"))

        is_remix = bool(parent_ids) or "remix" in (item.get("upload_tags") or "").lower()
        variant_type, vocals = classify_variant(title, tags=tags, is_remix=is_remix)
        work_id, _ = make_work_id(title)

        lic_name = item.get("license_name") or "CC"
        lic_url = item.get("license_url")
        license_note = f"{lic_name} ({lic_url})" if lic_url else lic_name

        return Track(
            id=f"{self.name}:{source_id}",
            work_id=work_id,
            source=self.name,
            source_id=source_id,
            title=title,
            artist=artist,
            variant_type=variant_type,
            duration=duration,
            bpm=bpm,
            mood=tags[:4],
            vocals=vocals,
            preview_url=preview_url,
            page_url=item.get("file_page_url"),
            license_note=license_note,
            extra={
                "tags": tags,
                "parent_track_ids": parent_ids or [],
                "filetype": fmt_info.get("default-ext"),
                "license_url": lic_url,
            },
        )

    def search(self, query: str, limit: int = 10) -> list[Track]:
        items = self._query({"search": query, "limit": limit})
        return [self._to_track(item) for item in items[:limit]]

    def get_track(self, source_id: str) -> Track | None:
        try:
            items = self._query({"ids": source_id})
        except (URLError, TimeoutError, ValueError):
            return None
        return self._to_track(items[0]) if items else None

    def get_remixes(self, source_id: str, limit: int = 10) -> list[Track]:
        """Discover child remixes and parent source tracks natively via ccMixter API."""
        found: list[Track] = []
        seen = {f"{self.name}:{source_id}"}

        try:
            children = self._query({"remixes": source_id, "limit": limit})
            for item in children:
                track = self._to_track(item, parent_ids=[source_id])
                if track.id not in seen:
                    seen.add(track.id)
                    found.append(track)
        except (URLError, TimeoutError, ValueError):
            pass

        try:
            parents = self._query({"parents": source_id, "limit": limit})
            for item in parents:
                track = self._to_track(item)
                if track.id not in seen:
                    seen.add(track.id)
                    found.append(track)
        except (URLError, TimeoutError, ValueError):
            pass

        return found[:limit]

    def get_related(self, source_id: str, limit: int = 10) -> list[Track]:
        base = self.get_track(source_id)
        if not base:
            return []
        tags = (base.extra.get("tags") or [])[:2]
        try:
            items = self._query({"tags": ",".join(tags), "limit": limit + 1}) if tags else self._query({"search": base.artist, "limit": limit + 1})
        except (URLError, TimeoutError, ValueError):
            return []
        tracks = [self._to_track(item) for item in items]
        return [t for t in tracks if t.id != base.id][:limit]

    def download(self, track: Track, dest_dir: Path) -> Path:
        url = track.preview_url
        if not url:
            refreshed = self.get_track(track.source_id)
            url = refreshed.preview_url if refreshed else None
        if not url:
            raise ValueError(f"Track {track.id} has no downloadable audio URL")
        ext = (track.extra.get("filetype") or Path(urlparse(url).path).suffix.lstrip(".") or "mp3").lower()
        dest_dir.mkdir(parents=True, exist_ok=True)
        out_path = dest_dir / f"ccmixter_{track.source_id}.{ext}"
        req = Request(url, headers={"User-Agent": USER_AGENT})
        with urlopen(req, timeout=max(self.timeout, 30.0)) as resp, out_path.open("wb") as handle:
            while chunk := resp.read(256 * 1024):
                handle.write(chunk)
        return out_path
