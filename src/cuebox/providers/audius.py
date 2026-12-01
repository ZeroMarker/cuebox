"""Audius public API provider: UGC search, Remix lineage, and audio streaming."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ..lineage import classify_variant, make_work_id
from ..models import Track
from . import MusicProvider

APP_NAME = "cuebox"
DISCOVERY_ENDPOINT = "https://api.audius.co"
FALLBACK_HOSTS = [
    "https://discoveryprovider.audius.co",
    "https://discoveryprovider2.audius.co",
    "https://discoveryprovider3.audius.co",
]


class AudiusProvider(MusicProvider):
    name = "audius"

    def __init__(self, host: str | None = None, timeout: float = 15.0) -> None:
        self._host = host
        self.timeout = timeout

    def _get_json(self, url: str) -> Any:
        req = Request(url, headers={"User-Agent": "cuebox/0.1", "Accept": "application/json"})
        with urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _resolve_host(self) -> str:
        if self._host:
            return self._host
        try:
            payload = self._get_json(DISCOVERY_ENDPOINT)
            hosts = payload.get("data") or []
            if hosts:
                self._host = hosts[0].rstrip("/")
                return self._host
        except (URLError, TimeoutError, ValueError, KeyError):
            pass
        self._host = FALLBACK_HOSTS[0]
        return self._host

    def _api(self, path: str, params: dict[str, Any] | None = None) -> Any:
        host = self._resolve_host()
        query = {"app_name": APP_NAME, **(params or {})}
        url = f"{host}/v1{path}?{urlencode(query)}"
        return self._get_json(url)

    def _to_track(self, item: dict[str, Any]) -> Track:
        source_id = str(item["id"])
        title = item.get("title") or "Untitled"
        user = item.get("user") or {}
        artist = user.get("name") or user.get("handle") or "Unknown"
        tags_raw = item.get("tags") or ""
        tags = [t.strip() for t in tags_raw.split(",") if t.strip()] if isinstance(tags_raw, str) else []
        mood_list = [m for m in [item.get("mood"), item.get("genre")] if m]
        remix_of = (item.get("remix_of") or {}).get("tracks") or []
        parent_ids = [str(r["parent_track_id"]) for r in remix_of if r.get("parent_track_id")]

        variant_type, vocals = classify_variant(title, tags=tags, is_remix=bool(parent_ids))
        work_id, _ = make_work_id(title)

        host = self._resolve_host()
        stream_url = f"{host}/v1/tracks/{source_id}/stream?app_name={APP_NAME}"
        permalink = item.get("permalink")
        page_url = f"https://audius.co{permalink}" if permalink else None
        duration = float(item["duration"]) if item.get("duration") is not None else None
        bpm = float(item["bpm"]) if item.get("bpm") else None
        musical_key = item.get("musical_key") or None

        return Track(
            id=f"audius:{source_id}",
            work_id=work_id,
            source=self.name,
            source_id=source_id,
            title=title,
            artist=artist,
            variant_type=variant_type,
            duration=duration,
            bpm=bpm,
            musical_key=musical_key,
            mood=mood_list,
            vocals=vocals,
            preview_url=stream_url,
            page_url=page_url,
            license_note="Audius UGC (verify creator rights before commercial distribution)",
            extra={
                "tags": tags,
                "parent_track_ids": parent_ids,
                "play_count": item.get("play_count"),
                "favorite_count": item.get("favorite_count"),
                "is_downloadable": item.get("is_downloadable"),
            },
        )

    def search(self, query: str, limit: int = 10) -> list[Track]:
        data = self._api("/tracks/search", {"query": query, "limit": limit})
        return [self._to_track(item) for item in (data.get("data") or [])[:limit]]

    def get_track(self, source_id: str) -> Track | None:
        try:
            data = self._api(f"/tracks/{source_id}")
        except (URLError, TimeoutError):
            return None
        item = data.get("data")
        return self._to_track(item) if item else None

    def get_remixes(self, source_id: str, limit: int = 10) -> list[Track]:
        """Discover parent track (if this is a remix) and sibling/child remixes via search."""
        base = self.get_track(source_id)
        if not base:
            return []
        found: list[Track] = []
        seen = {base.id}
        for parent_id in base.extra.get("parent_track_ids") or []:
            parent = self.get_track(parent_id)
            if parent and parent.id not in seen:
                seen.add(parent.id)
                found.append(parent)
        # Search for remix / cover variants of the canonical title
        _, canonical = make_work_id(base.title)
        for candidate in self.search(canonical, limit=limit):
            if candidate.id not in seen:
                seen.add(candidate.id)
                found.append(candidate)
        return found[:limit]

    def get_related(self, source_id: str, limit: int = 10) -> list[Track]:
        base = self.get_track(source_id)
        if not base:
            return []
        query_terms = [t for t in (base.mood[:2] + (base.extra.get("tags") or [])[:2]) if t]
        query = " ".join(query_terms) if query_terms else base.artist
        results = self.search(query, limit=limit + 1)
        return [t for t in results if t.id != base.id][:limit]

    def download(self, track: Track, dest_dir: Path) -> Path:
        if not track.preview_url:
            raise ValueError(f"Track {track.id} has no stream URL")
        dest_dir.mkdir(parents=True, exist_ok=True)
        out_path = dest_dir / f"audius_{track.source_id}.mp3"
        req = Request(track.preview_url, headers={"User-Agent": "cuebox/0.1"})
        with urlopen(req, timeout=max(self.timeout, 30.0)) as resp, out_path.open("wb") as handle:
            while chunk := resp.read(256 * 1024):
                handle.write(chunk)
        return out_path
