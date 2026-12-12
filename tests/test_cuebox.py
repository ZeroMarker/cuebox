"""End-to-end tests for cuebox lineage, SQLite store, FFmpeg audio tools, CLI, and MCP server."""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from cuebox.audio import analyze_audio, clip_audio
from cuebox.cli import main as cli_main
from cuebox.lineage import canonicalize_title, classify_variant, make_work_id
from cuebox.mcp_server import handle_request
from cuebox.models import Track
from cuebox.service import CueboxService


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

            with patch("cuebox.service.AudiusProvider.search", return_value=[]) as remote:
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


if __name__ == "__main__":
    unittest.main()
