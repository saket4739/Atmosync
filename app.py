"""
AtmoSync Control Deck.

One command runs the whole project:

    pip install flask
    python app.py

Then open http://localhost:5000 and drive everything from the browser -
start the sensor stream, build the dbt models, inspect the fleet, read the
reroute recommendations. No Docker and no extra terminals required, though
both the real Kafka broker and the real dbt CLI are used automatically when
they happen to be available.
"""

import os
import sqlite3

from flask import Flask, jsonify, render_template, request

from config.settings import DATABASE_NAME
from database.setup import ensure_database
from pipeline.runner import PipelineRunner
from simulator.sensor_simulator import PROFILES
from transform.runner import run_transforms

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, DATABASE_NAME)

app = Flask(__name__)
runner = PipelineRunner(DB_PATH)

IDEAL_TEMP_LOW = 4.0
IDEAL_TEMP_HIGH = 7.0


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def relation_exists(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = ?", (name,)
    ).fetchone() is not None


def models_built(conn):
    return relation_exists(conn, "spoilage_degradation") and relation_exists(conn, "spoilage_arbitrage")


# --------------------------------------------------------------------------
# Page
# --------------------------------------------------------------------------

@app.route("/")
def index():
    return render_template("index.html")


# --------------------------------------------------------------------------
# Pipeline control
# --------------------------------------------------------------------------

@app.post("/api/pipeline/start")
def pipeline_start():
    interval = float((request.json or {}).get("interval", 1.0))
    return jsonify({"ok": True, "status": runner.start(interval)})


@app.post("/api/pipeline/stop")
def pipeline_stop():
    return jsonify({"ok": True, "status": runner.stop()})


@app.post("/api/pipeline/reset")
def pipeline_reset():
    runner.clear_readings()
    ensure_database(DB_PATH)
    return jsonify({"ok": True, "status": runner.status()})


@app.post("/api/transform/run")
def transform_run():
    runner.log("dbt", "Building models: stg_sensor_data, spoilage_degradation, spoilage_arbitrage.", "info")
    result = run_transforms(DB_PATH)
    runner.log(
        "dbt",
        (f"Models built via {result['engine']} in {result['seconds']}s - "
         f"{result['counts'].get('spoilage_degradation', 0)} degradation rows, "
         f"{result['counts'].get('spoilage_arbitrage', 0)} arbitrage rows.")
        if result["ok"] else "Model build failed. See the console output.",
        "good" if result["ok"] else "bad",
    )
    return jsonify(result)


@app.get("/api/status")
def status():
    conn = get_conn()
    try:
        readings = conn.execute("SELECT COUNT(*) c FROM sensor_data").fetchone()["c"]
        latest = conn.execute("SELECT MAX(timestamp) t FROM sensor_data").fetchone()["t"]
        built = models_built(conn)
        modelled = conn.execute("SELECT COUNT(*) c FROM spoilage_degradation").fetchone()["c"] if built else 0
    finally:
        conn.close()

    return jsonify({
        "ok": True,
        "pipeline": runner.status(),
        "warehouse": {
            "readings": readings,
            "latest_reading_at": latest,
            "models_built": built,
            "modelled_rows": modelled,
            # Readings that have arrived since the models were last built.
            "stale_readings": max(0, readings - modelled) if built else readings,
        },
        "events": runner.events(),
    })


# --------------------------------------------------------------------------
# Analytics
# --------------------------------------------------------------------------

@app.get("/api/fleet")
def fleet():
    """Latest reading, quality state and temperature trace for each container."""
    conn = get_conn()
    try:
        rows = conn.execute("""
            SELECT s.*
            FROM sensor_data s
            JOIN (SELECT container_id, MAX(id) AS max_id
                  FROM sensor_data GROUP BY container_id) latest
              ON s.id = latest.max_id
            ORDER BY s.container_id
        """).fetchall()
        containers = [dict(r) for r in rows]

        for c in containers:
            profile = PROFILES.get(c["container_id"], {})
            c["profile"] = profile.get("label", "Unknown")
            c["readings"] = conn.execute(
                "SELECT COUNT(*) c FROM sensor_data WHERE container_id = ?",
                (c["container_id"],),
            ).fetchone()["c"]
            trace = conn.execute("""
                SELECT temperature FROM sensor_data
                WHERE container_id = ? ORDER BY id DESC LIMIT 40
            """, (c["container_id"],)).fetchall()
            c["temp_trace"] = [t["temperature"] for t in reversed(trace)]

        if models_built(conn):
            decay = conn.execute("""
                SELECT d.*
                FROM spoilage_degradation d
                JOIN (SELECT container_id, MAX(reading_seq) AS max_seq
                      FROM spoilage_degradation GROUP BY container_id) latest
                  ON d.container_id = latest.container_id
                 AND d.reading_seq = latest.max_seq
            """).fetchall()
            by_id = {d["container_id"]: dict(d) for d in decay}
            for c in containers:
                d = by_id.get(c["container_id"])
                if d:
                    c["quality_remaining_pct"] = d["quality_remaining_pct"]
                    c["quality_tier"] = d["quality_tier"]
                    c["cumulative_decay_pct"] = d["cumulative_decay_pct"]
                    c["decay_pct_this_reading"] = d["decay_pct_this_reading"]

        return jsonify({
            "ok": True,
            "containers": containers,
            "models_built": models_built(conn),
            "ideal_band": [IDEAL_TEMP_LOW, IDEAL_TEMP_HIGH],
        })
    finally:
        conn.close()


