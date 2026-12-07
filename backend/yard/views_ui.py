from datetime import timedelta

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.shortcuts import render
from django.utils import timezone

from .analytics import gate_audit, yard_stats
from .models import Event, Gate, LoadingSession, Stand, Visit


def dashboard_view(fn):
    return login_required(fn) if settings.DASHBOARD_REQUIRES_LOGIN else fn


def _ctx(request, active, **kw):
    return {"active": active, "stats": yard_stats(), **kw}


@dashboard_view
def overview(request):
    since = timezone.now() - timedelta(hours=24)
    gates = (
        Gate.objects.select_related("stand", "warehouse")
        .annotate(events_24h=Count("events", filter=Q(events__ts__gte=since)))
        .order_by("warehouse__name", "kind", "id")
    )
    open_sessions = {s.gate_id: s for s in LoadingSession.objects.filter(is_open=True)}
    for g in gates:
        g.session = open_sessions.get(g.id)
    recent = Event.objects.select_related("gate")[:15]
    return render(request, "yard/overview.html", _ctx(request, "overview", gates=gates, recent=recent))


@dashboard_view
def yard(request):
    q = request.GET.get("q", "").upper().replace(" ", "")
    status = request.GET.get("status", "")
    visits = Visit.objects.all()
    if q:
        visits = visits.filter(Q(plate__contains=q) | Q(trailer_in__contains=q) | Q(trailer_out__contains=q))
    if status:
        visits = visits.filter(status=status)
    visits = visits.order_by("-entered_at", "-left_at")[:200]
    return render(
        request, "yard/yard.html",
        _ctx(request, "yard", visits=visits, q=q, status=status, statuses=Visit.Status.choices),
    )


@dashboard_view
def sessions(request):
    q = request.GET.get("q", "").upper().replace(" ", "")
    items = LoadingSession.objects.select_related("gate", "visit")
    if q:
        items = items.filter(Q(trailer_plate__contains=q) | Q(pallets__code__contains=q)).distinct()
    items = list(items[:100])
    for s in items:
        steps = [
            ("Yard entry", s.visit.entered_at if s.visit else None),
            ("At ramp", s.arrived_at),
            ("Loading start", s.loading_started_at),
            ("Loading end", s.loading_ended_at),
            ("Departure", s.departed_at),
        ]
        s.timeline = []
        prev = None
        for label, ts in steps:
            gap = ts - prev if ts and prev else None
            s.timeline.append({"label": label, "ts": ts, "gap": gap})
            prev = ts or prev
    return render(request, "yard/sessions.html", _ctx(request, "sessions", sessions=items, q=q))


@dashboard_view
def audit(request):
    hours = int(request.GET.get("hours", 24))
    hours = hours if hours in (24, 72, 168) else 24
    rows = gate_audit(timedelta(hours=hours))
    return render(request, "yard/audit.html", _ctx(request, "audit", rows=rows, hours=hours))


@dashboard_view
def devices(request):
    stands = Stand.objects.prefetch_related("gates", "cameras").order_by("serial")
    return render(request, "yard/devices.html", _ctx(request, "devices", stands=stands))
