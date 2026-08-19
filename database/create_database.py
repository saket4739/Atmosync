"""
Legacy entry point, kept so existing instructions still work.
Schema creation now lives in database/setup.py and runs automatically
when app.py boots.
"""
from config.settings import DATABASE_NAME
from database.setup import ensure_database

if __name__ == "__main__":
    info = ensure_database(DATABASE_NAME)
    print(f"Database ready — {info['readings']} readings on file.")
