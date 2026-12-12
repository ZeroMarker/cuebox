"""Openverse public API provider: zero-key CC-licensed audio (Jamendo, Wikimedia, Freesound)."""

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

API_BASE = "https://api.openverse.org/v1/audio"
USER_AGENT = "cuebox/0.1 (https://github.com/cuebox)"


def _ext_from_item(url: str | None, filetype: str | None) -> str:
    if filetype and filetype.isalnum():
        return filetype.lower()
    if url:
        suffix = Path(urlparse(url).path).suffix.lstrip(".").lower()
        if suffix and len(suffix) <= 5 and suffix.isalnum():
            return suffix
    return "mp3"


class OpenverseProvider(MusicProvider):
    name = "openverse"

    def __init__(self, timeout: float = 15.0) -> None:
        self.timeout = timeout

    def _get_json(self, url: str) -> Any:
        req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        with urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _to_track(self, item: dict[str, Any]) -> Track:
        source_id = str(item["id"])
        title = item.get("title") or "Untitled"
        artist = item.get("creator") or "Unknown"

        raw_tags = item.get("tags") or []
        tags = [
            str(t["name"]).strip()
            for t in raw_tags
            if isinstance(t, dict) and t.get("name")
        ]
        genres = [str(g) for g in (item.get("genres") or []) if g]
        category = item.get("category")
        mood_list = genres + ([str(category)] if category else [])

        variant_type, vocals = classify_variant(title, tags=tags)
        work_id, _ = make_work_id(title)

        duration_ms = item.get("duration")
        duration = round(float(duration_ms) / 1000.0, 3) if duration_ms is not None else None

        license_code = item.get("license")
        license_ver = item.get("license_version")
        license_url = item.get("license_url")
        attribution = item.get("attribution")
        if attribution:
            license_note = attribution
        elif license_code:
            ver_part = f" {license_ver}" if license_ver else ""
            url_part = f" ({license_url})" if license_url else ""
            license_note = f"CC {str(license_code).upper()}{ver_part}{url_part}"
        else:
            license_note = "Openverse CC audio (verify license before commercial use)"

        return Track(
            id=f"{self.name}:{source_id}",
            work_id=work_id,
            source=self.name,
            source_id=source_id,
            title=title,
            artist=artist,
            variant_type=variant_type,
            duration=duration,
            mood=mood_list,
            vocals=vocals,
            preview_url=item.get("url"),
            page_url=item.get("foreign_landing_url") or item.get("detail_url"),
            license_note=license_note,
            extra={
                "tags": tags,
                "upstream_source": item.get("source") or item.get("provider"),
                "filetype": item.get("filetype"),
                "bit_rate": item.get("bit_rate"),
                "sample_rate": item.get("sample_rate"),
                "license": license_code,
                "license_url": license_url,
            },
        )

    def search(self, query: str, limit: int = 10) -> list[Track]:
        params = {"q": query, "page_size": max(1, min(limit, 50))}
        data = self._get_json(f"{API_BASE}/?{urlencode(params)}")
        return [self._to_track(item) for item in (data.get("results") or [])[:limit]]

    def get_track(self, source_id: str) -> Track | None:
        try:
            item = self._get_json(f"{API_BASE}/{source_id}/")
        except (URLError, TimeoutError, ValueError):
            return None
        return self._to_track(item) if isinstance(item, dict) and item.get("id") else None

    def get_related(self, source_id: str, limit: int = 10) -> list[Track]:
        try:
            data = self._get_json(f"{API_BASE}/{source_id}/related/")
        except (URLError, TimeoutError, ValueError):
            return []
        return [self._to_track(item) for item in (data.get("results") or [])[:limit]]

    def download(self, track: Track, dest_dir: Path) -> Path:
        url = track.preview_url
        if not url:
            refreshed = self.get_track(track.source_id)
            url = refreshed.preview_url if refreshed else None
        if not url:
            raise ValueError(f"Track {track.id} has no downloadable audio URL")
        ext = _ext_from_item(url, track.extra.get("filetype"))
        dest_dir.mkdir(parents=True, exist_ok=True)
        out_path = dest_dir / f"openverse_{track.source_id}.{ext}"
        req = Request(url, headers={"User-Agent": USER_AGENT})
        with urlopen(req, timeout=max(self.timeout, 30.0)) as resp, out_path.open("wb") as handle:
            while chunk := resp.read(256 * 1024):
                handle.write(chunk)
        return out_path
