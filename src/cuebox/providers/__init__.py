"""Pluggable music provider interfaces and registry."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from ..models import Track


class MusicProvider(ABC):
    name: str
    description: str = ""

    def is_available(self) -> bool:
        return True

    @abstractmethod
    def search(self, query: str, limit: int = 10) -> list[Track]:
        """Search tracks matching a free-text query."""

    def get_track(self, source_id: str) -> Track | None:
        return None

    def get_remixes(self, source_id: str, limit: int = 10) -> list[Track]:
        return []

    def get_related(self, source_id: str, limit: int = 10) -> list[Track]:
        return []

    def download(self, track: Track, dest_dir: Path) -> Path:
        raise NotImplementedError(f"Provider '{self.name}' does not support direct download")
