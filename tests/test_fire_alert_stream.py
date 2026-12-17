"""Safety checks for private recording replay; no network, app or media required."""
import json
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import fire_alert_stream as replay


class LocalSources(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / 'archive'
        manifest = []
        for key in replay.CLIPS:
            path = self.root / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(key.encode())
            manifest.append(dict(file=key,sha256=sha256(key.encode()).hexdigest()))
        payload = json.dumps(manifest).encode()
        (self.root / 'manifest.json').write_bytes(payload)
        pin = patch.object(replay,'MANIFEST',sha256(payload).hexdigest())
        pin.start()
        self.addCleanup(pin.stop)

    def test_modified_video_or_manifest_fails_before_any_reader_starts(self):
        paths = replay.inputs(self.root)
        self.assertEqual(paths, [self.root / key for key in replay.CLIPS])
        paths[-1].write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'Changed archive'):
            replay.inputs(self.root)
        (self.root / 'manifest.json').write_bytes(b'[]')
        with self.assertRaisesRegex(ValueError,'Changed archive'):
            replay.inputs(self.root)

    def test_identical_bytes_outside_archive_cannot_be_loaded(self):
        clip = self.root / replay.CLIPS[0]
        original = clip.rename(self.root.parent / 'outside')
        clip.symlink_to(original)
        with self.assertRaisesRegex(ValueError,'escaped'):
            replay.inputs(self.root)
