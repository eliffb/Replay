"""One way to hash JSON, so that equal values always hash alike.

Postgres jsonb does not keep the order of keys, so the order must not matter.
"""

import hashlib
import json


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def canonical_hash(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()
