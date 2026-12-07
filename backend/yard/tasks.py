from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from .models import Stand, Visit


@shared_task
def flag_yard_anomalies() -> int:
    """Mark vehicles that have been on the yard longer than the overstay limit."""
    limit = timezone.now() - timedelta(hours=settings.YARD_OVERSTAY_HOURS)
    return Visit.objects.filter(status=Visit.Status.ON_YARD, entered_at__lt=limit, overstay=False).update(
        overstay=True
    )


@shared_task
def mark_offline_stands() -> int:
    cutoff = timezone.now() - timedelta(seconds=settings.STAND_OFFLINE_AFTER_SECONDS)
    return Stand.objects.filter(online=True, last_seen__lt=cutoff).update(online=False)
