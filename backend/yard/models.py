import hashlib
import secrets

from django.db import models
from django.utils import timezone


class Warehouse(models.Model):
    name = models.CharField(max_length=64, unique=True)

    def __str__(self):
        return self.name


class Gate(models.Model):
    """A physical checkpoint: a loading ramp with a dock door, or a yard barrier."""

    class Kind(models.TextChoices):
        RAMP = "RAMP", "Gate / ramp"
        BARRIER = "BARRIER", "Barrier"

    warehouse = models.ForeignKey(Warehouse, on_delete=models.CASCADE, related_name="gates")
    name = models.CharField(max_length=64)
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.RAMP)
    stand = models.ForeignKey("Stand", null=True, blank=True, on_delete=models.SET_NULL, related_name="gates")

    class Meta:
        unique_together = [("warehouse", "name")]
        ordering = ["kind", "id"]

    def __str__(self):
        return self.name


class Stand(models.Model):
    """An edge booth (Jetson / mini-PC + cameras) serving one or more gates."""

    warehouse = models.ForeignKey(Warehouse, on_delete=models.CASCADE, related_name="stands")
    name = models.CharField(max_length=64)
    serial = models.CharField(max_length=64, unique=True)
    token_hash = models.CharField(max_length=64, unique=True)
    last_seen = models.DateTimeField(null=True, blank=True)
    versions = models.JSONField(default=dict, blank=True)  # {"soft_gate": "0.1.92", ...}
    cameras_ok = models.PositiveSmallIntegerField(default=0)
    cameras_total = models.PositiveSmallIntegerField(default=0)
    online = models.BooleanField(default=False)

    def __str__(self):
        return self.name

    @staticmethod
    def hash_token(raw: str) -> str:
        return hashlib.sha256(raw.encode()).hexdigest()

    def rotate_token(self, raw: str | None = None) -> str:
        """Store only the hash; the raw token is shown once to the installer."""
        raw = raw or secrets.token_urlsafe(32)
        self.token_hash = self.hash_token(raw)
        return raw


class Camera(models.Model):
    class Vendor(models.TextChoices):
        OAK = "OAK", "Luxonis OAK-D"
        HIKVISION = "HIKVISION", "Hikvision"
        HIKROBOT = "HIKROBOT", "Hikrobot"

    stand = models.ForeignKey(Stand, on_delete=models.CASCADE, related_name="cameras")
    gate = models.ForeignKey(Gate, on_delete=models.CASCADE, related_name="cameras")
    vendor = models.CharField(max_length=16, choices=Vendor.choices)
    role = models.CharField(max_length=64, help_text="e.g. plate LPR, dock door state, pallet DataMatrix")


class Event(models.Model):
    """Raw, immutable event as reported by a booth. Everything else is derived."""

    class Kind(models.TextChoices):
        BARRIER_IN = "BARRIER_IN"
        BARRIER_OUT = "BARRIER_OUT"
        RAMP_ARRIVAL = "RAMP_ARRIVAL"
        RAMP_DEPARTURE = "RAMP_DEPARTURE"
        GATE_OPEN = "GATE_OPEN"
        GATE_CLOSED = "GATE_CLOSED"
        PALLET = "PALLET"

    event_uid = models.CharField(max_length=64, unique=True)
    stand = models.ForeignKey(Stand, on_delete=models.PROTECT, related_name="events")
    gate = models.ForeignKey(Gate, on_delete=models.PROTECT, related_name="events")
    kind = models.CharField(max_length=16, choices=Kind.choices)
    ts = models.DateTimeField(db_index=True)
    received_at = models.DateTimeField(default=timezone.now)
    plate = models.CharField(max_length=16, blank=True)
    trailer_plate = models.CharField(max_length=16, blank=True)
    payload = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-ts"]
        indexes = [models.Index(fields=["gate", "ts"])]


class Visit(models.Model):
    """A vehicle's stay on the yard, from entry barrier to exit barrier."""

    class Status(models.TextChoices):
        ON_YARD = "ON_YARD", "On yard"
        LEFT = "LEFT", "Left"
        GHOST_EXIT = "GHOST_EXIT", "Exit without entry"

    warehouse = models.ForeignKey(Warehouse, on_delete=models.CASCADE, related_name="visits")
    plate = models.CharField(max_length=16, db_index=True)
    trailer_in = models.CharField(max_length=16, blank=True)
    trailer_out = models.CharField(max_length=16, blank=True)
    vehicle_type = models.CharField(max_length=16, default="truck")
    entered_at = models.DateTimeField(null=True, blank=True)
    left_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ON_YARD)
    overstay = models.BooleanField(default=False)

    class Meta:
        ordering = ["-entered_at"]

    @property
    def duration(self):
        if not self.entered_at:
            return None
        return (self.left_at or timezone.now()) - self.entered_at


class LoadingSession(models.Model):
    """One trailer at one ramp: arrival -> door open -> loading -> door closed -> departure."""

    gate = models.ForeignKey(Gate, on_delete=models.CASCADE, related_name="sessions")
    visit = models.ForeignKey(Visit, null=True, blank=True, on_delete=models.SET_NULL, related_name="sessions")
    trailer_plate = models.CharField(max_length=16, blank=True)
    arrived_at = models.DateTimeField(null=True, blank=True)
    loading_started_at = models.DateTimeField(null=True, blank=True)
    loading_ended_at = models.DateTimeField(null=True, blank=True)
    departed_at = models.DateTimeField(null=True, blank=True)
    pallets_in = models.PositiveIntegerField(default=0)
    pallets_out = models.PositiveIntegerField(default=0)
    is_open = models.BooleanField(default=True)

    class Meta:
        ordering = ["-arrived_at"]

    @property
    def loading_time(self):
        if self.loading_started_at and self.loading_ended_at:
            return self.loading_ended_at - self.loading_started_at
        return None


class GateOpening(models.Model):
    """Dock door open interval; `with_trailer=False` means heat is escaping for nothing."""

    gate = models.ForeignKey(Gate, on_delete=models.CASCADE, related_name="openings")
    opened_at = models.DateTimeField()
    closed_at = models.DateTimeField(null=True, blank=True)
    with_trailer = models.BooleanField(default=False)

    class Meta:
        ordering = ["opened_at"]


class Pallet(models.Model):
    code = models.CharField(max_length=64, db_index=True)
    session = models.ForeignKey(LoadingSession, on_delete=models.CASCADE, related_name="pallets")
    direction = models.CharField(max_length=3)  # IN / OUT
    ts = models.DateTimeField()
