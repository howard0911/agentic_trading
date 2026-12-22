"""Stability & soak health-check script for 48-hour unattended operation."""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

import httpx


def check_sqlite(db_path: Path) -> tuple[bool, str]:
    if not db_path.exists():
        return False, f"SQLite file not found: {db_path}"
    conn = sqlite3.connect(db_path)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        pos_cnt = conn.execute("SELECT COUNT(*) FROM positions WHERE status='open'").fetchone()[0]
        trd_cnt = conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
        run_cnt = conn.execute("SELECT COUNT(*) FROM agent_runs").fetchone()[0]
        size_kb = round(db_path.stat().st_size / 1024.0, 2)
        ok = integrity == "ok"
        return ok, (
            f"integrity={integrity} size={size_kb}KB "
            f"open_positions={pos_cnt} trades={trd_cnt} agent_runs={run_cnt}"
        )
    finally:
        conn.close()


def run_probe(api_base: str, db_path: Path) -> bool:
    with httpx.Client(timeout=8.0) as client:
        h = client.get(f"{api_base}/health")
        h.raise_for_status()
        health = h.json()

        s = client.get(f"{api_base}/api/snapshot")
        s.raise_for_status()
        snap = s.json()

    db_ok, db_msg = check_sqlite(db_path)
    print(
        f"[OK] uptime={health['uptime_seconds']}s paused={health['paused']} "
        f"ws={health['ws_clients']} equity=${snap['equity']:.2f} "
        f"quotes={len(snap.get('market_quotes', []))} | DB: {db_msg}"
    )
    return db_ok and health.get("status") == "ok"


def main() -> int:
    parser = argparse.ArgumentParser(description="Probe backend health for 48h soak verification.")
    parser.add_argument("--api-base", default="http://127.0.0.1:8000")
    parser.add_argument("--db-path", default="./var/trading_desk.db")
    parser.add_argument("--samples", type=int, default=1, help="Number of health probes to run.")
    parser.add_argument("--interval-sec", type=float, default=5.0, help="Seconds between probes.")
    args = parser.parse_args()

    db_path = Path(args.db_path)
    all_ok = True
    for idx in range(args.samples):
        try:
            ok = run_probe(args.api_base, db_path)
            all_ok = all_ok and ok
        except Exception as exc:
            print(f"[FAIL] probe {idx + 1}: {exc}")
            all_ok = False
        if idx + 1 < args.samples:
            time.sleep(args.interval_sec)
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
