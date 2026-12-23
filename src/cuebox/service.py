"""High-level CueboxService orchestrating providers, SQLite lineage, and FFmpeg tools."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .audio import align_start_to_beat, analyze_audio, clip_audio
from .models import Track
from .providers import MusicProvider
from .providers.archive import InternetArchiveProvider
from .providers.audius import AudiusProvider
from .providers.ccmixter import CcMixterProvider
from .providers.local import LocalProvider
from .providers.openverse import OpenverseProvider
from .providers.ytdlp import SoundCloudProvider, YouTubeProvider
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
            "openverse": OpenverseProvider(),
            "ccmixter": CcMixterProvider(),
            "archive": InternetArchiveProvider(),
            "soundcloud": SoundCloudProvider(),
            "youtube": YouTubeProvider(),
            "local": self.local_provider,
        }

    def _resolve_track(self, target: str, fetch_remote: bool = True) -> Track | None:
        """Look up a track by ID in SQLite, optionally fetching it from its remote provider."""
        track = self.store.get_track(target)
        if track or not fetch_remote or ":" not in target:
            return track
        source, source_id = target.split(":", 1)
        provider = self.providers.get(source)
        if not provider or source == "local":
            return None
        try:
            track = provider.get_track(source_id)
        except Exception:
            return None
        if track:
            self.store.upsert_track(track)
        return track

    def _apply_analysis(self, track: Track, stats: dict[str, Any]) -> None:
        track.duration = stats.get("duration") or track.duration
        track.lufs = stats.get("lufs")
        track.hook_start = stats.get("hook_start")
        track.hook_end = stats.get("hook_end")
        track.lra = stats.get("lra")
        track.peak_dbfs = stats.get("peak_dbfs")
        track.tone = stats.get("tone")
        track.vocal_score = stats.get("vocal_score")
        track.audit_grade = stats.get("audit_grade")
        track.beat_offset_sec = stats.get("beat_offset_sec")
        track.beat_drift_sec = stats.get("beat_drift_sec")
        if stats.get("detected_bpm") is not None:
            track.bpm = stats["detected_bpm"]
        if track.vocals is None and stats.get("likely_vocal") is not None:
            track.vocals = bool(stats["likely_vocal"])

    def list_sources(self) -> list[dict[str, Any]]:
        sources: list[dict[str, Any]] = []
        for name, provider in self.providers.items():
            sources.append({
                "name": name,
                "available": provider.is_available(),
                "type": "local" if name == "local" else "remote",
            })
        return sources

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
            if name not in self.providers:
                raise ValueError(f"Unknown provider: {name}")

        if source is not None:
            provider = self.providers[source]
            fetched = provider.search(query, limit=limit)
            self.store.upsert_many(fetched)
            relations = [
                (track.id, f"{source}:{parent_id}", "remix_of")
                for track in fetched
                for parent_id in (track.extra.get("parent_track_ids") or [])
            ]
            self.store.add_relations(relations)
            for track in fetched:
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

        active_remotes = [name for name in remote_names if self.providers[name].is_available()]
        if not active_remotes:
            return results[:limit]

        def _fetch_one(name: str) -> tuple[str, list[Track]]:
            try:
                return name, self.providers[name].search(query, limit=limit)
            except Exception:
                return name, []

        if len(active_remotes) == 1:
            batches = [_fetch_one(active_remotes[0])]
        else:
            with ThreadPoolExecutor(max_workers=min(6, len(active_remotes))) as pool:
                batches = list(pool.map(_fetch_one, active_remotes))

        all_fetched: list[Track] = []
        all_relations: list[tuple[str, str, str]] = []
        per_source_filtered: list[list[Track]] = []
        for name, fetched in batches:
            all_fetched.extend(fetched)
            matched: list[Track] = []
            for track in fetched:
                for parent_id in track.extra.get("parent_track_ids") or []:
                    all_relations.append((track.id, f"{name}:{parent_id}", "remix_of"))
                if self._matches_filters(
                    track,
                    variant_type=variant_type,
                    bpm_min=bpm_min,
                    bpm_max=bpm_max,
                    duration_min=duration_min,
                    duration_max=duration_max,
                    vocals=vocals,
                ):
                    matched.append(track)
            if matched:
                per_source_filtered.append(matched)
        self.store.upsert_many(all_fetched)
        self.store.add_relations(all_relations)

        # Round-robin interleave across providers so multi-source search stays diverse.
        idx = 0
        while len(results) < limit:
            added_any = False
            for bucket in per_source_filtered:
                if idx < len(bucket):
                    track = bucket[idx]
                    if track.id not in seen:
                        seen.add(track.id)
                        results.append(track)
                        added_any = True
                        if len(results) >= limit:
                            break
            if not added_any:
                break
            idx += 1

        return results[:limit]

    def get_versions(self, track_id: str, limit: int = 15, fetch_remote: bool = True) -> list[Track]:
        track = self._resolve_track(track_id)
        if not track:
            return []

        if fetch_remote and track.source in self.providers and track.source != "local":
            provider = self.providers[track.source]
            variants = provider.get_remixes(track.source_id, limit=limit)
            self.store.upsert_many(variants)
            relations: list[tuple[str, str, str]] = []
            for variant in variants:
                if track.source_id in (variant.extra.get("parent_track_ids") or []):
                    relations.append((variant.id, track.id, "remix_of"))
                elif variant.source_id in (track.extra.get("parent_track_ids") or []):
                    relations.append((track.id, variant.id, "remix_of"))
            self.store.add_relations(relations)

        return self.store.get_versions(track.id)[:limit]

    def get_related(self, track_id: str, limit: int = 10, fetch_remote: bool = True) -> list[Track]:
        track = self._resolve_track(track_id)
        if not track:
            return []

        if fetch_remote and track.source in self.providers and track.source != "local":
            provider = self.providers[track.source]
            related = provider.get_related(track.source_id, limit=limit)
            self.store.upsert_many(related)
            self.store.add_relations([(track.id, rel.id, "related") for rel in related])

        return self.store.get_related(track.id)[:limit]

    def import_local(self, path: Path | str, license_note: str | None = None, analyze: bool = False) -> list[Track]:
        target = Path(path).resolve()
        tracks = self.local_provider.scan_path(target, license_note=license_note)
        if analyze:
            for track in tracks:
                if track.local_path:
                    stats = analyze_audio(track.local_path, bpm=track.bpm)
                    self._apply_analysis(track, stats)
        return self.store.upsert_many(tracks)

    def import_track(self, track_id: str, analyze: bool = True, force: bool = False) -> Track:
        track = self._resolve_track(track_id)
        if not track:
            raise ValueError(f"Track not found: {track_id}")

        provider = self.providers.get(track.source)
        if not provider:
            raise ValueError(f"No provider registered for source '{track.source}'")
        existing = Path(track.local_path) if track.local_path else None
        if force or not (existing and existing.is_file()):
            downloaded = provider.download(track, self.media_dir)
            track.local_path = str(downloaded.resolve())
        if analyze:
            stats = analyze_audio(track.local_path, bpm=track.bpm)
            self._apply_analysis(track, stats)
        return self.store.upsert_track(track)

    def analyze(self, target: str, hook_seconds: float = 15.0, bpm: float | None = None) -> dict[str, Any]:
        """Analyze either a local audio file path or a cached/imported track_id."""
        track = self._resolve_track(target)
        file_path = Path(track.local_path) if (track and track.local_path) else Path(target)
        if not file_path.is_file():
            raise FileNotFoundError(f"No local audio file for '{target}'. Run import first.")
        eff_bpm = bpm if bpm is not None else (track.bpm if track else None)
        stats = analyze_audio(file_path, hook_seconds=hook_seconds, bpm=eff_bpm)
        if track:
            self._apply_analysis(track, stats)
            self.store.upsert_track(track)
            stats["track_id"] = track.id
            if track.bpm is not None:
                stats["bpm"] = track.bpm
        return stats

    def preview(self, track_id: str) -> dict[str, Any]:
        track = self.store.get_track(track_id)
        if not track and ":" in track_id:
            track = self._resolve_track(track_id)
        elif track and not track.preview_url and track.source in self.providers and track.source != "local":
            refreshed = self.providers[track.source].get_track(track.source_id)
            if refreshed:
                track.preview_url = refreshed.preview_url
                if refreshed.duration is not None and track.duration is None:
                    track.duration = refreshed.duration
                if refreshed.extra:
                    track.extra = {**track.extra, **refreshed.extra}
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
        track = self._resolve_track(target)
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
        if track:
            res.update({
                "track_id": track.id,
                "title": track.title,
                "artist": track.artist,
                "source": track.source,
                "page_url": track.page_url,
                "preview_url": track.preview_url,
                "license_note": track.license_note,
            })
        return res
