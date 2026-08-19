# AtmoSync — Micro-Climate Arbitrage Analytics

AtmoSync is a real-time analytics pipeline for cold chain logistics. It
streams IoT telemetry out of refrigerated shipping containers, models how
fast the cargo inside is actually degrading, and compares that against
prices at every reachable market — to answer one question:

> Should this container still go where it is currently going?

---

## Running it

```bash
pip install flask
python app.py
```

Open **http://localhost:5000**. Everything else is driven from the browser:

| Control | What it does |
|---|---|
| **Start stream** | Spins up the producer and consumer threads and begins ingesting sensor readings |
| **Build models** | Runs the three dbt models over whatever has landed so far |
| **Clear data** | Empties the warehouse and starts a fresh voyage |
| **Rate** | How fast readings are generated — affects demo speed, not cargo physics |

The database, schema and reference data are created automatically on first
boot. There is no setup step.

### Optional: the full infrastructure

The app uses real Kafka and the real dbt CLI whenever they are available,
and falls back transparently when they are not. Nothing needs configuring
either way — the interface reports which path it took.

```bash
docker compose up -d zookeeper kafka   # transport becomes KAFKA instead of DIRECT
pip install -r requirements.txt        # includes dbt-core + dbt-sqlite
```

| Component | Present | Absent |
|---|---|---|
| Kafka broker | Events published to the `sensor-data` topic and consumed back off it | Events pass through an in-process queue |
| dbt CLI | `dbt run --profiles-dir .` | The same `.sql` model files are read from disk and executed directly |

Validation and persistence are identical on both paths — only the transport
is swapped. The dbt fallback reads the same model files rather than keeping
a second copy of the SQL, so the two paths cannot drift apart.

The original terminal entry points still work if you prefer them:

```bash
python -m streaming.consumer          # terminal 1
python -m simulator.sensor_simulator  # terminal 2
cd dbt_atmosync && dbt run --profiles-dir .
```

---

## Pipeline

```
simulator/         Kafka topic        streaming/            SQLite
(mock reefer  ->   'sensor-data'  ->  consumer.py      ->   atmosync.db
 telemetry)        or in-process      validate + store       |
                   queue                                     v
                                              dbt_atmosync/ (transform)
                                              - stg_sensor_data
                                              - spoilage_degradation
                                              - spoilage_arbitrage
                                                              |
                                                              v
                                                     Control Deck (Flask)
                                                 or Superset dashboard
```

---

## The models

**`stg_sensor_data`** (view) — typing and cleaning. No business logic.

**`spoilage_degradation`** (table) — the quality curve. Avocados hold at
4–7 °C; every hour outside that band costs quality, and the further outside,
the faster it compounds. Humidity above 85% and vibration above 3 add
smaller penalties.

Decay is charged **per hour**, not per reading. A per-reading penalty would
mean a container polled every 30 seconds spoils sixty times faster than an
identical container polled every 30 minutes. Multiplying a per-hour rate by
the real gap between readings makes the curve independent of sampling
frequency. Gaps are capped at 6 hours so a network outage cannot write off a
shipment on a single row.

**`spoilage_arbitrage`** (table) — the decision. For each container's latest
reading, price at every market discounted by quality already lost, because a
half-spoiled shipment cannot capture a premium no matter where it is sent. A
reroute is recommended when the discounted gain clears ₹5/kg and the cargo
is not already `CRITICAL`.

---

## Fleet profiles

The simulator gives each container a behaviour profile rather than uniform
random noise — a fleet of uniformly random containers never actually spoils,
so the degradation model would have nothing to detect.

| Container | Profile | Typical outcome |
|---|---|---|
| CONT-101 | Nominal | Holds `GOOD` |
| CONT-102 | Nominal, warm end of the band | Holds `GOOD` |
| CONT-103 | Doors opened frequently | Slides to `DEGRADING` |
| CONT-104 | Compressor failing | Reaches `CRITICAL` |
| CONT-105 | Slow cooling drift | `DEGRADING`, then `CRITICAL` |

Each reading advances a simulated voyage clock by 20 minutes, so a
three-minute demo covers roughly a day and a half of transit.

---

## Folder structure

| Path | Contents |
|---|---|
| `app.py` | Flask app: control deck UI and JSON API |
| `pipeline/runner.py` | Threaded producer + consumer, transport selection, event log |
| `transform/runner.py` | dbt execution with a direct-SQL fallback |
| `simulator/` | Sensor fleet model and standalone Kafka producer |
| `streaming/` | Standalone Kafka consumer |
| `scripts/validator.py` | Sensor reading validation |
| `database/setup.py` | Idempotent schema creation and reference data |
| `dbt_atmosync/` | dbt project — staging and marts |
| `static/`, `templates/` | Control deck front end |
| `snowflake/` | DDL and migration guide |
| `superset/` | Dashboard setup guide and SQL Lab queries |

---

## Status

- Streaming ingestion, with or without a Kafka broker
- Validation layer rejecting malformed sensor readings
- Local SQLite warehouse, Snowflake-ready
- dbt models: time-based degradation curve and quality-discounted arbitrage
- Control deck with live fleet view, decay curves and reroute matrix
- Snowflake migration documented in `snowflake/MIGRATION.md`, pending account access
- Superset dashboard is an optional alternative front end, guide in `superset/README.md`
