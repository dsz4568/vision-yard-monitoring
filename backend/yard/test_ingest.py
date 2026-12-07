import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from django.utils import timezone as djtz

from yard.analytics import gate_audit
from yard.models import Gate, LoadingSession, Stand, Visit, Warehouse
from yard.tasks import flag_yard_anomalies

T0 = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)


@pytest.fixture
def setup(db):
    wh = Warehouse.objects.create(name="WH")
    stand = Stand(warehouse=wh, name="BOOTH 1", serial="S1")
    token = stand.rotate_token("secret")
    stand.save()
    other = Stand(warehouse=wh, name="BOOTH 2", serial="S2")
    other.rotate_token("other")
    other.save()
    for name, kind in (("IN", "BARRIER"), ("OUT", "BARRIER"), ("RAMP 1", "RAMP")):
        Gate.objects.create(warehouse=wh, name=name, kind=kind, stand=stand)
    Gate.objects.create(warehouse=wh, name="RAMP 2", kind="RAMP", stand=other)
    return token


def post(client, token, **event):
    event.setdefault("event_uid", str(uuid.uuid4()))
    if isinstance(event.get("ts"), datetime):
        event["ts"] = event["ts"].isoformat()
    return client.post("/api/v1/edge/events/", json.dumps(event), content_type="application/json",
                       HTTP_X_STAND_TOKEN=token)


def test_rejects_bad_token(client, setup):
    assert post(client, "nope", kind="BARRIER_IN", gate="IN", ts=T0).status_code == 401


def test_stand_cannot_report_for_foreign_gate(client, setup):
    r = post(client, setup, kind="GATE_OPEN", gate="RAMP 2", ts=T0)
    assert r.status_code == 400 and "not served" in r.json()["errors"][0]["error"]


def test_full_truck_lifecycle(client, setup):
    t = setup
    post(client, t, kind="BARRIER_IN", gate="IN", ts=T0, plate="KR1234A", trailer_plate="KR5555B")
    post(client, t, kind="RAMP_ARRIVAL", gate="RAMP 1", ts=T0 + timedelta(minutes=20), trailer_plate="KR5555B")
    post(client, t, kind="GATE_OPEN", gate="RAMP 1", ts=T0 + timedelta(minutes=22))
    for i in range(3):
        post(client, t, kind="PALLET", gate="RAMP 1", ts=T0 + timedelta(minutes=30 + i), direction="OUT", code=f"P{i}")
    post(client, t, kind="GATE_CLOSED", gate="RAMP 1", ts=T0 + timedelta(minutes=52))
    post(client, t, kind="RAMP_DEPARTURE", gate="RAMP 1", ts=T0 + timedelta(minutes=55), trailer_plate="KR5555B")
    # exit barrier misreads one character - must still close the same visit
    post(client, t, kind="BARRIER_OUT", gate="OUT", ts=T0 + timedelta(minutes=70), plate="KR1Z34A", trailer_plate="KR5555B")

    visit = Visit.objects.get()
    assert visit.status == Visit.Status.LEFT and visit.left_at == T0 + timedelta(minutes=70)
    s = LoadingSession.objects.get()
    assert s.visit == visit and not s.is_open
    assert s.pallets_out == 3 and s.loading_time == timedelta(minutes=30)


def test_retried_event_is_not_processed_twice(client, setup):
    uid = str(uuid.uuid4())
    post(client, setup, kind="BARRIER_IN", gate="IN", ts=T0, plate="KR1234A", event_uid=uid)
    r = post(client, setup, kind="BARRIER_IN", gate="IN", ts=T0, plate="KR1234A", event_uid=uid)
    assert r.json() == {"accepted": 0, "duplicates": 1, "errors": []}
    assert Visit.objects.count() == 1


def test_ghost_exit(client, setup):
    post(client, setup, kind="BARRIER_OUT", gate="OUT", ts=T0, plate="WA9999X")
    assert Visit.objects.get().status == Visit.Status.GHOST_EXIT


def test_gate_audit_separates_loading_from_waste(client, setup):
    post(client, setup, kind="GATE_OPEN", gate="RAMP 1", ts=T0)  # nobody at the ramp
    post(client, setup, kind="GATE_CLOSED", gate="RAMP 1", ts=T0 + timedelta(minutes=10))
    post(client, setup, kind="RAMP_ARRIVAL", gate="RAMP 1", ts=T0 + timedelta(hours=1), trailer_plate="KR5555B")
    post(client, setup, kind="GATE_OPEN", gate="RAMP 1", ts=T0 + timedelta(hours=1, minutes=2))
    post(client, setup, kind="GATE_CLOSED", gate="RAMP 1", ts=T0 + timedelta(hours=1, minutes=42))
    audit = next(a for a in gate_audit(now=T0 + timedelta(hours=3)) if a.gate.name == "RAMP 1")
    assert audit.wasted == timedelta(minutes=10)
    assert audit.loading == timedelta(minutes=40)
    assert audit.wasted_openings == 1 and round(audit.waste_ratio, 2) == 0.2


def test_overstay_task(client, setup):
    post(client, setup, kind="BARRIER_IN", gate="IN", ts=djtz.now() - timedelta(hours=30), plate="KR1234A")
    post(client, setup, kind="BARRIER_IN", gate="IN", ts=djtz.now() - timedelta(hours=2), plate="KR7777C")
    assert flag_yard_anomalies() == 1


def test_dashboard_pages_render(client, setup):
    post(client, setup, kind="BARRIER_IN", gate="IN", ts=T0, plate="KR1234A")
    for url in ("/", "/yard/", "/sessions/", "/gate-audit/", "/devices/"):
        assert client.get(url).status_code == 200, url


def test_session_links_visit_even_if_exit_arrived_first(client, setup):
    """Barrier booth replayed its outbox before the ramp booth: exit is already recorded."""
    post(client, setup, kind="BARRIER_IN", gate="IN", ts=T0, plate="KR1234A", trailer_plate="KR5555B")
    post(client, setup, kind="BARRIER_OUT", gate="OUT", ts=T0 + timedelta(hours=2), plate="KR1234A")
    post(client, setup, kind="RAMP_ARRIVAL", gate="RAMP 1", ts=T0 + timedelta(minutes=30), trailer_plate="KR5555B")
    assert LoadingSession.objects.get().visit == Visit.objects.get()
