# cuebox

UGC music discovery, variant lineage, and FFmpeg audio cueing **CLI (`cue`) + MCP (`cue-mcp`)** for AI video editing agents.

Zero third-party Python dependencies (pure Python 3.10+ stdlib + `ffmpeg`/`ffprobe`).

## Features

- **Pluggable UGC & CC Providers**: Ships with **Audius**, **Openverse**, **ccMixter**, **Internet Archive** (all zero API key), **SoundCloud** & **YouTube** (via `yt-dlp`), and **Local** audio folder/file scanning.
- **Cross-Platform Variant Lineage (SQLite)**: Automatically normalizes titles and classifies variants (`original`, `cover`, `remix`, `slowed_reverb`, `sped_up`, `piano`, `orchestral`, `instrumental`, `phonk`, `lofi`, `mashup`) under a shared `work_id`.
- **FFmpeg Audio Analysis & Cueing**: Measures duration, integrated LUFS, LRA, true peak, spectral tone, vocal likelihood, audit grade, automatic/refined BPM, beat offset/drift, and highest-energy **Hook Window**, then trims/loops with fade-in/fade-out, beat alignment (`--align-beat`), and loudness normalization (`-14 LUFS`, etc.). Analysis results are persisted in SQLite with automatic schema migration.
- **Dual Interface**: Same core service exposed as `cue` CLI (human-readable + `--json`) and `cue-mcp` (standard JSON-RPC 2.0 MCP stdio server).

## Quick Start

Requires Python 3.10+ and `ffmpeg` / `ffprobe` on `PATH`.

```bash
uv venv .venv
uv pip install --python .venv/bin/python -e .
```

### CLI (`cue`)

```bash
# List available music sources/providers
.venv/bin/cue sources

# Search across all providers or target a specific source
.venv/bin/cue search "cyberpunk phonk" --limit 5
.venv/bin/cue search "piano" --source openverse --limit 5
.venv/bin/cue search "lofi beat" --source soundcloud --limit 5

# Filter by variant, duration, or vocals
.venv/bin/cue search "piano cover" --variant piano --duration 30-240 --json

# Discover remixes & cross-platform variants of the same work
.venv/bin/cue versions audius:<track_id>

# Import one or more remote tracks/folders in parallel (downloads audio + analyzes LUFS, BPM & hook)
.venv/bin/cue import audius:<track_id> ./my-music-folder
.venv/bin/cue import audius:<track_id> --force   # re-download cached audio

# Batch analyze local files or imported track IDs (up to 4 in parallel)
.venv/bin/cue analyze ./my-music-folder/*.wav
.venv/bin/cue analyze audius:<track_id> --bpm 120

# Clip 15s starting at the detected high-energy hook window with fades and -14 LUFS
# Remote track IDs are imported on demand, and the result includes provenance/license fields.
.venv/bin/cue clip audius:<track_id> -o clip.wav --hook --duration 15 --fade-in 0.3 --fade-out 1.5 --lufs -14
```

### MCP Server (`cue-mcp`)

Add to Claude Desktop, Cursor, or Antigravity MCP config:

```json
{
  "mcpServers": {
    "cuebox": {
      "command": "/path/to/cuebox/.venv/bin/cue-mcp"
    }
  }
}
```

Exposed tools:
- `music_sources` — list registered providers and availability
- `music_search` — multi-provider & local search with variant/BPM/duration/vocals filters
- `music_versions` — find variants/remixes sharing the same work lineage
- `music_related` — discover related tracks
- `music_preview` — return stream/page URLs and metadata
- `music_import` — download remote track(s) or scan local files into SQLite (supports `target`/`targets` and `force`)
- `music_analyze` — measure duration, LUFS, peak, hook window, tone, vocals, beat timing, and audit grade (supports `target`/`targets` and optional `bpm` override)
- `music_clip` — FFmpeg trim/loop/fade/LUFS export with hook-window start and `align_beat`/`bpm` support

## Development

```bash
.venv/bin/python -m unittest discover -s tests -v
```

## Documentation

- [Changelog](https://github.com/ZeroMarker/cuebox/blob/main/CHANGELOG.md)
- [视频配乐 CLI / MCP 生态调研与实测报告](docs/LANDSCAPE.md) — Sonicmatch、Soundfetch、Music MCP、Tunetank MCP 与 AI 配乐工具实测对比及推荐组合配置。

## License

MIT — see [LICENSE](LICENSE).
