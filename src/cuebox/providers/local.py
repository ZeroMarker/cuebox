"""Local audio library provider: imports files/folders via ffprobe."""

from __future__ import annotations

import hashlib
from pathlib import Path
import shutil

from ..audio import probe_audio
from ..lineage import classify_variant, make_work_id
from ..models import Track
from . import MusicProvider

AUDIO_EXTENSIONS = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aac", ".opus"}


class LocalProvider(MusicProvider):
    name = "local"

    def build_track_from_file(self, file_path: Path, license_note: str | None = None) -> Track:
        resolved = file_path.resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"Audio file not found: {resolved}")
        info = probe_audio(resolved)
        tags = info.get("tags") or {}
        title = tags.get("title") or resolved.stem.replace("_", " ").strip()
        artist = tags.get("artist") or "Local"
        bpm_raw = tags.get("bpm") or tags.get("tbpm")
        bpm = float(bpm_raw) if bpm_raw and str(bpm_raw).replace(".", "", 1).isdigit() else None

        variant_type, vocals = classify_variant(title)
        work_id, _ = make_work_id(title)
        source_id = hashlib.sha1(str(resolved).encode("utf-8")).hexdigest()[:12]

        return Track(
            id=f"local:{source_id}",
            work_id=work_id,
            source=self.name,
            source_id=source_id,
            title=title,
            artist=artist,
            variant_type=variant_type,
            duration=info.get("duration"),
            bpm=bpm,
            vocals=vocals,
            local_path=str(resolved),
            license_note=license_note or "Local asset",
            extra={
                "sample_rate": info.get("sample_rate"),
                "channels": info.get("channels"),
            },
        )

    def scan_path(self, target: Path, license_note: str | None = None) -> list[Track]:
        if target.is_file():
            return [self.build_track_from_file(target, license_note=license_note)]
        tracks: list[Track] = []
        for path in sorted(target.rglob("*")):
            if path.is_file() and path.suffix.lower() in AUDIO_EXTENSIONS:
                tracks.append(self.build_track_from_file(path, license_note=license_note))
        return tracks

    def search(self, query: str, limit: int = 10) -> list[Track]:
        # Local searches are served directly from LineageStore.
        return []

    def download(self, track: Track, dest_dir: Path) -> Path:
        if not track.local_path:
            raise ValueError(f"Local track {track.id} has no local_path")
        src = Path(track.local_path)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dst = dest_dir / src.name
        if src.resolve() != dst.resolve():
            shutil.copy2(src, dst)
        return dst
