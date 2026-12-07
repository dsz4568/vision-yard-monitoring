"""Read-side analytics for the dashboard."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.conf import settings
from django.utils import timezone

from .models import Gate, GateOpening, Visit
from .services import overlap


@dataclass
class GateAudit:
    gate: Gate
    loading: timedelta = timedelta()
    wasted: timedelta = timedelta()
    openings: int = 0
    wasted_openings: int = 0
    intervals: list[dict] = field(default_factory=list)  # for the timeline bar, in % of window

    @property
    def waste_ratio(self) -> float:
        total = self.loading + self.wasted
        return self.wasted / total if total else 0.0


def gate_audit(window: timedelta = timedelta(hours=24), now: datetime | None = None) -> list[GateAudit]:
    """Door-open time with a trailer (loading) vs without one (heat loss)."""
    now = now or timezone.now()
    start = now - window
    audits = {g.id: GateAudit(g) for g in Gate.objects.filter(kind=Gate.Kind.RAMP).select_related("warehouse")}
    openings = GateOpening.objects.filter(opened_at__lt=now).exclude(closed_at__lt=start)
    for o in openings:
        audit = audits.get(o.gate_id)
        span = overlap(start, now, o.opened_at, o.closed_at or now)
        if audit is None or span is None:
            continue
        audit.openings += 1
        if o.with_trailer:
            audit.loading += span
        else:
            audit.wasted += span
            audit.wasted_openings += 1
        lo = max(start, o.opened_at)
        audit.intervals.append({
            "left": round((lo - start) / window * 100, 2),
            "width": max(0.3, round(span / window * 100, 2)),
            "waste": not o.with_trailer,
        })
    return sorted(audits.values(), key=lambda a: a.wasted, reverse=True)


def yard_stats(now: datetime | None = None) -> dict:
    now = now or timezone.now()
    week = now - timedelta(days=7)
    on_yard = Visit.objects.filter(status=Visit.Status.ON_YARD)
    return {
        "on_yard": on_yard.count(),
        "trucks_on_yard": on_yard.filter(vehicle_type="truck").count(),
        "ghost_exits_7d": Visit.objects.filter(status=Visit.Status.GHOST_EXIT, left_at__gte=week).count(),
        "overstays": on_yard.filter(
            entered_at__lt=now - timedelta(hours=settings.YARD_OVERSTAY_HOURS)
        ).count(),
    }
