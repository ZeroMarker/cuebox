"""End-to-end tests for cuebox lineage, SQLite store, FFmpeg audio tools, CLI, and MCP server."""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from cuebox.audio import analyze_audio, clip_audio
from cuebox.cli import main as cli_main
from cuebox.lineage import canonicalize_title, classify_variant, make_work_id
from cuebox.mcp_server import handle_request
from cuebox.models import Track
from cuebox.providers import MusicProvider
from cuebox.providers.archive import InternetArchiveProvider
from cuebox.providers.ccmixter import CcMixterProvider
from cuebox.providers.openverse import OpenverseProvider
from cuebox.providers.ytdlp import SoundCloudProvider, YouTubeProvider
from cuebox.service import CueboxService
from cuebox.store import LineageStore


def make_test_wav(path: Path, seconds: float = 12.0) -> None:
    """Create a synthetic WAV with a loud middle hook (seconds 4..8) using ffmpeg."""
    # Quiet intro (0..4s) + loud hook (4..8s) + quiet outro (8..12s)
    expr = (
        f"sin(2*PI*440*t)*(0.15 + 0.65*between(t,4,8))"
    )
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"aevalsrc='{expr}':s=44100:d={seconds}",
            "-ac", "2",
            str(path),
        ],
        check=True,
    )


def make_click_wav(path: Path, bpm: float = 120.0, seconds: float = 12.0) -> None:
    """Create a synthetic WAV with low-frequency kick-like bursts at a fixed BPM."""
    period = 60.0 / bpm
    expr = f"if(lt(mod(t,{period:.4f}),0.06),0.8*sin(2*PI*80*t),0)"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"aevalsrc='{expr}':s=8000:d={seconds}",
            "-ac", "1",
            str(path),
        ],
        check=True,
    )


