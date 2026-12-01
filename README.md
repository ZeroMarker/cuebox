# cuebox

UGC music discovery, variant lineage, and FFmpeg audio cueing **CLI (`cue`) + MCP (`cue-mcp`)** for AI video editing agents.

## Why cuebox?

Video editing agents don't just need another royalty-free MP3 search box—they need **version richness** (original, cover, remix, slowed + reverb, sped up, piano, orchestral, instrumental), **cross-platform lineage** (tracking variants of the same work), and **ready-to-cut audio clips** aligned to video scenes.

## Architecture

- **Providers (pluggable)**: Audius (native Remix graph), SoundCloud, YouTube, TikTok/URL import, and local library
- **Variant Lineage Store (SQLite)**: `works` → `tracks` → `track_relations`, plus cached BPM, key, hook window, LUFS, and provenance/license notes
- **Audio Editing Layer (FFmpeg)**: clip extraction, fade in/out, loop, LUFS normalization, and ducking-ready exports
- **Dual Interface**:
  - **CLI (`cue`)**: `cue search`, `cue versions`, `cue related`, `cue preview`, `cue import`, `cue clip`
  - **MCP (`cue-mcp`)**: `music_search`, `music_versions`, `music_related`, `music_analyze`, `music_preview`, `music_import`, `music_clip`

## Roadmap

- [ ] Core package scaffold (`cue` CLI + `cue-mcp` stdio server + SQLite lineage schema)
- [ ] Audius + Local providers
- [ ] FFmpeg clipping, fade, and LUFS normalization (`cue clip`)
- [ ] SoundCloud & YouTube providers
- [ ] Audio analysis (`librosa` / FFmpeg) for BPM, key, and hook window detection

## License

MIT — see [LICENSE](LICENSE).
