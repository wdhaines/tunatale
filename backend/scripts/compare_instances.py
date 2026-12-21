#!/usr/bin/env python3
"""Say loudly where the two prods (the box and the laptop instance) differ (tunatale-fc8f).

``switch.sh`` moves data between them, never settings, so one set on one side only stayed
unset on the other: PARKED_LANGUAGES, until the owner saw Slovene in the box's picker.

    python - report < compare_instances.py     inside an instance: its runtime, packages, settings
    python compare_instances.py compare laptop.json box.json

``report`` is piped into each side's own interpreter, so it answers for the code that side
really runs, at any commit. ``./switch.sh compare`` does both halves.

A setting must match unless ``DELIBERATE`` gives the reason it does not. Secrets and account
names leave an instance as hashes. ``compare`` runs on the Mac's own ``python3``: stdlib only,
and no syntax newer than 3.9.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

_OWN_DISK = "a path on that side's own disk"
_HANDOVER = "data-transfer.sh flips it when learning moves"

# Settings the two sides hold differently on purpose, each with its reason.
DELIBERATE = {
    "database_url": _OWN_DISK,
    "auth_database_url": _OWN_DISK,
    "media_dir": _OWN_DISK,
    "audio_dir": _OWN_DISK,
    "anki_collection_path": _OWN_DISK,
    "anki_media_path": _OWN_DISK,
    "google_application_credentials": _OWN_DISK,
    "llm_usage_ledger_path": _OWN_DISK,
    "anki_backup_dir": _OWN_DISK,
    "db_backup_dir": _OWN_DISK,
    "migration_backup_dir": _OWN_DISK,
    "anki_fallback_log": _OWN_DISK,
    "sync_log": _OWN_DISK,
    "warning_log": _OWN_DISK,
    "client_log": _OWN_DISK,
    "action_log": _OWN_DISK,
    "tt_collection_path": _OWN_DISK,
    "azure_tts_usage_ledger_path": _OWN_DISK,
    "audio_alignment_cache_dir": _OWN_DISK,
    "tts_cache_dir": _OWN_DISK,
    "sync_enabled": _HANDOVER,
    "parked_at": _HANDOVER,
    "sync_password": "the laptop reads it from the Keychain, the box from a file",
    "sync_password_file": "the laptop reads it from the Keychain, the box from a file",
    "tt_env": "only the box runs the prod profile's boot checks",
    "session_secret": "each side signs its own login cookies",
    "trusted_proxy_header": "only the box sits behind Caddy",
    "cors_origins": "each side has its own address",
    "forvo_enabled": "Forvo refuses datacenter addresses, so the box goes without (tunatale-kbb.13)",
    "anki_deck_name": "read only with no DATABASE_URLS; both sides set it and name decks by id",
    "tz": "the box's clock is UTC and needs it; the utc_offset line compares the result",
}

_PRIVATE = re.compile(r"key$|secret|password|email|username")


def ffmpeg_versions() -> dict[str, str]:
    """ffmpeg, libopus and LAME as ``build-ffmpeg.sh`` wrote them into the build's own version.

    Another ffmpeg does not say which libraries it was linked with, so it is named as not the
    pinned build, which is a difference by itself."""
    import shutil
    import subprocess

    if not shutil.which("ffmpeg"):
        return dict.fromkeys(("ffmpeg", "libopus", "lame"), "not installed")
    said = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, check=True).stdout.split()[2]
    pinned = re.fullmatch(r"(.+)-tunatale-opus(.+)-lame(.+)", said)
    ffmpeg, libopus, lame = pinned.groups() if pinned else (said, *["not the pinned build"] * 2)
    return {"ffmpeg": ffmpeg, "libopus": libopus, "lame": lame}


def report() -> dict:
    """What this instance runs on. Imports live here: ``compare`` has none of them."""
    import importlib.metadata
    import platform
    import sqlite3
    import ssl
    from datetime import datetime

    from app.config import settings

    values = settings.model_dump(mode="json", exclude=set(DELIBERATE))
    # Which languages an instance opens must match; where each file lives is its own.
    values["database_urls"] = sorted(values["database_urls"])
    for name, value in values.items():
        if value and _PRIVATE.search(name):
            values[name] = "sha256:" + hashlib.sha256(str(value).encode()).hexdigest()[:12]
    return {
        "runtime": {
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "openssl": ssl.OPENSSL_VERSION.split()[1],
            **ffmpeg_versions(),
            "utc_offset": str(datetime.now().astimezone().utcoffset()),
        },
        "packages": {d.metadata["Name"].lower(): d.version for d in importlib.metadata.distributions()},
        "settings": values,
    }


def differences(laptop: dict, box: dict) -> list[str]:
    """One line per thing that should match and does not."""
    lines = []
    for part in ("runtime", "packages", "settings"):
        ours, theirs = laptop[part], box[part]
        for name in sorted(set(ours) | set(theirs)):
            if name in ours and name in theirs and ours[name] == theirs[name]:
                continue
            # The laptop carries the alignment group on purpose (switch.sh::build).
            if part == "packages" and name not in theirs:
                continue
            label = name.upper() if part == "settings" else name
            lines.append(f"{label}: laptop {_shown(ours, name)}, box {_shown(theirs, name)}")
    return lines


def _shown(side: dict, name: str) -> str:
    return json.dumps(side[name]) if name in side else "does not have it"


def main(argv: list[str]) -> int:
    if argv == ["report"]:
        print(json.dumps(report()))
        return 0
    laptop, box = (json.loads(Path(p).read_text()) for p in argv[1:])
    lines = differences(laptop, box)
    if not lines:
        print("==> the laptop and the box match: runtime, packages and settings")
        return 0
    print(f"!!! THE LAPTOP AND THE BOX DIFFER in {len(lines)} place(s) that should match:")
    for line in lines:
        print(f"!!!   {line}")
    print(
        "!!! Settings: backend/.env on the box, ~/TunaTaleLive/live.env on the laptop. Runtime: deploy one commit to both, or uv python install --reinstall."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
