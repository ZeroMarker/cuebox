"""Pluggable music provider interfaces and registry."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from urllib.request import Request, urlopen

from .. import __version__
from ..models import Track

DEFAULT_USER_AGENT = f"cuebox/{__version__} (https://github.com/ZeroMarker/cuebox)"


def download_to_path(
    url: str,
    out_path: Path,
    timeout: float = 60.0,
    user_agent: str = DEFAULT_USER_AGENT,
) -> Path:
    """Stream a URL to out_path atomically, cleaning up partial files on failure."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(out_path.name + ".part")
    req = Request(url, headers={"User-Agent": user_agent})
    try:
        with urlopen(req, timeout=timeout) as resp, tmp_path.open("wb") as handle:
            while chunk := resp.read(256 * 1024):
                handle.write(chunk)
        tmp_path.replace(out_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return out_path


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