class CueboxTestCase(unittest.TestCase):
    def test_lineage_classification_and_grouping(self) -> None:
        cases = [
            ("A Thousand Years", "original", None),
            ("A Thousand Years (Slowed + Reverb)", "slowed_reverb", None),
            ("A Thousand Years (Sped Up)", "sped_up", None),
            ("A Thousand Years (Piano Cover)", "piano", False),
            ("A Thousand Years - Cinematic Orchestral Version", "orchestral", False),
            ("A Thousand Years (Instrumental)", "instrumental", False),
            ("A Thousand Years [EDM Remix]", "remix", None),
        ]
        work_ids = set()
        for title, expected_variant, expected_vocals in cases:
            variant, vocals = classify_variant(title)
            self.assertEqual(variant, expected_variant, f"Failed variant for {title}")
            self.assertEqual(vocals, expected_vocals, f"Failed vocals for {title}")
            wid, canonical = make_work_id(title)
            self.assertEqual(canonical, "a thousand years")
            work_ids.add(wid)
        # All 7 variants map to the exact same work_id!
        self.assertEqual(len(work_ids), 1)
        self.assertEqual(canonicalize_title("Interstellar (Piano Cover) [HQ]"), "interstellar")

    def test_lineage_strict_variants_and_feat_stripping(self) -> None:
        cases = [
            ("Piano Man", "original"),
            ("Cover Me", "original"),
            ("Mix Tape", "original"),
            ("Song (Piano)", "piano"),
            ("Song - Piano", "piano"),
            ("Song (Club Mix)", "remix"),
        ]
        for title, expected in cases:
            variant, _ = classify_variant(title)
            self.assertEqual(variant, expected, f"Wrong variant for {title}")
        self.assertEqual(canonicalize_title("Song (feat. Guest)"), "song")

    def test_sqlite_schema_migration_from_legacy_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "legacy.db"
            conn = sqlite3.connect(db)
            conn.executescript(
                """
                CREATE TABLE works (id TEXT PRIMARY KEY, canonical_title TEXT NOT NULL, original_artist TEXT);
                CREATE TABLE tracks (
                    id TEXT PRIMARY KEY, work_id TEXT NOT NULL, source TEXT NOT NULL, source_id TEXT NOT NULL,
                    title TEXT NOT NULL, artist TEXT NOT NULL, variant_type TEXT NOT NULL DEFAULT 'original',
                    duration REAL, bpm REAL, musical_key TEXT, mood_json TEXT NOT NULL DEFAULT '[]', vocals INTEGER,
                    hook_start REAL, hook_end REAL, lufs REAL, preview_url TEXT, page_url TEXT,
                    local_path TEXT, license_note TEXT, extra_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(source, source_id)
                );
                """
            )
            conn.commit()
            conn.close()

            store = LineageStore(db_path=db)
            cols = {row["name"] for row in store._connect().execute("PRAGMA table_info(tracks)")}
            self.assertTrue({"lra", "peak_dbfs", "tone", "audit_grade", "beat_offset_sec"} <= cols)
            track = store.upsert_track(
                Track(id="local:migrated", source="local", source_id="migrated", title="Migrated", artist="A")
            )
            loaded = store.get_track(track.id)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertIsNone(loaded.audit_grade)
            with store._connect() as check:
                self.assertEqual(check.execute("PRAGMA user_version").fetchone()[0], 1)

    def test_auto_bpm_analysis_persistence_and_beat_align(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "cuebox.db"
            wav = root / "Click Track.wav"
            make_click_wav(wav, bpm=120.0, seconds=12.0)

            service = CueboxService(db_path=db, media_dir=root / "media", providers={})
            imported = service.import_local(wav, analyze=True)
            self.assertEqual(len(imported), 1)
            track = imported[0]
            self.assertIsNotNone(track.bpm)
            assert track.bpm is not None
            self.assertAlmostEqual(track.bpm, 120.0, delta=1.5)
            self.assertIsNotNone(track.lra)
            self.assertIsNotNone(track.peak_dbfs)
            self.assertIsNotNone(track.vocal_score)
            self.assertIsNotNone(track.audit_grade)
            self.assertIsNotNone(track.beat_offset_sec)

            stats = service.analyze(track.id)
            self.assertIsNotNone(stats["bpm"])
            self.assertAlmostEqual(stats["detected_bpm"], 120.0, delta=1.5)

            out = root / "aligned.wav"
            res = service.clip(track.id, out, start=1.13, duration=2.0, align_beat=True)
            self.assertTrue(out.is_file())
            self.assertTrue(res.get("beat_aligned"))
            self.assertEqual(res["track_id"], track.id)
            self.assertEqual(res["license_note"], "Local asset")

    def test_remote_clip_resolution_and_download_reuse(self) -> None:
        class _StubRemote(MusicProvider):
            name = "stub"

            def __init__(self, src: Path) -> None:
                self.src = src
                self.downloads = 0

            def search(self, query: str, limit: int = 10) -> list[Track]:
                return []

            def get_track(self, source_id: str) -> Track | None:
                return Track(
                    id=f"stub:{source_id}",
                    source="stub",
                    source_id=source_id,
                    title="Remote Track",
                    artist="Remote Artist",
                    page_url="https://example.com/track",
                    preview_url="https://example.com/track.mp3",
                    license_note="CC BY 4.0",
                )

            def download(self, track: Track, dest_dir: Path) -> Path:
                self.downloads += 1
                dest_dir.mkdir(parents=True, exist_ok=True)
                out = dest_dir / f"{track.source_id}.wav"
                shutil.copy2(self.src, out)
                return out

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wav = root / "source.wav"
            make_test_wav(wav, seconds=8.0)
            stub = _StubRemote(wav)
            service = CueboxService(
                db_path=root / "cuebox.db",
                media_dir=root / "media",
                providers={"stub": stub},
            )
            out = root / "remote_clip.wav"
            res = service.clip("stub:42", out, start=1.0, duration=2.0)
            self.assertTrue(out.is_file())
            self.assertEqual(res["track_id"], "stub:42")
            self.assertEqual(res["license_note"], "CC BY 4.0")
            self.assertEqual(stub.downloads, 1)

            service.import_track("stub:42", analyze=False)
            self.assertEqual(stub.downloads, 1)
            service.import_track("stub:42", analyze=False, force=True)
            self.assertEqual(stub.downloads, 2)

    def test_mcp_new_cli_parity_parameters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "cuebox.db"
            wav = root / "Kick.wav"
            wav2 = root / "Kick2.wav"
            make_click_wav(wav, bpm=120.0, seconds=10.0)
            make_click_wav(wav2, bpm=100.0, seconds=6.0)
            service = CueboxService(db_path=db, media_dir=root / "media", providers={})

            list_resp = handle_request(service, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            tools = {t["name"]: t for t in list_resp["result"]["tools"]}
            clip_props = tools["music_clip"]["inputSchema"]["properties"]
            self.assertIn("align_beat", clip_props)
            self.assertIn("bpm", clip_props)
            self.assertIn("bpm", tools["music_analyze"]["inputSchema"]["properties"])
            self.assertIn("targets", tools["music_analyze"]["inputSchema"]["properties"])
            self.assertIn("targets", tools["music_import"]["inputSchema"]["properties"])

            analyze_resp = handle_request(service, {
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "music_analyze", "arguments": {"target": str(wav), "bpm": 120}},
            })
            self.assertFalse(analyze_resp["result"]["isError"])
            analyzed = json.loads(analyze_resp["result"]["content"][0]["text"])
            self.assertAlmostEqual(analyzed["detected_bpm"], 120.0, delta=1.5)

            batch_analyze_resp = handle_request(service, {
                "jsonrpc": "2.0", "id": 21, "method": "tools/call",
                "params": {"name": "music_analyze", "arguments": {"targets": [str(wav), str(wav2)]}},
            })
            self.assertFalse(batch_analyze_resp["result"]["isError"])
            batch_analyzed = json.loads(batch_analyze_resp["result"]["content"][0]["text"])
            self.assertEqual(len(batch_analyzed), 2)
            self.assertAlmostEqual(batch_analyzed[0]["detected_bpm"], 120.0, delta=1.5)
            self.assertAlmostEqual(batch_analyzed[1]["detected_bpm"], 100.0, delta=1.5)

            empty_analyze_resp = handle_request(service, {
                "jsonrpc": "2.0", "id": 22, "method": "tools/call",
                "params": {"name": "music_analyze", "arguments": {}},
            })
            self.assertTrue(empty_analyze_resp["result"]["isError"])

            out = root / "mcp_aligned.wav"
            clip_resp = handle_request(service, {
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "music_clip", "arguments": {
                    "target": str(wav), "output": str(out), "start": 1.13,
                    "duration": 2.0, "align_beat": True, "bpm": 120,
                }},
            })
            self.assertFalse(clip_resp["result"]["isError"])
            self.assertTrue(out.is_file())
            self.assertTrue(json.loads(clip_resp["result"]["content"][0]["text"])["beat_aligned"])

            import_resp = handle_request(service, {
                "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {"name": "music_import", "arguments": {
                    "targets": [str(wav), str(wav2)], "analyze": False,
                }},
            })
            self.assertFalse(import_resp["result"]["isError"])
            imported = json.loads(import_resp["result"]["content"][0]["text"])
            self.assertEqual(len(imported), 2)

    def test_store_batch_upsert_and_relations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = LineageStore(db_path=Path(tmp) / "batch.db")
            tracks = [
                Track(id=f"local:t{i}", source="local", source_id=f"t{i}", title=f"Batch {i}", artist="A")
                for i in range(10)
            ]
            with patch.object(store, "_connect", wraps=store._connect) as mock_connect:
                saved = store.upsert_many(tracks)
                self.assertEqual(len(saved), 10)
                self.assertEqual(mock_connect.call_count, 1)

                store.add_relations([(f"local:t{i}", "local:t0", "related") for i in range(1, 5)])
                self.assertEqual(mock_connect.call_count, 2)

            related = store.get_related("local:t0")
            self.assertEqual({t.id for t in related}, {"local:t1", "local:t2", "local:t3", "local:t4"})

    def test_store_versions_and_local_import_and_clip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "cuebox.db"
            media = root / "media"
            wav_orig = root / "A Thousand Years.wav"
            wav_piano = root / "A Thousand Years (Piano Cover).wav"
            make_test_wav(wav_orig, seconds=12.0)
            make_test_wav(wav_piano, seconds=10.0)

            service = CueboxService(db_path=db, media_dir=media, providers={})
            imported = service.import_local(root, license_note="MIT test", analyze=True)
            self.assertEqual(len(imported), 2)

            orig = next(t for t in imported if t.variant_type == "original")
            piano = next(t for t in imported if t.variant_type == "piano")
            self.assertEqual(orig.work_id, piano.work_id)
            self.assertIsNotNone(orig.lufs)
            # Hook detector with 4s window should pinpoint the loud 4..8s section
            stats_4s = service.analyze(orig.id, hook_seconds=4.0)
            self.assertEqual(stats_4s["hook_start"], 4.0)
            self.assertEqual(stats_4s["hook_end"], 8.0)

            versions = service.get_versions(orig.id, fetch_remote=False)
            self.assertEqual({t.id for t in versions}, {orig.id, piano.id})

            # Clip using hook + fade + LUFS normalization
            clipped_path = root / "out" / "hook_clip.wav"
            res = service.clip(
                target=orig.id,
                output=clipped_path,
                duration=4.0,
                use_hook=True,
                fade_in=0.25,
                fade_out=0.5,
                normalize_lufs=-14.0,
            )
            self.assertTrue(clipped_path.is_file())
            self.assertAlmostEqual(res["duration"], 4.0, delta=0.15)
            stats = analyze_audio(clipped_path, hook_seconds=2.0)
            self.assertIsNotNone(stats["lufs"])

    def test_local_search_does_not_query_audius(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "cuebox.db"
            media = root / "media"
            service = CueboxService(db_path=db, media_dir=media)
            service.store.upsert_track(
                Track(id="local:fixture", source="local", source_id="fixture",
                      title="Night Drive", artist="Test Artist"),
            )

            with (
                patch("cuebox.service.AudiusProvider.search", return_value=[]) as remote,
                patch("cuebox.service.OpenverseProvider.search", return_value=[]),
                patch("cuebox.service.CcMixterProvider.search", return_value=[]),
                patch("cuebox.service.InternetArchiveProvider.search", return_value=[]),
                patch("cuebox.service.SoundCloudProvider.search", return_value=[]),
                patch("cuebox.service.YouTubeProvider.search", return_value=[]),
            ):
                with self.subTest(entrypoint="CLI"):
                    output = io.StringIO()
                    with redirect_stdout(output):
                        code = cli_main([
                            "--db", str(db), "--media-dir", str(media),
                            "search", "Night Drive", "--source", "local", "--json",
                        ])
                    self.assertEqual(code, 0)
                    self.assertEqual([track["id"] for track in json.loads(output.getvalue())],
                                     ["local:fixture"])
                    remote.assert_not_called()

                remote.reset_mock()
                with self.subTest(entrypoint="MCP"):
                    response = handle_request(service, {
                        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "music_search", "arguments": {
                            "query": "Night Drive", "source": "local",
                        }},
                    })
                    self.assertFalse(response["result"]["isError"])
                    tracks = json.loads(response["result"]["content"][0]["text"])
                    self.assertEqual([track["id"] for track in tracks], ["local:fixture"])
                    remote.assert_not_called()

                for source in (None, "audius"):
                    with self.subTest(source=source):
                        remote.reset_mock()
                        service.search("Night Drive", source=source)
                        remote.assert_called_once_with("Night Drive", limit=10)

    def test_cli_and_mcp_protocol(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "cuebox.db"
            wav = root / "Night Drive (Slowed + Reverb).wav"
            make_test_wav(wav, seconds=6.0)

            # CLI import + library
            code = cli_main(["--db", str(db), "import", str(wav), "--json"])
            self.assertEqual(code, 0)
            code = cli_main(["--db", str(db), "library", "--variant", "slowed_reverb", "--json"])
            self.assertEqual(code, 0)

            # MCP protocol handshake + tools/list + tools/call
            service = CueboxService(db_path=db, media_dir=root / "media", providers={})
            init_resp = handle_request(service, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            self.assertEqual(init_resp["result"]["serverInfo"]["name"], "cuebox")

            list_resp = handle_request(service, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            tool_names = {t["name"] for t in list_resp["result"]["tools"]}
            self.assertTrue({"music_search", "music_versions", "music_related", "music_analyze", "music_preview", "music_import", "music_clip"} <= tool_names)

            search_resp = handle_request(
                service,
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "music_search", "arguments": {"query": "Night Drive", "source": "local"}},
                },
            )
            self.assertFalse(search_resp["result"]["isError"])
            found = json.loads(search_resp["result"]["content"][0]["text"])
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["variant_type"], "slowed_reverb")

            # Clip via MCP
            clip_out = root / "mcp_clip.wav"
            clip_resp = handle_request(
                service,
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "music_clip",
                        "arguments": {"target": found[0]["id"], "output": str(clip_out), "start": 1.0, "duration": 3.0, "fade_out": 0.5},
                    },
                },
            )
            self.assertFalse(clip_resp["result"]["isError"])
            self.assertTrue(clip_out.is_file())

    def test_cli_batch_parallel_import_and_analyze(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "cuebox.db"
            wav1 = root / "Track One.wav"
            wav2 = root / "Track Two.wav"
            make_test_wav(wav1, seconds=6.0)
            make_test_wav(wav2, seconds=6.0)

            code = cli_main(["--db", str(db), "import", "--no-analyze", str(wav1), str(wav2), "--json"])
            self.assertEqual(code, 0)

            service = CueboxService(db_path=db, media_dir=root / "media", providers={})
            tracks = service.store.search_local(limit=10)
            self.assertEqual(len(tracks), 2)
            self.assertTrue(all(t.lufs is None for t in tracks))

            ids = [t.id for t in tracks]
            code = cli_main(["--db", str(db), "analyze", *ids, "--json"])
            self.assertEqual(code, 0)
            refreshed = service.store.search_local(limit=10)
            self.assertTrue(all(t.lufs is not None for t in refreshed))

    def test_new_providers_parsing_and_sources_endpoints(self) -> None:
        # 1. Openverse mapping (ms -> sec, CC attribution)
        ov = OpenverseProvider()
        with patch.object(ov, "_get_json", return_value={
            "results": [{
                "id": "ov-1",
                "title": "Moonlight (Piano Cover)",
                "creator": "alice",
                "duration": 12500,
                "url": "https://cdn.example.com/moonlight.mp3",
                "foreign_landing_url": "https://example.com/ov-1",
                "license": "by",
                "license_version": "4.0",
                "license_url": "https://creativecommons.org/licenses/by/4.0/",
                "filetype": "mp3",
                "tags": [{"name": "piano"}],
            }]
        }):
            tracks = ov.search("moonlight", limit=5)
            self.assertEqual(len(tracks), 1)
            self.assertEqual(tracks[0].id, "openverse:ov-1")
            self.assertEqual(tracks[0].duration, 12.5)
            self.assertEqual(tracks[0].variant_type, "piano")
            self.assertIn("CC BY 4.0", tracks[0].license_note or "")

        # 2. ccMixter mapping (mm:ss duration, BPM, remix parent)
        cm = CcMixterProvider()
        with patch.object(cm, "_query", return_value=[{
            "upload_id": 42,
            "upload_name": "Winter Forest (Remix)",
            "user_real_name": "Stefan",
            "upload_tags": ",remix,electronic,",
            "upload_extra": {"usertags": "electronic,chill", "bpm": 114},
            "file_page_url": "https://ccmixter.org/files/s/42",
            "license_name": "CC BY 4.0",
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
            "files": [{
                "file_name": "track.mp3",
                "download_url": "https://ccmixter.org/content/s/track.mp3",
                "file_format_info": {"default-ext": "mp3", "ps": "3:30"},
            }],
        }]):
            tracks = cm.search("winter", limit=5)
            self.assertEqual(len(tracks), 1)
            self.assertEqual(tracks[0].id, "ccmixter:42")
            self.assertEqual(tracks[0].duration, 210.0)
            self.assertEqual(tracks[0].bpm, 114.0)
            self.assertEqual(tracks[0].variant_type, "remix")

        # 3. Internet Archive search + get_track audio file resolution
        ia = InternetArchiveProvider()
        with patch.object(ia, "_get_json", return_value={
            "response": {"docs": [{
                "identifier": "DayAway",
                "title": "Day Away",
                "creator": "ratt_b",
                "subject": ["piano"],
                "licenseurl": "https://creativecommons.org/licenses/by/4.0/",
            }]}
        }):
            tracks = ia.search("piano", limit=5)
            self.assertEqual(len(tracks), 1)
            self.assertEqual(tracks[0].id, "archive:DayAway")
            self.assertEqual(tracks[0].page_url, "https://archive.org/details/DayAway")

        with patch.object(ia, "_get_json", return_value={
            "metadata": {"title": "Day Away", "creator": "ratt_b", "subject": "piano"},
            "files": [
                {"name": "DayAway_64kb.mp3", "source": "derivative", "length": "95.56"},
                {"name": "DayAway.mp3", "source": "original", "length": "95.56"},
            ],
        }):
            resolved = ia.get_track("DayAway")
            self.assertIsNotNone(resolved)
            assert resolved is not None
            self.assertEqual(resolved.preview_url, "https://archive.org/download/DayAway/DayAway.mp3")
            self.assertEqual(resolved.duration, 95.56)

        # 4. SoundCloud & YouTube yt-dlp parsing
        sc = SoundCloudProvider(ytdlp_bin="yt-dlp")
        with patch.object(sc, "_run_json_lines", return_value=[{
            "id": "794152339",
            "title": "Cyberpunk Phonk",
            "uploader": "omfgshiloh",
            "duration": 237.3,
            "webpage_url": "https://soundcloud.com/omfgshiloh/cyberpunk-phonk",
        }]):
            tracks = sc.search("cyberpunk phonk", limit=5)
            self.assertEqual(tracks[0].id, "soundcloud:794152339")
            self.assertEqual(tracks[0].variant_type, "phonk")

        yt = YouTubeProvider(ytdlp_bin="yt-dlp")
        with patch.object(yt, "_run_json_lines", return_value=[{
            "id": "LBgQ_BMJmNo",
            "title": "Risk It All (Piano Cover)",
            "channel": "Hyunjoo Jung",
            "duration": 206,
            "webpage_url": "https://www.youtube.com/watch?v=LBgQ_BMJmNo",
        }]):
            tracks = yt.search("piano cover", limit=5)
            self.assertEqual(tracks[0].id, "youtube:LBgQ_BMJmNo")
            self.assertEqual(tracks[0].variant_type, "piano")

        # 5. CLI `sources` & MCP `music_sources` + multi-provider interleaving & fault tolerance
        class _StubProvider(MusicProvider):
            def __init__(self, name: str, tracks: list[Track] | None = None, fail: bool = False) -> None:
                self.name = name
                self._tracks = tracks or []
                self._fail = fail

            def search(self, query: str, limit: int = 10) -> list[Track]:
                if self._fail:
                    raise RuntimeError("boom")
                return self._tracks[:limit]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "cuebox.db"
            output = io.StringIO()
            with redirect_stdout(output):
                code = cli_main(["--db", str(db), "sources", "--json"])
            self.assertEqual(code, 0)
            src_names = {s["name"] for s in json.loads(output.getvalue())}
            self.assertEqual(
                src_names,
                {"audius", "openverse", "ccmixter", "archive", "soundcloud", "youtube", "local"},
            )

            svc = CueboxService(
                db_path=db,
                media_dir=root / "media",
                providers={
                    "p1": _StubProvider("p1", [
                        Track(id="p1:1", source="p1", source_id="1", title="A1", artist="X"),
                        Track(id="p1:2", source="p1", source_id="2", title="A2", artist="X"),
                    ]),
                    "p2": _StubProvider("p2", [
                        Track(id="p2:1", source="p2", source_id="1", title="B1", artist="Y"),
                    ]),
                    "broken": _StubProvider("broken", fail=True),
                },
            )
            merged = svc.search("test", limit=3)
            self.assertEqual([t.id for t in merged], ["p1:1", "p2:1", "p1:2"])

            resp = handle_request(svc, {
                "jsonrpc": "2.0", "id": 9, "method": "tools/call",
                "params": {"name": "music_sources", "arguments": {}},
            })
            self.assertFalse(resp["result"]["isError"])
            mcp_sources = json.loads(resp["result"]["content"][0]["text"])
            self.assertEqual([s["name"] for s in mcp_sources], ["p1", "p2", "broken"])


if __name__ == "__main__":
    unittest.main()
