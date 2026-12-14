# Changelog

## Unreleased

## 0.2.0 — 2026-12-14

### Added

- Search Openverse, ccMixter, and Internet Archive without API keys. SoundCloud and YouTube support requires `yt-dlp`.
- `cue import` now accepts multiple track IDs, files, and folders in one command and processes up to four targets in parallel.

### Changed

- BPM refinement, beat phase and drift analysis, and clip alignment now use a 180 Hz low-pass filter to isolate kick drums. When the bass signal is too weak, cuebox uses the full audio spectrum.
- SQLite now waits up to 30 seconds for a lock during concurrent writes.

### Fixed

- Explicitly local searches (`cue search --source local` and `music_search` with `source="local"`) no longer contact remote providers. [#1](https://github.com/ZeroMarker/cuebox/pull/1)

## 0.1.1 — 2026-12-09

### Added

- `cue analyze` classifies tone as `bright`, `balanced`, or `dark`.
- `cue analyze` accepts multiple track IDs or files and analyzes up to four in parallel.

### Changed

- `cue analyze` now measures loudness and decodes mono audio in the same FFmpeg pass.
- `cue clip --lufs` now applies a fixed gain based on measured loudness and adds a limiter when the projected peak exceeds −1.5 dB. It falls back to FFmpeg’s `loudnorm` if loudness is unavailable.

## 0.1.0 — 2026-12-08

### Added

- Introduced the `cue` CLI with JSON output and the `cue-mcp` server for music discovery, analysis, and clipping.
- Added Audius search and local file and folder imports. The SQLite library groups covers, remixes, and other variants of the same work.
- Added FFmpeg tools to measure duration, loudness, and true peak, find high-energy hook windows, and export clips with trimming, looping, fades, and loudness normalization.
- `cue analyze` reports loudness range, likely vocal presence, beat timing, and an audio quality grade with notes.
- `cue clip --align-beat` snaps the clip start to the nearest detected beat. Use `--bpm` to override the tempo.
