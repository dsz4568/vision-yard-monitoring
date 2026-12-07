"""Synthetic plates and a noisy OCR model used for benchmarks and the demo.

The noise model mimics what real ramp cameras produce: the first frames of a
passage are far away and blurry, lookalike characters get confused (0/O, 8/B,
5/S...), characters are dropped at the plate edges, and the OCR is sometimes
confidently wrong - which is exactly why "best single confidence" fails.
"""

from __future__ import annotations

import random
import string

from .voting import PlateRead

CONFUSIONS = {
    "0": "OD", "O": "0D", "D": "0O", "8": "B", "B": "8", "5": "S", "S": "5",
    "1": "I7", "I": "1", "7": "1", "2": "Z", "Z": "2", "6": "G", "G": "6", "Q": "O",
}
PREFIXES = ["KR", "KN", "WA", "WR", "PO", "GD", "SK", "LU", "ZS", "EL", "KK", "TK"]


def random_plate(rng: random.Random) -> str:
    """Fictional plate in a Polish-like format, e.g. KN 4821X."""
    prefix = rng.choice(PREFIXES) + (rng.choice(string.ascii_uppercase) if rng.random() < 0.4 else "")
    body_len = 7 - len(prefix) + (1 if rng.random() < 0.3 else 0)
    body = "".join(rng.choice(string.digits) for _ in range(body_len - 1))
    body += rng.choice(string.ascii_uppercase + string.digits)
    return prefix + body


def _corrupt(plate: str, quality: float, rng: random.Random, defect: tuple[int, str] | None) -> str:
    chars = list(plate)
    if defect and rng.random() < 0.55:  # dirt/bolt/glare hits the same character every frame
        chars[defect[0]] = defect[1]
    for i, c in enumerate(chars):
        if c in CONFUSIONS and rng.random() < 0.35 * (1 - quality):
            chars[i] = rng.choice(CONFUSIONS[c])
    if rng.random() < 0.3 * (1 - quality):
        chars.pop(0 if rng.random() < 0.5 else -1)
    if rng.random() < 0.08 * (1 - quality):
        chars.insert(rng.randrange(len(chars) + 1), rng.choice(string.ascii_uppercase))
    return "".join(chars)


def simulate_passage(plate: str, rng: random.Random, n_reads: int | None = None) -> list[PlateRead]:
    """Reads for one vehicle passage, ordered in time (approach -> stop)."""
    n = n_reads or rng.randint(8, 40)
    defect = None
    lookalikes = [i for i, c in enumerate(plate) if c in CONFUSIONS]
    if lookalikes and rng.random() < 0.15:
        i = rng.choice(lookalikes)
        defect = (i, rng.choice(CONFUSIONS[plate[i]]))
    reads = []
    for k in range(n):
        progress = k / max(1, n - 1)
        # quality improves as the truck approaches, with random blur/glare dips
        quality = max(0.05, min(1.0, 0.15 + 0.85 * progress - (0.6 if rng.random() < 0.2 else 0)))
        text = _corrupt(plate, quality, rng, defect)
        correct = text == plate
        overconfident = rng.random() < 0.25
        ocr = rng.uniform(0.85, 0.99) if (correct or overconfident) else rng.uniform(0.3, 0.9)
        reads.append(
            PlateRead(
                text=text,
                ocr_conf=round(ocr, 3),
                plate_conf=round(min(1.0, quality + rng.uniform(0.0, 0.3)), 3),
                readability=round(min(1.0, max(0.0, quality + rng.gauss(0, 0.1))), 3),
            )
        )
    return reads
