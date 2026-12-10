"""Manage per-user staff tokens and roles (the staff users file, STAFF_USERS_PATH).

    python scripts/staff_users.py add dr.amira clinician --contact D011
    python scripts/staff_users.py add sara reception
    python scripts/staff_users.py list
    python scripts/staff_users.py rotate dr.amira      # new token, old one stops working
    python scripts/staff_users.py disable sara          # keeps the name for the audit trail
    python scripts/staff_users.py enable sara

The token is printed ONCE; only its SHA-256 hash is stored. Hand it to the person
privately. The running API picks up changes without a restart.
Roles: clinician (pages, ack as themselves, session traces), reception (pages,
session traces, patient data requests), admin (everything).
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from apps.agents.shared.config import get_settings  # noqa: E402
from apps.api.middleware.auth import ROLES, StaffDirectory, hash_token  # noqa: E402

NAME_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789._-")


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"users": []}


def save(path: Path, data: dict) -> None:
    StaffDirectory(data["users"])                       # validate before writing
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".staff_users.")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.chmod(tmp, 0o600)                                # hashes only, but still nobody else's business
    os.replace(tmp, path)


def find(data: dict, name: str) -> dict:
    for u in data["users"]:
        if u["name"] == name:
            return u
    sys.exit(f"no staff user {name!r}")


def new_token(user: dict) -> str:
    token = secrets.token_urlsafe(32)
    user["token_hash"] = hash_token(token)
    user["token_created_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return token


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", default=get_settings().staff_users_path, help="staff users file")
    sub = ap.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add")
    add.add_argument("name")
    add.add_argument("role", choices=sorted(ROLES))
    add.add_argument("--contact", help="roster id in data/synthetic/doctors.json (clinicians)")
    for cmd in ("rotate", "disable", "enable", "remove"):
        sub.add_parser(cmd).add_argument("name")
    sub.add_parser("list")
    args = ap.parse_args(argv)

    path = Path(args.file)
    data = load(path)

    if args.cmd == "list":
        for u in data["users"]:
            state = "disabled" if u.get("disabled") else "active"
            print(f"{u['name']:<20} {u['role']:<10} {u.get('contact_id') or '-':<6} {state}  "
                  f"token since {u.get('token_created_at', '?')}")
        return 0

    if args.cmd == "add":
        name = args.name.lower()
        if not set(name) <= NAME_CHARS or not 2 <= len(name) <= 40:
            sys.exit("name: 2-40 characters, lower-case letters, digits, '.', '_' or '-'")
        if any(u["name"] == name for u in data["users"]):
            sys.exit(f"staff user {name!r} already exists (use rotate)")
        if args.role == "clinician" and not args.contact:
            print("note: a clinician without --contact can't acknowledge pages", file=sys.stderr)
        user = {"name": name, "role": args.role, "contact_id": args.contact}
        token = new_token(user)
        data["users"].append(user)
    elif args.cmd == "rotate":
        user = find(data, args.name)
        token = new_token(user)
    else:
        user = find(data, args.name)
        if args.cmd == "remove":
            data["users"].remove(user)
        else:
            user["disabled"] = args.cmd == "disable"
        token = None

    save(path, data)
    if token:
        print(f"Token for {user['name']} ({user['role']}). Shown once; send it privately:\n\n{token}\n")
    else:
        print(f"{args.cmd}d {args.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
