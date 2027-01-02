'''Check the serving heartbeat independently of the scheduler process.'''

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

__all__ = ['healthy']

MAX_AGE_SECONDS = 120


def healthy(manifest: Path, now: datetime) -> bool:

    '''
    Check the publication time against the consumer freshness limit.

    Args:
        manifest (Path): Published serving manifest
        now (datetime): Current UTC time

    Returns:
        bool: Whether the scheduler published a recent manifest
    '''

    try:
        data = json.loads(manifest.read_bytes())
        published = datetime.fromisoformat(data['generated_at'])
        age = (now - published).total_seconds()
        return (0 <= age <= MAX_AGE_SECONDS and type(data['version']) is int
                and data['version'] == 1
                and isinstance(data['series'], dict))
    except (OSError, KeyError, ValueError, TypeError):
        return False


if __name__ == '__main__':
    sys.exit(0 if healthy(Path(sys.argv[1]), datetime.now(UTC)) else 1)
