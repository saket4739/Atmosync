"""
Idempotent schema creation and reference-data seeding.

Called automatically when app.py boots, so there is no separate setup step
to remember. Safe to run any number of times.

Replaces the older create_database.py + create_market_data.py pair. Those
still work, but create_market_data.py used a plain INSERT, so running it
twice duplicated every price row and silently doubled the arbitrage output.
The UNIQUE constraint below makes that impossible.
"""

import sqlite3

# Mumbai-region markets, matching the route the simulator drives along.
MARKETS = [
    ("MKT-PRIMARY", "Vashi APMC Market",         19.0770, 73.0000),
    ("MKT-SEC-01",  "Kalyan Wholesale Market",   19.2403, 73.1305),
    ("MKT-SEC-02",  "Panvel Agri Hub",           18.9894, 73.1175),
    ("MKT-SEC-03",  "Thane Fresh Produce Market",19.2183, 72.9781),
]

# Avocado price in INR/kg per market. Secondary markets sit at a premium to
# the default destination, which is what creates the arbitrage opportunity.
COMMODITY_PRICES = [
    ("AVOCADO", "MKT-PRIMARY", 210.00),
    ("AVOCADO", "MKT-SEC-01",  245.00),
    ("AVOCADO", "MKT-SEC-02",  232.00),
    ("AVOCADO", "MKT-SEC-03",  198.00),
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS sensor_data (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    container_id  TEXT,
    temperature   REAL,
    humidity      REAL,
    vibration     REAL,
    battery       INTEGER,
    latitude      REAL,
    longitude     REAL,
    door_status   TEXT,
    spoilage_risk TEXT,
    timestamp     TEXT
);

CREATE INDEX IF NOT EXISTS idx_sensor_container ON sensor_data(container_id, id);

CREATE TABLE IF NOT EXISTS markets (
    market_id   TEXT PRIMARY KEY,
    market_name TEXT,
    latitude    REAL,
    longitude   REAL
);

CREATE TABLE IF NOT EXISTS commodity_prices (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    commodity    TEXT,
    market_id    TEXT,
    price_per_kg REAL,
    updated_at   TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (commodity, market_id),
    FOREIGN KEY (market_id) REFERENCES markets(market_id)
);
"""


def _dedupe_prices(conn):
    """Collapse duplicate price rows left behind by the old seed script."""
    dupes = conn.execute(
        "SELECT COUNT(*) - COUNT(DISTINCT commodity || market_id) FROM commodity_prices"
    ).fetchone()[0]
    if not dupes:
        return 0
    conn.execute(
        """DELETE FROM commodity_prices
           WHERE id NOT IN (SELECT MAX(id) FROM commodity_prices
                            GROUP BY commodity, market_id)"""
    )
    return dupes


def _migrate_prices(conn):
    """
    Databases created before the UNIQUE constraint existed keep their old
    shape, because CREATE TABLE IF NOT EXISTS never alters a live table.
    Rebuild those in place so re-seeding can't duplicate rows again.
    """
    ddl = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='commodity_prices'"
    ).fetchone()
    if not ddl or "UNIQUE" in ddl[0].upper():
        return False

    conn.executescript("""
        ALTER TABLE commodity_prices RENAME TO commodity_prices_legacy;

        CREATE TABLE commodity_prices (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            commodity    TEXT,
            market_id    TEXT,
            price_per_kg REAL,
            updated_at   TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (commodity, market_id),
            FOREIGN KEY (market_id) REFERENCES markets(market_id)
        );

        INSERT INTO commodity_prices (commodity, market_id, price_per_kg, updated_at)
        SELECT commodity, market_id, price_per_kg, MAX(updated_at)
        FROM commodity_prices_legacy
        GROUP BY commodity, market_id;

        DROP TABLE commodity_prices_legacy;
    """)
    return True


def ensure_database(db_path):
    """Create tables if missing, seed reference data, repair legacy duplicates."""
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(SCHEMA)
        migrated = _migrate_prices(conn)
        removed = _dedupe_prices(conn)

        conn.executemany(
            """INSERT OR REPLACE INTO markets (market_id, market_name, latitude, longitude)
               VALUES (?, ?, ?, ?)""",
            MARKETS,
        )
        conn.executemany(
            """INSERT INTO commodity_prices (commodity, market_id, price_per_kg)
               VALUES (?, ?, ?)
               ON CONFLICT (commodity, market_id)
               DO UPDATE SET price_per_kg = excluded.price_per_kg,
                             updated_at   = CURRENT_TIMESTAMP""",
            COMMODITY_PRICES,
        )
        conn.commit()

        readings = conn.execute("SELECT COUNT(*) FROM sensor_data").fetchone()[0]
        return {
            "markets": len(MARKETS),
            "prices": len(COMMODITY_PRICES),
            "readings": readings,
            "duplicates_removed": removed,
            "schema_migrated": migrated,
        }
    finally:
        conn.close()


if __name__ == "__main__":
    from config.settings import DATABASE_NAME
    print(ensure_database(DATABASE_NAME))
