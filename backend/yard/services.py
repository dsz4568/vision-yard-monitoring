"""Event ingestion: turns raw booth events into visits, loading sessions and door openings.

Booths only report what their cameras see. Correlation happens here, so the
edge stays simple and the rules can change without redeploying 15 booths.
Plates are matched fuzzily (edit distance <= 1) because one OCR slip must not
split a visit in two.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from django.db import IntegrityError, transaction
from django.utils.dateparse import parse_datetime

from .models import Event, Gate, GateOpening, LoadingSession, Pallet, Stand, Visit


class EventRejected(ValueError):
    pass


def levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def plate_match(a: str, b: str) -> bool:
    return bool(a and b) and levenshtein(a, b) <= 1


@dataclass
class IngestResult:
    event: Event
    duplicate: bool


def _parse(data: dict, stand: Stand) -> dict:
    kind = data.get("kind")
    if kind not in Event.Kind.values:
        raise EventRejected(f"unknown kind {kind!r}")
    ts = parse_datetime(str(data.get("ts", "")))
    if ts is None or ts.tzinfo is None:
        raise EventRejected("ts must be an ISO-8601 timestamp with timezone")
    try:
        gate = Gate.objects.get(warehouse=stand.warehouse, name=data.get("gate"))
    except Gate.DoesNotExist:
        raise EventRejected(f"unknown gate {data.get('gate')!r}") from None
    if gate.stand_id != stand.id:
        raise EventRejected(f"gate {gate.name!r} is not served by this stand")
    if not data.get("event_uid"):
        raise EventRejected("event_uid is required")
    return {"kind": kind, "ts": ts, "gate": gate}


def ingest(stand: Stand, data: dict) -> IngestResult:
    p = _parse(data, stand)
    payload = {k: v for k, v in data.items() if k not in {"event_uid", "kind", "ts", "gate", "plate", "trailer_plate"}}
    try:
        with transaction.atomic():
            event = Event.objects.create(
                event_uid=data["event_uid"],
                stand=stand,
                gate=p["gate"],
                kind=p["kind"],
                ts=p["ts"],
                plate=(data.get("plate") or "")[:16],
                trailer_plate=(data.get("trailer_plate") or "")[:16],
                payload=payload,
            )
            HANDLERS[event.kind](event)
    except IntegrityError:
        # Retried delivery from the edge outbox: already processed.
        return IngestResult(Event.objects.get(event_uid=data["event_uid"]), duplicate=True)
    return IngestResult(event, duplicate=False)


# --- handlers -----------------------------------------------------------------


def _open_visit(warehouse, plate: str) -> Visit | None:
    candidates = Visit.objects.filter(warehouse=warehouse, status=Visit.Status.ON_YARD).order_by("-entered_at")
    return next((v for v in candidates if plate_match(v.plate, plate)), None)


def _on_barrier_in(e: Event) -> None:
    Visit.objects.create(
        warehouse=e.gate.warehouse,
        plate=e.plate,
        trailer_in=e.trailer_plate,
        vehicle_type=e.payload.get("vehicle_type", "truck"),
        entered_at=e.ts,
    )


def _on_barrier_out(e: Event) -> None:
    visit = _open_visit(e.gate.warehouse, e.plate)
    if visit is None:
        Visit.objects.create(
            warehouse=e.gate.warehouse,
            plate=e.plate,
            trailer_out=e.trailer_plate,
            vehicle_type=e.payload.get("vehicle_type", "truck"),
            left_at=e.ts,
            status=Visit.Status.GHOST_EXIT,
        )
        return
    visit.left_at, visit.trailer_out, visit.status = e.ts, e.trailer_plate, Visit.Status.LEFT
    visit.save(update_fields=["left_at", "trailer_out", "status"])


def _open_session(gate: Gate) -> LoadingSession | None:
    return LoadingSession.objects.filter(gate=gate, is_open=True).order_by("-arrived_at").first()


def _on_ramp_arrival(e: Event) -> None:
    previous = _open_session(e.gate)
    if previous:  # departure was missed; a new trailer means the old one is gone
        previous.is_open = False
        previous.save(update_fields=["is_open"])
    # Booths deliver independently (and replay outboxes after outages), so the exit
    # barrier event may already be in. Match on the time window, not on current status.
    visits = Visit.objects.filter(warehouse=e.gate.warehouse, entered_at__lte=e.ts).exclude(left_at__lt=e.ts)
    visit = next(
        (v for v in visits.order_by("-entered_at") if plate_match(v.trailer_in, e.trailer_plate)), None
    )
    LoadingSession.objects.create(gate=e.gate, visit=visit, trailer_plate=e.trailer_plate, arrived_at=e.ts)


def _on_ramp_departure(e: Event) -> None:
    session = _open_session(e.gate)
    if session:
        session.departed_at, session.is_open = e.ts, False
        session.save(update_fields=["departed_at", "is_open"])


def _on_gate_open(e: Event) -> None:
    session = _open_session(e.gate)
    GateOpening.objects.create(gate=e.gate, opened_at=e.ts, with_trailer=session is not None)
    if session and not session.loading_started_at:
        session.loading_started_at = e.ts
        session.save(update_fields=["loading_started_at"])


def _on_gate_closed(e: Event) -> None:
    opening = GateOpening.objects.filter(gate=e.gate, closed_at__isnull=True).order_by("-opened_at").first()
    if opening:
        opening.closed_at = e.ts
        opening.save(update_fields=["closed_at"])
    session = _open_session(e.gate)
    if session and session.loading_started_at:
        session.loading_ended_at = e.ts
        session.save(update_fields=["loading_ended_at"])


def _on_pallet(e: Event) -> None:
    session = _open_session(e.gate)
    if not session:
        return
    direction = e.payload.get("direction", "IN")
    Pallet.objects.create(code=e.payload.get("code", ""), session=session, direction=direction, ts=e.ts)
    field = "pallets_in" if direction == "IN" else "pallets_out"
    setattr(session, field, getattr(session, field) + 1)
    session.save(update_fields=[field])


HANDLERS = {
    Event.Kind.BARRIER_IN: _on_barrier_in,
    Event.Kind.BARRIER_OUT: _on_barrier_out,
    Event.Kind.RAMP_ARRIVAL: _on_ramp_arrival,
    Event.Kind.RAMP_DEPARTURE: _on_ramp_departure,
    Event.Kind.GATE_OPEN: _on_gate_open,
    Event.Kind.GATE_CLOSED: _on_gate_closed,
    Event.Kind.PALLET: _on_pallet,
}


def overlap(start: datetime, end: datetime, a: datetime, b: datetime):
    lo, hi = max(start, a), min(end, b)
    return hi - lo if hi > lo else None
