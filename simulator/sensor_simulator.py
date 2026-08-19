"""
AtmoSync sensor simulator.

Stands in for the reefer telemetry units bolted inside each container.

Rather than emitting uniform random noise, each container follows a
behaviour profile with a temperature random-walk around its own baseline.
That matters: a fleet of uniformly random containers never actually spoils,
so the degradation model downstream has nothing to detect. These profiles
produce a realistic spread - most containers hold their cold chain, one
loses its compressor, one keeps having its doors opened.

Usable two ways:
  * SensorFleet.reading()  - called in-process by pipeline/runner.py
  * python -m simulator.sensor_simulator  - the standalone Kafka producer
"""

import json
import random
import time
from datetime import datetime, timedelta

# container_id -> behaviour profile
#   base_temp      : the temperature its compressor is holding at
#   drift_per_hr   : cooling degradation, degrees gained per simulated hour
#   jitter         : how noisy the sensor is
#   humidity_base  : ambient humidity in the box
#   vibration_base : road/sea roughness on its route
#   door_open_pct  : chance any given reading catches the doors open
PROFILES = {
    "CONT-101": dict(label="Nominal",           base_temp=5.0, drift_per_hr=0.0, jitter=0.35, humidity_base=68, vibration_base=1.2, door_open_pct=0.03),
    "CONT-102": dict(label="Nominal, warm end", base_temp=6.6, drift_per_hr=0.0, jitter=0.45, humidity_base=74, vibration_base=1.6, door_open_pct=0.04),
    "CONT-103": dict(label="Door cycling",      base_temp=6.3, drift_per_hr=0.00, jitter=0.40, humidity_base=82, vibration_base=1.4, door_open_pct=0.34),
    "CONT-104": dict(label="Compressor fault",  base_temp=5.0, drift_per_hr=1.40, jitter=0.50, humidity_base=76, vibration_base=1.5, door_open_pct=0.05),
    "CONT-105": dict(label="Cooling drift",     base_temp=6.0, drift_per_hr=0.25, jitter=0.60, humidity_base=71, vibration_base=4.4, door_open_pct=0.06),
}

CONTAINERS = list(PROFILES.keys())

# Mumbai region - matches the market coordinates seeded in database/setup.py
ROUTE_ORIGIN = (18.94, 72.84)
ROUTE_TARGET = (19.08, 73.00)


class SensorFleet:
    """Holds per-container state so temperature walks instead of teleporting."""

    def __init__(self, minutes_per_reading=20.0):
        # Each reading advances a simulated voyage clock by this many minutes,
        # and that simulated time is what goes in the timestamp field.
        #
        # This decouples demo speed from cargo physics. The degradation model
        # downstream charges decay per hour of elapsed time, so if readings
        # carried wall-clock timestamps, streaming at 7 readings a second
        # would mean the cargo aged one second per reading and nothing would
        # ever spoil. Streaming faster should show you more of the voyage,
        # not change what happens during it.
        self.minutes_per_reading = minutes_per_reading
        self.clock = datetime.now()
        self.state = {}
        for cid, p in PROFILES.items():
            self.state[cid] = {
                "temp": p["base_temp"] + random.uniform(-0.3, 0.3),
                "seq": 0,
                "lat": ROUTE_ORIGIN[0] + random.uniform(-0.02, 0.02),
                "lon": ROUTE_ORIGIN[1] + random.uniform(-0.02, 0.02),
            }
        self._cursor = 0

    def reading(self, container_id=None):
        """Produce one sensor event. Round-robins the fleet if no id given."""
        if container_id is None:
            # Advance the voyage clock once per full sweep of the fleet, so
            # all five containers share a coherent timeline.
            if self._cursor % len(CONTAINERS) == 0:
                self.clock += timedelta(minutes=self.minutes_per_reading)
            container_id = CONTAINERS[self._cursor % len(CONTAINERS)]
            self._cursor += 1

        p = PROFILES[container_id]
        s = self.state[container_id]
        s["seq"] += 1

        hours = self.minutes_per_reading / 60.0

        # Cooling loss accumulates; healthy units pull back toward baseline.
        drift = p["drift_per_hr"] * hours
        pull_back = (p["base_temp"] - s["temp"]) * 0.25 if p["drift_per_hr"] == 0 else 0.0
        s["temp"] += drift + pull_back + random.gauss(0, p["jitter"])

        door = "OPEN" if random.random() < p["door_open_pct"] else "CLOSED"
        if door == "OPEN":
            s["temp"] += random.uniform(0.8, 2.2)   # warm air in

        s["temp"] = max(0.5, min(14.5, s["temp"]))

        humidity = min(99.0, max(35.0, p["humidity_base"] + random.gauss(0, 4)
                                 + (7 if door == "OPEN" else 0)))
        vibration = max(0.0, min(9.9, random.gauss(p["vibration_base"], 0.8)))
        battery = max(35, 100 - int(s["seq"] * 0.35))

        # Creep along the route toward the primary market.
        s["lat"] += (ROUTE_TARGET[0] - s["lat"]) * 0.04 + random.gauss(0, 0.002)
        s["lon"] += (ROUTE_TARGET[1] - s["lon"]) * 0.04 + random.gauss(0, 0.002)

        temperature = round(s["temp"], 2)

        return {
            "container_id": container_id,
            "temperature": temperature,
            "humidity": round(humidity, 2),
            "vibration": round(vibration, 2),
            "battery": battery,
            "latitude": round(s["lat"], 6),
            "longitude": round(s["lon"], 6),
            "door_status": door,
            # Coarse on-device flag. The real quality model lives in dbt -
            # this is only what a cheap sensor unit could decide by itself.
            "spoilage_risk": "HIGH" if temperature > 8 else "LOW",
            "timestamp": self.clock.isoformat(),
        }


def main():
    """Standalone Kafka producer - the original terminal entry point."""
    from kafka import KafkaProducer
    from config.settings import KAFKA_BOOTSTRAP_SERVER, KAFKA_TOPIC, SIMULATOR_DELAY

    producer = KafkaProducer(
        bootstrap_servers=KAFKA_BOOTSTRAP_SERVER,
        value_serializer=lambda v: json.dumps(v).encode("utf-8"),
    )
    fleet = SensorFleet()
    print("AtmoSync sensor simulator started. Ctrl-C to stop.\n")

    while True:
        data = fleet.reading()
        producer.send(KAFKA_TOPIC, value=data)
        producer.flush()
        print(data)
        time.sleep(SIMULATOR_DELAY)


if __name__ == "__main__":
    main()
