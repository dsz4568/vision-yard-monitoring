from vision_edge.outbox import Outbox, PermanentError, TransientError


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_events_survive_network_outage_and_keep_order():
    clock = Clock()
    box = Outbox(clock=clock, base_delay=10)
    for i in range(3):
        box.enqueue({"n": i})
    received, online = [], False

    def send(event):
        if not online:
            raise TransientError("no route to host")
        received.append(event["n"])

    stats = box.drain(send)
    assert stats.retried == 1 and box.pending() == 3  # stops at first failure

    online = True
    assert box.drain(send).sent == 0  # still backing off
    clock.now += 10
    assert box.drain(send).sent == 3
    assert received == [0, 1, 2] and box.pending() == 0


def test_rejected_event_is_parked_and_does_not_block_queue():
    clock = Clock()
    box = Outbox(clock=clock, base_delay=1, max_permanent_attempts=2)
    box.enqueue({"bad": True})
    box.enqueue({"ok": True})
    sent = []

    def send(event):
        if event.get("bad"):
            raise PermanentError("400: unknown gate")
        sent.append(event)

    box.drain(send)
    clock.now += 5
    stats = box.drain(send)
    assert stats.parked == 1
    assert sent == [{"ok": True, "event_uid": sent[0]["event_uid"]}]
    assert box.pending() == 0
    assert box.parked()[0]["_error"] == "400: unknown gate"


def test_enqueue_is_idempotent_on_event_uid():
    box = Outbox()
    box.enqueue({"event_uid": "abc"})
    box.enqueue({"event_uid": "abc"})
    assert box.pending() == 1
