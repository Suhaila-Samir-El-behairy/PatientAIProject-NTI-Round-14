"""Encryption key tools.

    python -m apps.storage.keys new       # print a new key for DATA_ENCRYPTION_KEY
    python -m apps.storage.keys status    # which key ids the stored rows use
    python -m apps.storage.keys rotate    # re-encrypt all rows with the current key

Rotation: put the new key in DATA_ENCRYPTION_KEY and move the old one to
DATA_ENCRYPTION_OLD_KEYS (comma separated), restart, run ``rotate``, check
``status`` shows only the new id, then remove the old key.
"""
from __future__ import annotations

import sys

from apps.storage.crypto import new_key_spec


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else ""
    if cmd == "new":
        print(new_key_spec())
        return 0
    if cmd in ("status", "rotate"):
        from apps.storage.db import Database
        db = Database.from_settings()
        if cmd == "rotate":
            print("re-encrypted:", db.rotate())
        print(f"current key: {db.cipher.current_id}; rows per key id: {db.key_usage()}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
