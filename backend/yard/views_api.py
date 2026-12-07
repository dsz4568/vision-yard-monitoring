"""Edge API. Booths authenticate with a per-stand token sent as ``X-Stand-Token``."""

import json
from functools import wraps

from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import Stand
from .services import EventRejected, ingest


def stand_auth(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        raw = request.headers.get("X-Stand-Token", "")
        stand = Stand.objects.select_related("warehouse").filter(token_hash=Stand.hash_token(raw)).first() if raw else None
        if stand is None:
            return JsonResponse({"error": "invalid stand token"}, status=401)
        try:
            body = json.loads(request.body or b"{}")
        except json.JSONDecodeError:
            return JsonResponse({"error": "invalid JSON"}, status=400)
        Stand.objects.filter(pk=stand.pk).update(last_seen=timezone.now(), online=True)
        return view(request, stand, body, *args, **kwargs)

    return csrf_exempt(require_POST(wrapper))


@stand_auth
def events(request, stand, body):
    """Accepts one event or ``{"events": [...]}``. Re-sent events are acknowledged, not duplicated."""
    batch = body["events"] if isinstance(body, dict) and "events" in body else [body]
    accepted, duplicates, errors = 0, 0, []
    for i, data in enumerate(batch):
        try:
            result = ingest(stand, data)
        except EventRejected as exc:
            errors.append({"index": i, "error": str(exc)})
            continue
        duplicates += result.duplicate
        accepted += not result.duplicate
    status = 400 if errors and not (accepted or duplicates) else 200
    return JsonResponse({"accepted": accepted, "duplicates": duplicates, "errors": errors}, status=status)


@stand_auth
def heartbeat(request, stand, body):
    stand.versions = body.get("versions", stand.versions)
    stand.cameras_ok = int(body.get("cameras_ok", stand.cameras_ok))
    stand.cameras_total = int(body.get("cameras_total", stand.cameras_total))
    stand.save(update_fields=["versions", "cameras_ok", "cameras_total"])
    gates = list(stand.gates.values_list("name", flat=True))
    return JsonResponse({"stand": stand.name, "gates": gates, "server_time": timezone.now().isoformat()})
