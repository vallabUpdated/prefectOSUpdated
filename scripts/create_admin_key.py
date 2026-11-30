#!/usr/bin/env python3
"""Create a System Admin access key for signing in to PrefectOS.

Run from the project root:

    python scripts/create_admin_key.py --name "Vallab" --email you@example.com

The key is generated on this machine, appended to data/api_keys.json (the same
file the server's /api/admin/keys endpoints and access.py read) and printed
ONCE. Paste it into the "Log In to Prefect OS" dialog. No server restart is
needed — the file is read on every sign-in.

Options:
    --institution "My Bank"   shown in the workspace header (default: Imperial Financial Bank)
    --days 90                 make the key expire after N days (default: never)
    --role "System Admin"     any other role name creates a non-admin key
    --keys-file PATH          default: $PREFECTOS_KEYS_PATH or data/api_keys.json

To turn a key off later, set its "status" to "REVOKED" in data/api_keys.json.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    p = argparse.ArgumentParser(description="Create a PrefectOS access key (System Admin by default).")
    p.add_argument("--name", default="Administrator")
    p.add_argument("--email", default="admin@institution.com")
    p.add_argument("--institution", default="Imperial Financial Bank")
    p.add_argument("--role", default="System Admin")
    p.add_argument("--days", type=int, default=0, help="expire after N days (0 = never)")
    p.add_argument("--keys-file", default=os.environ.get("PREFECTOS_KEYS_PATH") or str(ROOT / "data" / "api_keys.json"))
    a = p.parse_args()

    path = Path(a.keys_file)
    entries: list = []
    if path.exists():
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as e:
            print(f"error: {path} is not valid JSON ({e}); fix it first — nothing was written.", file=sys.stderr)
            return 1
        if not isinstance(entries, list):
            print(f"error: {path} must contain a JSON list; nothing was written.", file=sys.stderr)
            return 1

    slug = re.sub(r"[^a-z0-9]+", "_", a.role.lower()).strip("_") or "user"
    if slug == "system_admin":
        slug = "admin"
    key = f"prf_live_{slug}_{secrets.token_hex(16)}"      # 128 random bits

    now = datetime.now()
    entry = {
        "key": key,
        "name": a.name,
        "email": a.email,
        "role": a.role,
        "institution": a.institution,
        "status": "ACTIVE",
        "created_at": now.isoformat(),
    }
    if a.days > 0:
        entry["expires_at"] = (now + timedelta(days=a.days)).isoformat()   # naive local time, as access.py compares

    entries.append(entry)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(entries, indent=2), encoding="utf-8")
    os.replace(tmp, path)                                  # all-or-nothing: never leaves a half-written file

    print(f"Created {a.role} key for {a.name} <{a.email}>")
    print(f"  file:    {path}")
    print(f"  expires: {entry.get('expires_at', 'never')}")
    print()
    print(f"  {key}")
    print()
    print("Copy it now — paste it into the sign-in dialog. Anyone holding this key has that role.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
