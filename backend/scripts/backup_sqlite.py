"""Safe online SQLite hot backup script for 24/7 VPS cron scheduling."""

from __future__ import annotations

import argparse
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def backup_sqlite(source_path: Path, backup_dir: Path, keep_last: int) -> Path:
    """Create a consistent WAL-safe SQLite snapshot and prune old backups."""
    if not source_path.exists():
        raise FileNotFoundError(f"SQLite database not found: {source_path}")

    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    target = backup_dir / f"trading_desk_{stamp}.db"

    src_conn = sqlite3.connect(source_path)
    dst_conn = sqlite3.connect(target)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    existing = sorted(backup_dir.glob("trading_desk_*.db"))
    for stale in existing[:-keep_last] if keep_last > 0 else []:
        stale.unlink(missing_ok=True)

    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="Hot-backup Agentic Trading Desk SQLite DB.")
    parser.add_argument("--db", default="./var/trading_desk.db", help="Path to source SQLite DB")
    parser.add_argument("--out", default="./var/backups", help="Output directory for backups")
    parser.add_argument("--keep", type=int, default=14, help="Number of recent backups to retain")
    args = parser.parse_args()

    saved = backup_sqlite(Path(args.db), Path(args.out), args.keep)
    size_kb = round(saved.stat().st_size / 1024.0, 2)
    print(f"BACKUP_OK path={saved} size_kb={size_kb}")


if __name__ == "__main__":
    main()
