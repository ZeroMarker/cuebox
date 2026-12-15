"""Core data models for cuebox."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Track:
    id: str
    source: str
    source_id: str
    title: str
    artist: str
    work_id: str | None = None
    variant_type: str = "original"
    duration: float | None = None
    bpm: float | None = None
    musical_key: str | None = None
    mood: list[str] = field(default_factory=list)
    vocals: bool | None = None
    hook_start: float | None = None
    hook_end: float | None = None
    lufs: float | None = None
    lra: float | None = None
    peak_dbfs: float | None = None
    tone: str | None = None
    vocal_score: float | None = None
    audit_grade: str | None = None
    beat_offset_sec: float | None = None
    beat_drift_sec: float | None = None
    preview_url: str | None = None
    page_url: str | None = None
    local_path: str | None = None
    license_note: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Track":
        return cls(**data)
