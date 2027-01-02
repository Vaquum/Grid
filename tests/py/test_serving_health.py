'''Check live, stopped and malformed serving heartbeats.'''

import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from grid.serving_health import healthy


class TestServingHealth(unittest.TestCase):
    def test_stopped_publication(self) -> None:
        now = datetime.now(UTC)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'serving_manifest.json'
            self.assertFalse(healthy(path, now))
            path.write_text(json.dumps({'version': 1, 'series': {},
                                        'generated_at': now.isoformat()}))
            self.assertTrue(healthy(path, now))
            self.assertTrue(healthy(path, now + timedelta(seconds=120)))
            self.assertFalse(healthy(path, now + timedelta(seconds=121)))
            self.assertFalse(healthy(path, now - timedelta(seconds=1)))
            for version in (True, 1.0):
                path.write_text(json.dumps({'version': version, 'series': {},
                                            'generated_at': now.isoformat()}))
                self.assertFalse(healthy(path, now))
            for raw in ('{', 'null', '{}', '{"generated_at":1}',
                        '{"generated_at":"2027-01-01T00:00:00"}'):
                path.write_text(raw)
                self.assertFalse(healthy(path, now))