@app.get("/api/history/<container_id>")
def history(container_id):
    conn = get_conn()
    try:
        if not relation_exists(conn, "spoilage_degradation"):
            return jsonify({"ok": True, "points": []})
        rows = conn.execute("""
            SELECT reading_seq, quality_remaining_pct, decay_pct_this_reading,
                   temperature_c, humidity_pct, vibration_level,
                   door_status, event_timestamp
            FROM spoilage_degradation
            WHERE container_id = ?
            ORDER BY reading_seq
        """, (container_id,)).fetchall()
        return jsonify({
            "ok": True,
            "container_id": container_id,
            "points": [dict(r) for r in rows],
            "ideal_band": [IDEAL_TEMP_LOW, IDEAL_TEMP_HIGH],
        })
    finally:
        conn.close()


@app.get("/api/arbitrage")
def arbitrage():
    """Every container-market pair, plus the headline recommendation."""
    conn = get_conn()
    try:
        if not relation_exists(conn, "spoilage_arbitrage"):
            return jsonify({"ok": True, "rows": [], "markets": [], "best": None})

        rows = [dict(r) for r in conn.execute("""
            SELECT * FROM spoilage_arbitrage
            ORDER BY reroute_recommended DESC, net_arbitrage_value_per_kg DESC
        """).fetchall()]

        markets = [dict(m) for m in conn.execute(
            "SELECT market_id, market_name, latitude, longitude FROM markets ORDER BY market_id"
        ).fetchall()]

        prices = {p["market_id"]: p["price_per_kg"] for p in conn.execute(
            "SELECT market_id, price_per_kg FROM commodity_prices WHERE commodity = 'AVOCADO'"
        ).fetchall()}
        for m in markets:
            m["price_per_kg"] = prices.get(m["market_id"])

        best = next((r for r in rows if r["reroute_recommended"] == 1), None)
        flagged = [r for r in rows if r["reroute_recommended"] == 1]
        # One call per container - the best market for it, not every option.
        by_container = {}
        for r in flagged:
            if r["container_id"] not in by_container:
                by_container[r["container_id"]] = r

        return jsonify({
            "ok": True,
            "rows": rows,
            "markets": markets,
            "best": best,
            "calls": list(by_container.values()),
        })
    finally:
        conn.close()


@app.get("/api/overview")
def overview():
    """Headline numbers for the top of the deck."""
    conn = get_conn()
    try:
        readings = conn.execute("SELECT COUNT(*) c FROM sensor_data").fetchone()["c"]
        containers = conn.execute("SELECT COUNT(DISTINCT container_id) c FROM sensor_data").fetchone()["c"]

        tiers = {"GOOD": 0, "DEGRADING": 0, "CRITICAL": 0}
        avg_quality = None
        value_at_risk = None

        if models_built(conn):
            latest = conn.execute("""
                SELECT d.quality_tier, d.quality_remaining_pct
                FROM spoilage_degradation d
                JOIN (SELECT container_id, MAX(reading_seq) AS max_seq
                      FROM spoilage_degradation GROUP BY container_id) l
                  ON d.container_id = l.container_id AND d.reading_seq = l.max_seq
            """).fetchall()
            for row in latest:
                tiers[row["quality_tier"]] = tiers.get(row["quality_tier"], 0) + 1
            if latest:
                avg_quality = round(sum(r["quality_remaining_pct"] for r in latest) / len(latest), 1)

            captured = conn.execute("""
                SELECT SUM(best) v FROM (
                    SELECT MAX(net_arbitrage_value_per_kg) best
                    FROM spoilage_arbitrage
                    WHERE reroute_recommended = 1
                    GROUP BY container_id)
            """).fetchone()["v"]
            value_at_risk = round(captured or 0, 2)

        return jsonify({
            "ok": True,
            "readings": readings,
            "containers": containers,
            "tiers": tiers,
            "avg_quality": avg_quality,
            "recoverable_per_kg": value_at_risk,
            "models_built": models_built(conn),
        })
    finally:
        conn.close()


if __name__ == "__main__":
    info = ensure_database(DB_PATH)
    runner.log("pipeline", f"Warehouse ready - {info['readings']} readings on file.", "info")
    print("\n  AtmoSync Control Deck")
    print(f"  Database : {DB_PATH}")
    print(f"  Readings : {info['readings']}")
    print("  Open     : http://localhost:5000\n")
    app.run(debug=False, port=5000, threaded=True)
