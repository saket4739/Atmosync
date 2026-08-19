"""
Runs the dbt transformation layer from the web UI.

Two execution paths, in order of preference:

  1. dbt   - shells out to `dbt run --profiles-dir .` exactly as you would
             from a terminal. This is the real path.
  2. direct- if the dbt CLI isn't installed, the same .sql model files are
             read off disk, their `ref()` and `source()` calls resolved, and
             the resulting SQL executed against SQLite.

The fallback deliberately reads the same files rather than keeping a second
copy of the SQL. Edit a model and both paths change together - there is no
version of the logic that can drift out of sync.
"""

import os
import re
import sqlite3
import subprocess
import time

DBT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dbt_atmosync")

# name, path relative to dbt_atmosync/models, materialization
MODELS = [
    ("stg_sensor_data",      "staging/stg_sensor_data.sql",      "view"),
    ("spoilage_degradation", "marts/spoilage_degradation.sql",   "table"),
    ("spoilage_arbitrage",   "marts/spoilage_arbitrage.sql",     "table"),
]

REF_RE = re.compile(r"\{\{\s*ref\(\s*['\"]([^'\"]+)['\"]\s*\)\s*\}\}")
SOURCE_RE = re.compile(r"\{\{\s*source\(\s*['\"][^'\"]+['\"]\s*,\s*['\"]([^'\"]+)['\"]\s*\)\s*\}\}")


def _resolve(sql):
    """Turn dbt's ref()/source() macros into plain SQLite table names."""
    sql = REF_RE.sub(lambda m: m.group(1), sql)
    sql = SOURCE_RE.sub(lambda m: m.group(1), sql)
    return sql.strip().rstrip(";")


def _dbt_installed():
    try:
        subprocess.run(["dbt", "--version"], capture_output=True, timeout=25)
        return True
    except Exception:
        return False


def _run_dbt():
    proc = subprocess.run(
        ["dbt", "run", "--profiles-dir", "."],
        cwd=DBT_DIR, capture_output=True, text=True, timeout=300,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    clean = re.sub(r"\x1b\[[0-9;]*m", "", output)
    tail = [ln for ln in clean.splitlines() if ln.strip()][-14:]
    return proc.returncode == 0, tail


def _run_direct(db_path):
    conn = sqlite3.connect(db_path)
    lines = []
    try:
        for name, rel_path, materialization in MODELS:
            with open(os.path.join(DBT_DIR, "models", rel_path)) as fh:
                body = _resolve(fh.read())

            # SQLite refuses DROP VIEW on a table and vice versa, and a
            # model's materialization can change between runs, so check what
            # is actually there before dropping it.
            existing = conn.execute(
                "SELECT type FROM sqlite_master WHERE name = ?", (name,)
            ).fetchone()
            if existing:
                conn.execute(f"DROP {existing[0].upper()} {name}")

            keyword = "VIEW" if materialization == "view" else "TABLE"
            conn.execute(f"CREATE {keyword} {name} AS {body}")
            conn.commit()

            rows = conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            lines.append(f"OK  {materialization:<5} {name:<22} {rows} rows")
        return True, lines
    except Exception as exc:
        lines.append(f"ERROR {exc}")
        return False, lines
    finally:
        conn.close()


def run_transforms(db_path):
    """Build all three models. Returns a result dict for the UI."""
    started = time.time()

    if _dbt_installed():
        engine = "dbt"
        ok, output = _run_dbt()
        if not ok:  # dbt present but failed - fall back so the demo survives
            engine = "direct (dbt run failed)"
            ok, output = _run_direct(db_path)
    else:
        engine = "direct"
        ok, output = _run_direct(db_path)

    counts = {}
    conn = sqlite3.connect(db_path)
    try:
        for name, _, _ in MODELS:
            try:
                counts[name] = conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            except Exception:
                counts[name] = 0
    finally:
        conn.close()

    return {
        "ok": ok,
        "engine": engine,
        "seconds": round(time.time() - started, 2),
        "output": output,
        "counts": counts,
    }
