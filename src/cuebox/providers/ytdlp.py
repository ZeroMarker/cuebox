"""yt-dlp backed UGC music providers (SoundCloud and YouTube)."""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

from ..lineage import classify_variant, make_work_id
from ..models import Track
from . import MusicProvider


def _safe_id(source_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", source_id).strip("_") or "track"


class YtDlpProvider(MusicProvider):
    """Base provider delegating search and audio extraction to the local `yt-dlp` binary."""

    search_prefix: str
    license_label: str

    def __init__(self, ytdlp_bin: str | None = None, timeout: float = 30.0) -> None:
        self._ytdlp_bin = ytdlp_bin
        self.timeout = timeout

    def _binary(self) -> str:
        path = self._ytdlp_bin or shutil.which("yt-dlp")
        if not path:
            raise RuntimeError(
                f"yt-dlp is required for the '{self.name}' provider. Install yt-dlp and ensure it is on PATH."
            )
        return path

    def is_available(self) -> bool:
        return bool(self._ytdlp_bin or shutil.which("yt-dlp"))

    def _run_json_lines(self, args: list[str], timeout: float | None = None) -> list[dict[str, Any]]:
        cmd = [self._binary(), *args]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout or self.timeout,
        )
        items: list[dict[str, Any]] = []
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        if not items and proc.returncode != 0:
            err = (proc.stderr or "").strip().splitlines()
            msg = err[-1] if err else f"yt-dlp exited with code {proc.returncode}"
            raise RuntimeError(msg)
        return items

    def _canonical_url(self, source_id: str) -> str:
        raise NotImplementedError

    def _to_track(self, item: dict[str, Any]) -> Track:
        source_id = str(item.get("id") or "")
        title = item.get("title") or item.get("track") or "Untitled"
        artist = item.get("artist") or item.get("uploader") or item.get("channel") or "Unknown"
        tags = [str(t).strip() for t in (item.get("tags") or []) if str(t).strip()]
        genre = item.get("genre")
        mood_list = [str(genre)] if genre else []

        variant_type, vocals = classify_variant(title, tags=tags)
        work_id, _ = make_work_id(title)

        duration_raw = item.get("duration")
        duration = float(duration_raw) if duration_raw is not None else None
        page_url = item.get("webpage_url") or item.get("url") or (self._canonical_url(source_id) if source_id else None)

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
            preview_url=page_url,
            page_url=page_url,
            license_note=self.license_label,
            extra={
                "tags": tags,
                "view_count": item.get("view_count"),
                "like_count": item.get("like_count"),
                "uploader_id": item.get("uploader_id"),
            },
        )

    def search(self, query: str, limit: int = 10) -> list[Track]:
        search_expr = f"{self.search_prefix}{max(1, limit)}:{query}"
        items = self._run_json_lines([
            "--flat-playlist",
            "--dump-json",
            "--no-warnings",
            "--ignore-errors",
            search_expr,
        ])
        tracks = [self._to_track(item) for item in items if item.get("id")]
        return tracks[:limit]

    def get_track(self, source_id: str) -> Track | None:
        url = source_id if source_id.startswith("http") else self._canonical_url(source_id)
        try:
            items = self._run_json_lines([
                "--dump-json",
                "--no-playlist",
                "--no-warnings",
                url,
            ])
        except (RuntimeError, subprocess.TimeoutExpired):
            return None
        return self._to_track(items[0]) if items else None

    def get_remixes(self, source_id: str, limit: int = 10) -> list[Track]:
        base = self.get_track(source_id)
        if not base:
            return []
        _, canonical = make_work_id(base.title)
        try:
            candidates = self.search(canonical, limit=limit + 1)
        except (RuntimeError, subprocess.TimeoutExpired):
            return []
        return [t for t in candidates if t.id != base.id][:limit]

    def get_related(self, source_id: str, limit: int = 10) -> list[Track]:
        base = self.get_track(source_id)
        if not base:
            return []
        terms = (base.extra.get("tags") or [])[:2] or [base.artist]
        query = " ".join(terms)
        try:
            candidates = self.search(query, limit=limit + 1)
        except (RuntimeError, subprocess.TimeoutExpired):
            return []
        return [t for t in candidates if t.id != base.id][:limit]

    def download(self, track: Track, dest_dir: Path) -> Path:
        url = track.page_url or track.preview_url or self._canonical_url(track.source_id)
        if not url:
            raise ValueError(f"Track {track.id} has no downloadable URL")
        dest_dir.mkdir(parents=True, exist_ok=True)
        stem = f"{self.name}_{_safe_id(track.source_id)}"
        out_template = str(dest_dir / f"{stem}.%(ext)s")
        expected_mp3 = dest_dir / f"{stem}.mp3"

        cmd = [
            self._binary(),
            "-x",
            "--audio-format", "mp3",
            "--audio-quality", "0",
            "--no-playlist",
            "--no-warnings",
            "-o", out_template,
            url,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=max(self.timeout, 120.0))
        if proc.returncode != 0:
            err = (proc.stderr or "").strip().splitlines()
            msg = err[-1] if err else f"yt-dlp download failed with code {proc.returncode}"
            raise RuntimeError(msg)
        if expected_mp3.is_file():
            return expected_mp3
        matches = sorted(dest_dir.glob(f"{stem}.*"))
        if matches:
            return matches[0]
        raise FileNotFoundError(f"yt-dlp finished but no output file was created for {track.id}")


class SoundCloudProvider(YtDlpProvider):
    name = "soundcloud"
    search_prefix = "scsearch"
    license_label = "SoundCloud UGC (verify creator rights before commercial distribution)"

    def _canonical_url(self, source_id: str) -> str:
        return f"https://api.soundcloud.com/tracks/{source_id}"


class YouTubeProvider(YtDlpProvider):
    name = "youtube"
    search_prefix = "ytsearch"
    license_label = "YouTube UGC (verify creator rights before commercial distribution)"

    def _canonical_url(self, source_id: str) -> str:
        return f"https://www.youtube.com/watch?v={source_id}"
