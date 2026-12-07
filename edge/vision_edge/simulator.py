"""Simulate a warehouse day of booth events against the central API.

    python -m vision_edge.simulator --api http://localhost:8000 --tokens demo_tokens.json --trucks 60

Each truck: entry barrier -> ramp arrival -> gate opens -> pallets scanned ->
gate closes -> ramp departure -> exit barrier. Plates are produced by the noisy
OCR model + voting, so a few plates are mis-read just like in production.
The scenario also injects the anomalies the backend should flag: gates opened
with no trailer (heat loss), exits with no matching entry ("ghost exits") and
trucks that never leave.
"""

from __future__ import annotations

import argparse
import json
import random
from datetime import datetime, timedelta, timezone

from .client import ApiClient
from .outbox import Outbox, TransientError
from .synthetic import random_plate, simulate_passage
from .voting import vote


def read_plate(true_plate: str, rng: random.Random) -> str:
    return vote(simulate_passage(true_plate, rng)).plate or true_plate


def build_day(gates: list[str], barriers: dict[str, str], trucks: int, seed: int, end: datetime) -> list[dict]:
    rng = random.Random(seed)
    start = end - timedelta(hours=24)
    events: list[dict] = []

    def ev(kind: str, gate: str, ts: datetime, **kw) -> None:
        events.append({"kind": kind, "gate": gate, "ts": ts.isoformat(), **kw})

    busy_until = {g: start for g in gates}
    arrivals = sorted(start + timedelta(minutes=rng.uniform(0, 22 * 60)) for _ in range(trucks))
    for arrive in arrivals:
        tractor, trailer = random_plate(rng), random_plate(rng)
        ev("BARRIER_IN", barriers["IN"], arrive, plate=read_plate(tractor, rng), trailer_plate=read_plate(trailer, rng),
           vehicle_type="truck")
        gate = min(gates, key=lambda g: busy_until[g])
        at_ramp = max(arrive + timedelta(minutes=rng.uniform(5, 90)), busy_until[gate] + timedelta(minutes=3))
        if at_ramp > end - timedelta(minutes=30):
            continue  # still waiting on the yard at the end of the day
        ev("RAMP_ARRIVAL", gate, at_ramp, trailer_plate=read_plate(trailer, rng))
        opened = at_ramp + timedelta(minutes=rng.uniform(1, 6))
        ev("GATE_OPEN", gate, opened)
        duration = timedelta(minutes=rng.uniform(20, 75))
        direction = "IN" if rng.random() < 0.6 else "OUT"
        n_pallets = rng.randint(8, 33)
        for k in range(n_pallets):
            ts = opened + duration * (k + 1) / (n_pallets + 1)
            ev("PALLET", gate, ts, direction=direction, code=f"PAL{rng.randrange(10**9):09d}")
        closed = opened + duration
        ev("GATE_CLOSED", gate, closed)
        departed = closed + timedelta(minutes=rng.uniform(1, 12))
        ev("RAMP_DEPARTURE", gate, departed, trailer_plate=read_plate(trailer, rng))
        busy_until[gate] = departed
        if rng.random() < 0.93:  # some trucks stay on the yard past the window
            ev("BARRIER_OUT", barriers["OUT"], departed + timedelta(minutes=rng.uniform(3, 25)),
               plate=read_plate(tractor, rng), trailer_plate=read_plate(trailer, rng), vehicle_type="truck")

    # Anomalies
    for _ in range(max(2, trucks // 6)):  # gate opened with nothing at the ramp
        gate = rng.choice(gates)
        t = start + timedelta(minutes=rng.uniform(0, 23 * 60))
        if all(not (e["gate"] == gate and abs(datetime.fromisoformat(e["ts"]) - t) < timedelta(hours=2)) for e in events):
            ev("GATE_OPEN", gate, t)
            ev("GATE_CLOSED", gate, t + timedelta(minutes=rng.uniform(2, 25)))
    for _ in range(max(1, trucks // 20)):  # left without a recorded entry
        ev("BARRIER_OUT", barriers["OUT"], start + timedelta(minutes=rng.uniform(0, 23 * 60)),
           plate=random_plate(rng), vehicle_type="truck")
    old = end - timedelta(hours=rng.uniform(26, 40))  # never left
    ev("BARRIER_IN", barriers["IN"], old, plate=random_plate(rng), trailer_plate=random_plate(rng), vehicle_type="truck")

    for _ in range(trucks // 3):  # cars: staff and visitors
        t = start + timedelta(minutes=rng.uniform(0, 20 * 60))
        plate = random_plate(rng)
        ev("BARRIER_IN", barriers["IN"], t, plate=plate, vehicle_type="car")
        ev("BARRIER_OUT", barriers["OUT"], t + timedelta(minutes=rng.uniform(10, 240)), plate=plate, vehicle_type="car")

    return sorted((e for e in events if datetime.fromisoformat(e["ts"]) <= end), key=lambda e: e["ts"])


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--api", default="http://localhost:8000")
    p.add_argument("--tokens", default="demo_tokens.json", help="gate -> stand token map from `manage.py seed_demo`")
    p.add_argument("--trucks", type=int, default=60)
    p.add_argument("--seed", type=int, default=42)
    args = p.parse_args()

    with open(args.tokens) as fh:
        config = json.load(fh)
    gate_tokens: dict[str, str] = config["gates"]
    barriers = config["barriers"]
    gates = [g for g in gate_tokens if g not in barriers.values()]
    events = build_day(gates, barriers, args.trucks, args.seed, datetime.now(timezone.utc))

    outboxes = {token: Outbox() for token in set(gate_tokens.values())}
    clients = {token: ApiClient(args.api, token) for token in outboxes}
    sent = parked = 0
    for e in events:  # replay in time order, each booth through its own outbox
        token = gate_tokens[e["gate"]]
        outboxes[token].enqueue(e)
        stats = outboxes[token].drain(clients[token].send_event)
        sent, parked = sent + stats.sent, parked + stats.parked
        if stats.retried and not stats.sent:
            raise TransientError("API unreachable - is the backend running?")
    print(f"sent {sent} events, parked {parked}")


if __name__ == "__main__":
    main()
