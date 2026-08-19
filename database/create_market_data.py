"""
Legacy entry point, kept so existing instructions still work.

The seeding logic now lives in database/setup.py, which is idempotent and
enforces a UNIQUE constraint on (commodity, market_id). The original version
of this script used a plain INSERT, so running it twice duplicated every
price row and silently doubled the arbitrage output.
"""
from config.settings import DATABASE_NAME
from database.setup import ensure_database

if __name__ == "__main__":
    info = ensure_database(DATABASE_NAME)
    print(f"Seeded {info['markets']} markets and {info['prices']} commodity prices.")
    if info["duplicates_removed"]:
        print(f"Removed {info['duplicates_removed']} duplicate price rows left by the old script.")
