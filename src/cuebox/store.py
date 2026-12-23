"""SQLite-backed variant lineage and local music asset store."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from typing import Iterable

from .lineage import make_work_id
from .models import Track

SCHEMA = """
CREATE TABLE IF NOT EXISTS works (
    id TEXT PRIMARY KEY,
    canonical_title TEXT NOT NULL,
    original_artist TEXT
);

CREATE TABLE IF NOT EXISTS tracks (
    id TEXT PRIMARY KEY,
    work_id TEXT NOT NULL REFERENCES works(id),
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    title TEXT NOT NULL,
    artist TEXT NOT NULL,
    variant_type TEXT NOT NULL DEFAULT 'original',
    duration REAL,
    bpm REAL,
    musical_key TEXT,
    mood_json TEXT NOT NULL DEFAULT '[]',
    vocals INTEGER,
    hook_start REAL,
    hook_end REAL,
    lufs REAL,
    lra REAL,
    peak_dbfs REAL,
    tone TEXT,
    vocal_score REAL,
    audit_grade TEXT,
    beat_offset_sec REAL,
    beat_drift_sec REAL,
    preview_url TEXT,
    page_url TEXT,
    local_path TEXT,
    license_note TEXT,
    extra_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(source, source_id)
);

CREATE TABLE IF NOT EXISTS track_relations (
    from_track_id TEXT NOT NULL,
    to_track_id TEXT NOT NULL,
    relation_type TEXT NOT NULL,
    PRIMARY KEY (from_track_id, to_track_id, relation_type)
);

