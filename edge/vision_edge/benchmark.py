"""Compare plate-selection strategies on synthetic passages.

    python -m vision_edge.benchmark --passages 2000 --seed 7
"""

from __future__ import annotations

import argparse
import random

from .synthetic import random_plate, simulate_passage
from .voting import best_single, first_read, vote


def run(passages: int, seed: int) -> dict[str, float]:
    rng = random.Random(seed)
    hits = {"first read": 0, "best single confidence": 0, "score gate + voting": 0}
    for _ in range(passages):
        plate = random_plate(rng)
        reads = simulate_passage(plate, rng)
        hits["first read"] += first_read(reads) == plate
        hits["best single confidence"] += best_single(reads) == plate
        hits["score gate + voting"] += vote(reads).plate == plate
    return {k: v / passages for k, v in hits.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--passages", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    results = run(args.passages, args.seed)
    print(f"{'strategy':<26} accuracy  ({args.passages} synthetic passages)")
    for name, acc in results.items():
        print(f"{name:<26} {acc:7.1%}")


if __name__ == "__main__":
    main()
