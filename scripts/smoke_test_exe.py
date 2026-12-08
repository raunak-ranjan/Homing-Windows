"""Frozen EXE runtime smoke test for CI environments."""

from __future__ import annotations

from contextlib import closing
import gc
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile


REQUIRED_TABLES = {
    "scans",
    "events",
    "organization_transactions",
    "transaction_items",
    "organization_rules",
}


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    exe_path = repo_root / "dist" / "Homing" / "Homing.exe"
    if not exe_path.is_file():
        print(f"ERROR: Frozen executable not found: {exe_path}", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory(prefix="homing_ci_localappdata_") as tmp_dir:
        local_app_data = Path(tmp_dir)
        expected_db = local_app_data / "Homing" / "homing.db"

        child_env = {
            key: value
            for key, value in os.environ.items()
            if key.upper() != "HOMING_DB_PATH"
        }
        child_env["LOCALAPPDATA"] = str(local_app_data)

        proc = subprocess.Popen(
            [str(exe_path), "--smoke-test"],
            cwd=str(exe_path.parent),
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        try:
            stdout, stderr = proc.communicate(timeout=45)
        except subprocess.TimeoutExpired:
            proc.terminate()
            stdout, stderr = proc.communicate(timeout=10)
            print("ERROR: Homing.exe --smoke-test timed out.", file=sys.stderr)
            if stdout:
                print("STDOUT:\n" + stdout, file=sys.stderr)
            if stderr:
                print("STDERR:\n" + stderr, file=sys.stderr)
            return 1

        if proc.returncode != 0:
            print(
                f"ERROR: Homing.exe --smoke-test exited with code {proc.returncode}",
                file=sys.stderr,
            )
            if stdout:
                print("STDOUT:\n" + stdout, file=sys.stderr)
            if stderr:
                print("STDERR:\n" + stderr, file=sys.stderr)
            return proc.returncode

        if not expected_db.is_file():
            print(
                f"ERROR: Expected isolated database was not created at {expected_db}",
                file=sys.stderr,
            )
            return 1

        with closing(sqlite3.connect(expected_db)) as conn:
            integrity = conn.execute("PRAGMA integrity_check;").fetchone()
            if not integrity or integrity[0].lower() != "ok":
                print(f"ERROR: SQLite integrity check failed: {integrity}", file=sys.stderr)
                return 1
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table';"
                ).fetchall()
            }
            missing = REQUIRED_TABLES - tables
            if missing:
                print(f"ERROR: Missing SQLite tables: {sorted(missing)}", file=sys.stderr)
                return 1

        gc.collect()
        print(f"SMOKE TEST PASSED: {exe_path} initialized {expected_db} with tables {sorted(tables)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