CREATE INDEX IF NOT EXISTS idx_tracks_work_id ON tracks(work_id);
CREATE INDEX IF NOT EXISTS idx_tracks_variant ON tracks(variant_type);
CREATE INDEX IF NOT EXISTS idx_tracks_source ON tracks(source);
"""

SCHEMA_VERSION = 1

# Columns added after the initial 0.1 schema; applied on open to migrate existing libraries.
MIGRATION_COLUMNS: list[tuple[str, str]] = [
    ("lra", "REAL"),
    ("peak_dbfs", "REAL"),
    ("tone", "TEXT"),
    ("vocal_score", "REAL"),
    ("audit_grade", "TEXT"),
    ("beat_offset_sec", "REAL"),
    ("beat_drift_sec", "REAL"),
]


def default_db_path() -> Path:
    return Path.home() / ".cuebox" / "library.db"


class LineageStore:
    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path else default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 30000")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            existing = {row["name"] for row in conn.execute("PRAGMA table_info(tracks)")}
            for name, decl in MIGRATION_COLUMNS:
                if name not in existing:
                    conn.execute(f"ALTER TABLE tracks ADD COLUMN {name} {decl}")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            try:
                conn.execute("PRAGMA journal_mode = WAL")
            except sqlite3.DatabaseError:
                pass

    def _row_to_track(self, row: sqlite3.Row) -> Track:
        vocals_val = row["vocals"]
        return Track(
            id=row["id"],
            work_id=row["work_id"],
            source=row["source"],
            source_id=row["source_id"],
            title=row["title"],
            artist=row["artist"],
            variant_type=row["variant_type"],
            duration=row["duration"],
            bpm=row["bpm"],
            musical_key=row["musical_key"],
            mood=json.loads(row["mood_json"] or "[]"),
            vocals=None if vocals_val is None else bool(vocals_val),
            hook_start=row["hook_start"],
            hook_end=row["hook_end"],
            lufs=row["lufs"],
            lra=row["lra"],
            peak_dbfs=row["peak_dbfs"],
            tone=row["tone"],
            vocal_score=row["vocal_score"],
            audit_grade=row["audit_grade"],
            beat_offset_sec=row["beat_offset_sec"],
            beat_drift_sec=row["beat_drift_sec"],
            preview_url=row["preview_url"],
            page_url=row["page_url"],
            local_path=row["local_path"],
            license_note=row["license_note"],
            extra=json.loads(row["extra_json"] or "{}"),
        )

    def _upsert_track_in_tx(self, conn: sqlite3.Connection, track: Track) -> Track:
        if not track.work_id:
            work_id, canonical = make_work_id(track.title)
            track.work_id = work_id
        else:
            _, canonical = make_work_id(track.title)

        conn.execute(
            "INSERT OR IGNORE INTO works (id, canonical_title, original_artist) VALUES (?, ?, ?)",
            (track.work_id, canonical, track.artist if track.variant_type == "original" else None),
        )
        conn.execute(
            """
            INSERT INTO tracks (
                id, work_id, source, source_id, title, artist, variant_type,
                duration, bpm, musical_key, mood_json, vocals,
                hook_start, hook_end, lufs, lra, peak_dbfs, tone, vocal_score,
                audit_grade, beat_offset_sec, beat_drift_sec,
                preview_url, page_url, local_path, license_note, extra_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(id) DO UPDATE SET
                work_id = excluded.work_id,
                title = excluded.title,
                artist = excluded.artist,
                variant_type = excluded.variant_type,
                duration = COALESCE(excluded.duration, tracks.duration),
                bpm = COALESCE(excluded.bpm, tracks.bpm),
                musical_key = COALESCE(excluded.musical_key, tracks.musical_key),
                mood_json = CASE WHEN excluded.mood_json != '[]' THEN excluded.mood_json ELSE tracks.mood_json END,
                vocals = COALESCE(excluded.vocals, tracks.vocals),
                hook_start = COALESCE(excluded.hook_start, tracks.hook_start),
                hook_end = COALESCE(excluded.hook_end, tracks.hook_end),
                lufs = COALESCE(excluded.lufs, tracks.lufs),
                lra = COALESCE(excluded.lra, tracks.lra),
                peak_dbfs = COALESCE(excluded.peak_dbfs, tracks.peak_dbfs),
                tone = COALESCE(excluded.tone, tracks.tone),
                vocal_score = COALESCE(excluded.vocal_score, tracks.vocal_score),
                audit_grade = COALESCE(excluded.audit_grade, tracks.audit_grade),
                beat_offset_sec = COALESCE(excluded.beat_offset_sec, tracks.beat_offset_sec),
                beat_drift_sec = COALESCE(excluded.beat_drift_sec, tracks.beat_drift_sec),
                preview_url = COALESCE(excluded.preview_url, tracks.preview_url),
                page_url = COALESCE(excluded.page_url, tracks.page_url),
                local_path = COALESCE(excluded.local_path, tracks.local_path),
                license_note = COALESCE(excluded.license_note, tracks.license_note),
                extra_json = CASE WHEN excluded.extra_json != '{}' THEN excluded.extra_json ELSE tracks.extra_json END,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                track.id,
                track.work_id,
                track.source,
                track.source_id,
                track.title,
                track.artist,
                track.variant_type,
                track.duration,
                track.bpm,
                track.musical_key,
                json.dumps(track.mood),
                None if track.vocals is None else int(track.vocals),
                track.hook_start,
                track.hook_end,
                track.lufs,
                track.lra,
                track.peak_dbfs,
                track.tone,
                track.vocal_score,
                track.audit_grade,
                track.beat_offset_sec,
                track.beat_drift_sec,
                track.preview_url,
                track.page_url,
                track.local_path,
                track.license_note,
                json.dumps(track.extra),
            ),
        )
        return track

    def upsert_track(self, track: Track) -> Track:
        with self._connect() as conn:
            return self._upsert_track_in_tx(conn, track)

    def upsert_many(self, tracks: Iterable[Track]) -> list[Track]:
        batch = list(tracks)
        if not batch:
            return []
        with self._connect() as conn:
            return [self._upsert_track_in_tx(conn, t) for t in batch]

    def add_relation(self, from_track_id: str, to_track_id: str, relation_type: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO track_relations (from_track_id, to_track_id, relation_type) VALUES (?, ?, ?)",
                (from_track_id, to_track_id, relation_type),
            )

    def add_relations(self, relations: Iterable[tuple[str, str, str]]) -> None:
        batch = list(relations)
        if not batch:
            return
        with self._connect() as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO track_relations (from_track_id, to_track_id, relation_type) VALUES (?, ?, ?)",
                batch,
            )

    def get_track(self, track_id: str) -> Track | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
        return self._row_to_track(row) if row else None

    def get_versions(self, track_id: str) -> list[Track]:
        """Return all variants sharing the same work_id or connected via remix_of relations."""
        track = self.get_track(track_id)
        if not track:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT t.* FROM tracks t
                WHERE t.work_id = ?
                   OR t.id IN (
                       SELECT from_track_id FROM track_relations WHERE to_track_id = ? AND relation_type = 'remix_of'
                       UNION
                       SELECT to_track_id FROM track_relations WHERE from_track_id = ? AND relation_type = 'remix_of'
                   )
                ORDER BY CASE WHEN t.variant_type = 'original' THEN 0 ELSE 1 END, t.title
                """,
                (track.work_id, track_id, track_id),
            ).fetchall()
        return [self._row_to_track(r) for r in rows]

    def get_related(self, track_id: str) -> list[Track]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT t.* FROM tracks t
                JOIN track_relations r ON (
                    (r.from_track_id = ? AND r.to_track_id = t.id)
                    OR (r.to_track_id = ? AND r.from_track_id = t.id)
                )
                WHERE t.id != ?
                """,
                (track_id, track_id, track_id),
            ).fetchall()
        return [self._row_to_track(r) for r in rows]

    def search_local(
        self,
        query: str = "",
        source: str | None = None,
        variant_type: str | None = None,
        bpm_min: float | None = None,
        bpm_max: float | None = None,
        duration_min: float | None = None,
        duration_max: float | None = None,
        vocals: bool | None = None,
        downloaded_only: bool = False,
        limit: int = 25,
    ) -> list[Track]:
        clauses = ["1=1"]
        params: list[object] = []
        if query:
            like = f"%{query}%"
            clauses.append("(title LIKE ? OR artist LIKE ? OR mood_json LIKE ? OR variant_type LIKE ?)")
            params.extend([like, like, like, like])
        if source:
            clauses.append("source = ?")
            params.append(source)
        if variant_type:
            clauses.append("variant_type = ?")
            params.append(variant_type)
        if bpm_min is not None:
            clauses.append("bpm >= ?")
            params.append(bpm_min)
        if bpm_max is not None:
            clauses.append("bpm <= ?")
            params.append(bpm_max)
        if duration_min is not None:
            clauses.append("duration >= ?")
            params.append(duration_min)
        if duration_max is not None:
            clauses.append("duration <= ?")
            params.append(duration_max)
        if vocals is not None:
            clauses.append("vocals = ?")
            params.append(int(vocals))
        if downloaded_only:
            clauses.append("local_path IS NOT NULL")

        sql = f"SELECT * FROM tracks WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_track(r) for r in rows]
