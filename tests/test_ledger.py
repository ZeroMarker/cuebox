import tempfile
import unittest
from pathlib import Path

from cuebox.cli import main as cue_main
from cuebox.ledger import load_ledger


class TestCueboxLedger(unittest.TestCase):
    def test_ledger_add_reject_check_stats(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ledger_p = Path(td) / "ledger.json"
            self.assertEqual(
                cue_main([
                    "ledger", "--ledger", str(ledger_p),
                    "add", "soundcloud:123", "--project", "demo", "--bpm", "124", "--genre", "House", "--vocal", "false",
                ]),
                0,
            )
            self.assertEqual(
                cue_main(["ledger", "--ledger", str(ledger_p), "reject", "audius:999", "--reason", "clipping"]),
                0,
            )
            self.assertEqual(
                cue_main(["ledger", "--ledger", str(ledger_p), "check", "soundcloud:123", "--strict"]),
                1,
            )
            self.assertEqual(
                cue_main(["ledger", "--ledger", str(ledger_p), "check", "youtube:fresh", "--strict"]),
                0,
            )
            self.assertEqual(cue_main(["ledger", "--ledger", str(ledger_p), "stats"]), 0)
            data = load_ledger(ledger_p)
            self.assertEqual(len(data["used"]), 1)
            self.assertEqual(len(data["rejected"]), 1)


if __name__ == "__main__":
    unittest.main()
