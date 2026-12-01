"""Fake temperature sensor: sends one reading to the API every `interval` seconds."""

import argparse
import os
import time
from datetime import UTC, datetime

import httpx

API_URL = os.environ.get("API_URL", "http://localhost:8000")


def make_reading(
    sensor_id: str, room: int, position: str, temp: float
) -> dict[str, object]:
    return {
        "sensor_id": sensor_id,
        "type_of_sensor": "temperature",
        "room_number": room,
        "sensor_position": position,
        "sensor_time": datetime.now(UTC).isoformat(),
        "temperature": temp,
    }


def run(
    sensor_id: str,
    room: int,
    position: str,
    temp: float,
    interval: float,
    count: int,
) -> None:
    for i in range(count):
        reading = make_reading(sensor_id, room, position, temp)
        try:
            response = httpx.post(
                f"{API_URL}/api/v1/readings", json=reading, timeout=10
            )
            print(response.status_code, response.text)
        except httpx.HTTPError as e:
            print(f"send failed: {e!r}")
        if i < count - 1:
            time.sleep(interval)


def main() -> None:
    parser = argparse.ArgumentParser(description="Fake temperature sensor")
    parser.add_argument("--sensor-id", default="S-01-A")
    parser.add_argument("--room", type=int, default=1)
    parser.add_argument("--position", default="near door")
    parser.add_argument("--temp", type=float, default=5.2)
    parser.add_argument("--interval", type=float, default=60)
    parser.add_argument("--count", type=int, default=10)
    args = parser.parse_args()

    run(
        sensor_id=args.sensor_id,
        room=args.room,
        position=args.position,
        temp=args.temp,
        interval=args.interval,
        count=args.count,
    )


if __name__ == "__main__":
    main()
