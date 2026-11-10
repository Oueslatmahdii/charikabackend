"""Backup and restore drill (Phase 14) — local Docker setup.

    python -m scripts.backup                 # database dump + uploaded files → backups/
    python -m scripts.backup --verify FILE   # restore FILE into a scratch database, compare row counts
    python -m scripts.backup --keep 14       # also delete all but the 14 newest backups

* Database: `pg_dump -Fc` (compressed, restorable table by table) run INSIDE
  the db container, so no PostgreSQL tools are needed on Windows.
* Files: the storage folder zipped next to the dump (same timestamp).
* A backup you never restored is a hope, not a backup: `--verify` restores into
  `<db>_restore_check`, compares the row count of every table with the live
  database, then drops the scratch database. The live database is never touched.

Production (AWS): RDS automated backups + point-in-time recovery, S3 versioning
for files — see docs/operations.md. Restoring INTO the live database is a
deliberate manual step documented there, not a flag of this script.
"""

import argparse
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from app.core.config import settings

ROOT = Path(__file__).resolve().parent.parent
BACKUPS = ROOT / "backups"
USER = settings.postgres_user
DB = settings.postgres_db


def compose(*args: str, stdin=None, stdout=None, check=True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", "compose", *args], cwd=ROOT, stdin=stdin, stdout=stdout, check=check,
        stderr=subprocess.PIPE,
    )


def psql(sql: str, db: str = DB) -> str:
    result = subprocess.run(
        ["docker", "compose", "exec", "-T", "db", "psql", "-U", USER, "-d", db, "-Atc", sql],
        cwd=ROOT, capture_output=True, text=True, check=True,
    )
    return result.stdout.strip()


def backup() -> Path:
    BACKUPS.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    dump = BACKUPS / f"charika-{stamp}.dump"
    with dump.open("wb") as out:
        compose("exec", "-T", "db", "pg_dump", "-U", USER, "-d", DB, "-Fc", stdout=out)
    print(f"database -> {dump.name} ({dump.stat().st_size / 1024:.0f} KB)")

    storage = ROOT / settings.storage_dir
    if storage.exists():
        archive = shutil.make_archive(str(BACKUPS / f"storage-{stamp}"), "zip", storage)
        print(f"files    -> {Path(archive).name} ({Path(archive).stat().st_size / 1024:.0f} KB)")
    return dump


def table_counts(db: str) -> dict[str, int]:
    tables = psql(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename", db
    ).splitlines()
    return {t: int(psql(f'SELECT count(*) FROM "{t}"', db)) for t in tables}


def verify(dump: Path) -> bool:
    scratch = f"{DB}_restore_check"
    psql(f'DROP DATABASE IF EXISTS "{scratch}"', "postgres")
    psql(f'CREATE DATABASE "{scratch}"', "postgres")
    try:
        with dump.open("rb") as source:
            compose(
                "exec", "-T", "db", "pg_restore", "-U", USER, "-d", scratch, "--no-owner", "--exit-on-error",
                stdin=source,
            )
        restored, live = table_counts(scratch), table_counts(DB)
        ok = True
        for table in sorted(live):
            same = restored.get(table) == live[table]
            ok &= same or table == "alembic_version"
            mark = "ok" if same else "DIFFERENT (changed since the backup?)"
            print(f"  {table:<28} live {live[table]:>6}  restored {restored.get(table, "-"):>6}  {mark}")
        print("restore drill:", "PASSED" if ok else "row counts differ (normal if data changed since the dump)")
        return ok
    finally:
        psql(f'DROP DATABASE IF EXISTS "{scratch}"', "postgres")


def prune(keep: int) -> None:
    for pattern in ("charika-2*.dump", "storage-*.zip"):
        for old in sorted(BACKUPS.glob(pattern), reverse=True)[keep:]:
            old.unlink()
            print(f"deleted old backup {old.name}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--verify", type=Path, help="restore this dump into a scratch database and compare")
    parser.add_argument("--keep", type=int, help="keep only the N newest backups")
    args = parser.parse_args()
    if args.verify:
        return 0 if verify(args.verify) else 1
    dump = backup()
    if args.keep:
        prune(args.keep)
    return 0 if verify(dump) else 1


if __name__ == "__main__":
    sys.exit(main())
