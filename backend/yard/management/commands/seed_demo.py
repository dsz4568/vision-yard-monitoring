import json
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from yard.models import Camera, Gate, Stand, Warehouse

RAMPS_PER_STAND = 2
VERSIONS = {"soft_gate": "0.1.92", "soft_ramp": "0.1.35", "watcher": "0.1.33", "tv_server": "0.1.14"}


class Command(BaseCommand):
    help = "Create a demo warehouse (ramps, barriers, stands, cameras) and write stand tokens for the simulator."

    def add_arguments(self, parser):
        parser.add_argument("--ramps", type=int, default=12)
        parser.add_argument("--tokens-file", default="demo_tokens.json")
        parser.add_argument("--reset", action="store_true", help="delete existing demo data first")

    @transaction.atomic
    def handle(self, *args, ramps, tokens_file, reset, **opts):
        if reset:
            Warehouse.objects.filter(name="DEMO_WH").delete()
            Stand.objects.filter(serial__startswith="DEMO-").delete()
        wh, created = Warehouse.objects.get_or_create(name="DEMO_WH")
        if not created and not reset:
            self.stdout.write("DEMO_WH already exists - use --reset to rebuild it.")
        gate_tokens: dict[str, str] = {}
        now = timezone.now()

        def stand(name: str, serial: str, offline: bool = False) -> tuple[Stand, str]:
            s, _ = Stand.objects.get_or_create(
                serial=serial, defaults={"warehouse": wh, "name": name, "token_hash": serial}
            )
            raw = s.rotate_token(f"demo-{serial.lower()}")  # deterministic for the demo only
            s.versions = dict(VERSIONS)
            s.online = not offline
            s.last_seen = now - timezone.timedelta(minutes=17 if offline else 0)
            s.save()
            return s, raw

        barrier_stand, token = stand("BARRIER BOOTH", "DEMO-JETSON-01")
        barriers = {}
        for direction, name in (("IN", "ENTRY BARRIER"), ("OUT", "EXIT BARRIER")):
            g, _ = Gate.objects.update_or_create(
                warehouse=wh, name=name, defaults={"kind": Gate.Kind.BARRIER, "stand": barrier_stand}
            )
            Camera.objects.get_or_create(stand=barrier_stand, gate=g, vendor=Camera.Vendor.HIKVISION, role="plate LPR")
            barriers[direction] = name
            gate_tokens[name] = token
        barrier_stand.cameras_total = barrier_stand.cameras_ok = 2
        barrier_stand.save()

        for start in range(1, ramps + 1, RAMPS_PER_STAND):
            numbers = list(range(start, min(start + RAMPS_PER_STAND, ramps + 1)))
            label = "-".join(map(str, (numbers[0], numbers[-1])))
            s, token = stand(f"BOOTH ({label})", f"DEMO-{2409438800 + start}", offline=start == 9)
            for n in numbers:
                g, _ = Gate.objects.update_or_create(
                    warehouse=wh, name=f"RAMP {n}", defaults={"kind": Gate.Kind.RAMP, "stand": s}
                )
                for vendor, role in (
                    (Camera.Vendor.HIKVISION, "trailer plate LPR"),
                    (Camera.Vendor.HIKROBOT, "dock door state"),
                    (Camera.Vendor.OAK, "pallet DataMatrix + depth"),
                ):
                    Camera.objects.get_or_create(stand=s, gate=g, vendor=vendor, role=role)
                gate_tokens[g.name] = token
            s.cameras_total = 3 * len(numbers)
            s.cameras_ok = s.cameras_total - (1 if start == 5 else 0)
            s.save()

        Path(tokens_file).write_text(json.dumps({"gates": gate_tokens, "barriers": barriers}, indent=2))
        self.stdout.write(self.style.SUCCESS(
            f"DEMO_WH ready: {ramps} ramps, 2 barriers, {Stand.objects.filter(warehouse=wh).count()} stands. "
            f"Tokens -> {tokens_file}"
        ))
