#!/usr/bin/env bash
set -e

echo "CloudLedger: waiting for database..."
python - <<'PY'
import os, time
from sqlalchemy import create_engine, text

url = os.getenv("DATABASE_URL")
if not url:
    raise SystemExit("DATABASE_URL is not set")

for i in range(60):
    try:
        eng = create_engine(url)
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        print("DB is ready")
        break
    except Exception as e:
        time.sleep(1)
else:
    raise SystemExit("DB is not reachable after timeout")
PY

export FLASK_APP=app.py

echo "Applying migrations..."
flask db upgrade

echo "Starting app (gunicorn)..."
exec gunicorn -b 0.0.0.0:5000 --workers 2 --threads 4 --timeout 60 app:app
