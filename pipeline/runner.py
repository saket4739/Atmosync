"""
In-process pipeline runner.

Runs the producer and the consumer as background threads inside the Flask
process, so the whole pipeline starts from a button in the browser instead
of three terminal windows.

The transport is chosen at start time:

  * KAFKA  - if a broker answers on the configured bootstrap server, events
             are published to the real Kafka topic and read back off it.
  * DIRECT - otherwise events go through an in-process queue.

Both paths run identical validation and identical INSERT code. The transport
is swapped underneath; the ingestion logic is not duplicated. That keeps the
Kafka deployment honest while letting the project demo on a laptop with no
Docker running.
"""

import json
import queue
import sqlite3
import threading
import time
from collections import deque
from datetime import datetime, timezone

from config.settings import KAFKA_BOOTSTRAP_SERVER, KAFKA_TOPIC
from scripts.validator import validate_sensor_data
from simulator.sensor_simulator import SensorFleet

INSERT_SQL = """
INSERT INTO sensor_data (
    container_id, temperature, humidity, vibration, battery,
    latitude, longitude, door_status, spoilage_risk, timestamp
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def _kafka_available(timeout=2.0):
    """Probe for a live broker without blocking the UI for long."""
    try:
        from kafka import KafkaProducer
        probe = KafkaProducer(
            bootstrap_servers=KAFKA_BOOTSTRAP_SERVER,
            value_serializer=lambda v: json.dumps(v).encode("utf-8"),
            api_version_auto_timeout_ms=int(timeout * 1000),
            max_block_ms=int(timeout * 1000),
        )
        probe.close(timeout=1)
        return True
    except Exception:
        return False


class PipelineRunner:
    """Owns the producer thread, the consumer thread and the event log."""

    def __init__(self, db_path, log_size=250):
        self.db_path = db_path
        self.running = False
        self.transport = None
        self.interval = 1.0
        self.produced = 0
        self.ingested = 0
        self.rejected = 0
        self.started_at = None

        self._threads = []
        self._stop = threading.Event()
        self._queue = queue.Queue(maxsize=2000)
        self._log = deque(maxlen=log_size)
        self._lock = threading.Lock()
        self._seq = 0
        self._producer = None
        self._consumer = None
        # The fleet survives stop/start so pausing the stream pauses the
        # voyage rather than restarting it with fresh, healthy cargo.
        self._fleet = None

    # ---------- event log ----------

    def log(self, stage, message, level="info"):
        with self._lock:
            self._seq += 1
            self._log.appendleft({
                "seq": self._seq,
                "at": datetime.now().strftime("%H:%M:%S"),
                "stage": stage,
                "level": level,
                "message": message,
            })

    def events(self, limit=40):
        with self._lock:
            return list(self._log)[:limit]

    def status(self):
        uptime = int(time.time() - self.started_at) if self.started_at else 0
        return {
            "running": self.running,
            "transport": self.transport,
            "interval": self.interval,
            "produced": self.produced,
            "ingested": self.ingested,
            "rejected": self.rejected,
            "uptime_seconds": uptime,
            "queue_depth": self._queue.qsize(),
        }

    # ---------- lifecycle ----------

    def start(self, interval=1.0):
        if self.running:
            return self.status()

        self.interval = max(0.15, float(interval))
        self._stop.clear()
        self.started_at = time.time()

        if _kafka_available():
            self.transport = "KAFKA"
            self.log("pipeline", f"Broker found at {KAFKA_BOOTSTRAP_SERVER}. Streaming through topic '{KAFKA_TOPIC}'.", "good")
        else:
            self.transport = "DIRECT"
            self.log("pipeline", "No Kafka broker reachable. Streaming through the in-process queue instead.", "warn")

        self.running = True
        self._threads = [
            threading.Thread(target=self._produce_loop, name="atmosync-producer", daemon=True),
            threading.Thread(target=self._consume_loop, name="atmosync-consumer", daemon=True),
        ]
        for t in self._threads:
            t.start()

        self.log("pipeline", f"Stream started at {self.interval:.2f}s per reading.", "good")
        return self.status()

    def stop(self):
        if not self.running:
            return self.status()
        self._stop.set()
        self.running = False
        for t in self._threads:
            t.join(timeout=3)
        self._threads = []
        if self._producer:
            try:
                self._producer.close(timeout=2)
            except Exception:
                pass
            self._producer = None
        if self._consumer:
            try:
                self._consumer.close()
            except Exception:
                pass
            self._consumer = None
        self.log("pipeline", f"Stream stopped. {self.ingested} readings stored, {self.rejected} rejected.", "info")
        return self.status()

    # ---------- producer ----------

    def _produce_loop(self):
        if self._fleet is None:
            self._fleet = SensorFleet()
        fleet = self._fleet

        if self.transport == "KAFKA":
            from kafka import KafkaProducer
            self._producer = KafkaProducer(
                bootstrap_servers=KAFKA_BOOTSTRAP_SERVER,
                value_serializer=lambda v: json.dumps(v).encode("utf-8"),
            )

        while not self._stop.is_set():
            reading = fleet.reading()

            # Roughly one in forty units reports garbage, so the validation
            # layer has something real to reject on camera.
            if self.produced and self.produced % 40 == 39:
                reading = dict(reading, temperature=-273.15, door_status="AJAR")

            try:
                if self.transport == "KAFKA":
                    self._producer.send(KAFKA_TOPIC, value=reading)
                else:
                    self._queue.put(reading, timeout=1)
                self.produced += 1
            except Exception as exc:
                self.log("producer", f"Publish failed: {exc}", "bad")

            self._stop.wait(self.interval)

    # ---------- consumer ----------

    def _consume_loop(self):
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")

        source = self._kafka_messages() if self.transport == "KAFKA" else self._queue_messages()

        try:
            for reading in source:
                if reading is None:
                    continue

                if not validate_sensor_data(reading):
                    self.rejected += 1
                    self.log(
                        "validator",
                        f"Rejected {reading.get('container_id')}: "
                        f"temp={reading.get('temperature')}, door={reading.get('door_status')}",
                        "bad",
                    )
                    continue

                conn.execute(INSERT_SQL, (
                    reading["container_id"], reading["temperature"], reading["humidity"],
                    reading["vibration"], reading["battery"], reading["latitude"],
                    reading["longitude"], reading["door_status"], reading["spoilage_risk"],
                    reading["timestamp"],
                ))
                conn.commit()
                self.ingested += 1

                if self.ingested % 5 == 0 or self.ingested < 6:
                    self.log(
                        "consumer",
                        f"{reading['container_id']} stored \u2014 {reading['temperature']}\u00b0C, "
                        f"{reading['humidity']}% RH, doors {reading['door_status'].lower()}",
                        "good",
                    )
        finally:
            conn.close()

    def _queue_messages(self):
        while not self._stop.is_set():
            try:
                yield self._queue.get(timeout=0.5)
            except queue.Empty:
                continue

    def _kafka_messages(self):
        from kafka import KafkaConsumer
        self._consumer = KafkaConsumer(
            KAFKA_TOPIC,
            bootstrap_servers=KAFKA_BOOTSTRAP_SERVER,
            auto_offset_reset="latest",
            consumer_timeout_ms=500,
            value_deserializer=lambda m: json.loads(m.decode("utf-8")),
        )
        while not self._stop.is_set():
            for message in self._consumer:
                if self._stop.is_set():
                    break
                yield message.value

    # ---------- data reset ----------

    def clear_readings(self):
        was_running = self.running
        if was_running:
            self.stop()
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("DELETE FROM sensor_data")
            conn.execute("DELETE FROM sqlite_sequence WHERE name='sensor_data'")
            for table in ("spoilage_arbitrage", "spoilage_degradation"):
                conn.execute(f"DROP TABLE IF EXISTS {table}")
            conn.execute("DROP VIEW IF EXISTS stg_sensor_data")
            conn.commit()
        finally:
            conn.close()
        self.produced = self.ingested = self.rejected = 0
        self._fleet = None
        self.log("pipeline", "All readings and model tables cleared. Fleet reset to a fresh voyage.", "warn")
        return was_running
