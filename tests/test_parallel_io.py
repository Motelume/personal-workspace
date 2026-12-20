"""Deterministic checks for short Windows sharing conflicts during atomic save."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from workspace_common import atomic_text


class ParallelSave(unittest.TestCase):
    def test_retry_rename_and_protect_manual_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"tasks.json"
            replace = Path.replace
            for manual in (False, True):
                path.write_text("initial")
                calls = []

                def on_replace(src, dst):
                    calls.append(src)
                    if len(calls) == 1:
                        if manual:
                            path.write_text("manual")
                        denied = PermissionError("sharing violation")
                        denied.winerror = 5
                        raise denied
                    return replace(src, dst)

                with patch.object(Path, "replace", on_replace):
                    if manual:
                        with self.assertRaisesRegex(ValueError, "编辑"):
                            atomic_text(path, "new", expected_bytes=b"initial")
                    else:
                        atomic_text(path, "new", expected_bytes=b"initial")
                self.assertEqual("manual" if manual else "new", path.read_text())
                self.assertEqual(1 if manual else 2, len(calls))
                self.assertEqual([path], list(Path(tmp).iterdir()))
