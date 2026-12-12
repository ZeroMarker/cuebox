"""High-level CueboxService orchestrating providers, SQLite lineage, and FFmpeg tools."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .audio import align_start_to_beat, analyze_audio, clip_audio
from .models import Track
from .providers import MusicProvider
from .providers.audius import AudiusProvider
from .providers.local import LocalProvider
from .store import LineageStore


def default_media_dir() -> Path:
    return Path.home() / ".cuebox" / "media"


class CueboxService:
    def __init__(
        self,
        db_path: Path | str | None = None,
        media_dir: Path | str | None = None,
        providers: dict[str, MusicProvider] | None = None,
    ) -> None:
        self.store = LineageStore(db_path=db_path)
        self.media_dir = Path(media_dir) if media_dir else default_media_dir()
        self.local_provider = LocalProvider()
        self.providers: dict[str, MusicProvider] = providers if providers is not None else {
            "audius": AudiusProvider(),
            "local": self.local_provider,
        }

    def _matches_filters(
        self,
        track: Track,
        variant_type: str | None = None,
        bpm_min: float | None = None,
        bpm_max: float | None = None,
        duration_min: float | None = None,
        duration_max: float | None = None,
        vocals: bool | None = None,
    ) -> bool:
        if variant_type and track.variant_type != variant_type:
            return False
        if bpm_min is not None and (track.bpm is None or track.bpm < bpm_min):
            return False
        if bpm_max is not None and (track.bpm is None or track.bpm > bpm_max):
            return False
        if duration_min is not None and (track.duration is None or track.duration < duration_min):
            return False
        if duration_max is not None and (track.duration is None or track.duration > duration_max):
            return False
        if vocals is not None and track.vocals is not vocals:
            return False
        return True

    def search(
        self,
        query: str,
        source: str | None = None,
        variant_type: str | None = None,
        bpm_min: float | None = None,
        bpm_max: float | None = None,
        duration_min: float | None = None,
        duration_max: float | None = None,
        vocals: bool | None = None,
        limit: int = 10,
    ) -> list[Track]:
        results: list[Track] = []
        seen: set[str] = set()

        # Always include matching tracks from local SQLite library first
        if source in (None, "local"):
            local_hits = self.store.search_local(
                query=query,
                source="local" if source == "local" else None,
                variant_type=variant_type,
                bpm_min=bpm_min,
                bpm_max=bpm_max,
                duration_min=duration_min,
                duration_max=duration_max,
                vocals=vocals,
                limit=limit,
            )
            for t in local_hits:
                if t.id not in seen:
                    seen.add(t.id)
                    results.append(t)

        # Explicitly local searches must never query remote providers.
        if source == "local":
            return results[:limit]

        remote_names = [source] if source else [k for k in self.providers if k != "local"]
        for name in remote_names:
            provider = self.providers.get(name)
            if not provider:
                raise ValueError(f"Unknown provider: {name}")
            fetched = provider.search(query, limit=limit)
            for track in fetched:
                self.store.upsert_track(track)
                for parent_id in track.extra.get("parent_track_ids") or []:
                    self.store.add_relation(track.id, f"{name}:{parent_id}", "remix_of")
                if track.id not in seen and self._matches_filters(
                    track,
                    variant_type=variant_type,
                    bpm_min=bpm_min,
                    bpm_max=bpm_max,
                    duration_min=duration_min,
                    duration_max=duration_max,
                    vocals=vocals,
                ):
                    seen.add(track.id)
                    results.append(track)

        return results[:limit]

    def get_versions(self, track_id: str, limit: int = 15, fetch_remote: bool = True) -> list[Track]:
        track = self.store.get_track(track_id)
        if not track and ":" in track_id:
            source, source_id = track_id.split(":", 1)
            provider = self.providers.get(source)
            if provider:
                track = provider.get_track(source_id)
                if track:
                    self.store.upsert_track(track)
        if not track:
            return []

        if fetch_remote and track.source in self.providers and track.source != "local":
            provider = self.providers[track.source]
            for variant in provider.get_remixes(track.source_id, limit=limit):
                self.store.upsert_track(variant)
                if track.source_id in (variant.extra.get("parent_track_ids") or []):
                    self.store.add_relation(variant.id, track.id, "remix_of")
                elif variant.source_id in (track.extra.get("parent_track_ids") or []):
                    self.store.add_relation(track.id, variant.id, "remix_of")

        return self.store.get_versions(track.id)[:limit]

    def get_related(self, track_id: str, limit: int = 10, fetch_remote: bool = True) -> list[Track]:
        track = self.store.get_track(track_id)
        if not track and ":" in track_id:
            source, source_id = track_id.split(":", 1)
            provider = self.providers.get(source)
            if provider:
                track = provider.get_track(source_id)
                if track:
                    self.store.upsert_track(track)
        if not track:
            return []

        if fetch_remote and track.source in self.providers and track.source != "local":
            provider = self.providers[track.source]
            for rel in provider.get_related(track.source_id, limit=limit):
                self.store.upsert_track(rel)
                self.store.add_relation(track.id, rel.id, "related")

        return self.store.get_related(track.id)[:limit]

    def import_local(self, path: Path | str, license_note: str | None = None, analyze: bool = False) -> list[Track]:
        target = Path(path).resolve()
        tracks = self.local_provider.scan_path(target, license_note=license_note)
        imported: list[Track] = []
        for track in tracks:
            if analyze and track.local_path:
                stats = analyze_audio(track.local_path, bpm=track.bpm)
                track.lufs = stats["lufs"]
                track.hook_start = stats["hook_start"]
                track.hook_end = stats["hook_end"]
                if track.vocals is None and stats.get("likely_vocal") is not None:
                    track.vocals = bool(stats["likely_vocal"])
            imported.append(self.store.upsert_track(track))
        return imported

    def import_track(self, track_id: str, analyze: bool = True) -> Track:
        track = self.store.get_track(track_id)
        if not track and ":" in track_id:
            source, source_id = track_id.split(":", 1)
            provider = self.providers.get(source)
            if provider:
                track = provider.get_track(source_id)
        if not track:
            raise ValueError(f"Track not found: {track_id}")

        provider = self.providers.get(track.source)
        if not provider:
            raise ValueError(f"No provider registered for source '{track.source}'")
        downloaded = provider.download(track, self.media_dir)
        track.local_path = str(downloaded.resolve())
        if analyze:
            stats = analyze_audio(track.local_path, bpm=track.bpm)
            track.duration = stats["duration"] or track.duration
            track.lufs = stats["lufs"]
            track.hook_start = stats["hook_start"]
            track.hook_end = stats["hook_end"]
            if track.vocals is None and stats.get("likely_vocal") is not None:
                track.vocals = bool(stats["likely_vocal"])
        return self.store.upsert_track(track)

    def analyze(self, target: str, hook_seconds: float = 15.0, bpm: float | None = None) -> dict[str, Any]:
        """Analyze either a local audio file path or a cached/imported track_id."""
        track = self.store.get_track(target)
        file_path = Path(track.local_path) if (track and track.local_path) else Path(target)
        if not file_path.is_file():
            raise FileNotFoundError(f"No local audio file for '{target}'. Run import first.")
        eff_bpm = bpm if bpm is not None else (track.bpm if track else None)
        stats = analyze_audio(file_path, hook_seconds=hook_seconds, bpm=eff_bpm)
        if track:
            track.duration = stats["duration"] or track.duration
            track.lufs = stats["lufs"]
            track.hook_start = stats["hook_start"]
            track.hook_end = stats["hook_end"]
            if track.vocals is None and stats.get("likely_vocal") is not None:
                track.vocals = bool(stats["likely_vocal"])
            self.store.upsert_track(track)
            stats["track_id"] = track.id
            if track.bpm is not None:
                stats["bpm"] = track.bpm
        return stats

    def preview(self, track_id: str) -> dict[str, Any]:
        track = self.store.get_track(track_id)
        if not track and ":" in track_id:
            source, source_id = track_id.split(":", 1)
            provider = self.providers.get(source)
            if provider:
                track = provider.get_track(source_id)
                if track:
                    self.store.upsert_track(track)
        if not track:
            raise ValueError(f"Track not found: {track_id}")
        return {
            "id": track.id,
            "title": track.title,
            "artist": track.artist,
            "variant_type": track.variant_type,
            "duration": track.duration,
            "preview_url": track.preview_url,
            "page_url": track.page_url,
            "local_path": track.local_path,
        }

    def clip(
        self,
        target: str,
        output: Path | str,
        start: float | None = None,
        duration: float | None = None,
        use_hook: bool = False,
        fade_in: float = 0.0,
        fade_out: float = 0.0,
        loop: bool = False,
        normalize_lufs: float | None = None,
        align_beat: bool = False,
        bpm: float | None = None,
    ) -> dict[str, Any]:
        track = self.store.get_track(target)
        if track and not track.local_path:
            track = self.import_track(track.id, analyze=use_hook)
        file_path = Path(track.local_path) if (track and track.local_path) else Path(target)
        if not file_path.is_file():
            raise FileNotFoundError(f"Audio file not found: {target}")

        clip_start = start if start is not None else 0.0
        clip_duration = duration
        if use_hook:
            if track and track.hook_start is not None:
                clip_start = track.hook_start
                if clip_duration is None and track.hook_end is not None:
                    clip_duration = max(1.0, track.hook_end - track.hook_start)
            else:
                stats = analyze_audio(file_path, hook_seconds=duration or 15.0)
                clip_start = stats["hook_start"]
                if clip_duration is None:
                    clip_duration = max(1.0, stats["hook_end"] - stats["hook_start"])

        beat_offset_used: float | None = None
        if align_beat:
            eff_bpm = bpm if bpm is not None else (track.bpm if track else None)
            if not eff_bpm:
                raise ValueError("--align-beat requires track BPM or --bpm")
            clip_start, beat_offset_used = align_start_to_beat(file_path, clip_start, eff_bpm)

        res = clip_audio(
            input_path=file_path,
            output_path=output,
            start=clip_start,
            duration=clip_duration,
            fade_in=fade_in,
            fade_out=fade_out,
            loop=loop,
            normalize_lufs=normalize_lufs,
        )
        if beat_offset_used is not None:
            res["beat_aligned"] = True
            res["beat_offset_sec"] = beat_offset_used
        return res
