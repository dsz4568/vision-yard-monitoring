import random

from vision_edge.benchmark import run
from vision_edge.voting import PlateRead, levenshtein, normalize, vote


def test_normalize_strips_spaces_and_symbols():
    assert normalize("kr 123-4a") == "KR1234A"


def test_levenshtein():
    assert levenshtein("KR1234A", "KR1234A") == 0
    assert levenshtein("KR1234A", "KR12348") == 1
    assert levenshtein("KR1234A", "R1234A") == 1


def test_low_quality_reads_are_gated_out():
    reads = [
        PlateRead("KR8888X", ocr_conf=0.99, plate_conf=0.2, readability=0.3),  # confident but blurry
        PlateRead("KR1234A", ocr_conf=0.8, plate_conf=0.9, readability=0.9),
    ]
    result = vote(reads)
    assert result.plate == "KR1234A"
    assert result.rejected == 1


def test_many_mediocre_reads_beat_one_confident_wrong_read():
    reads = [PlateRead("WX5O21B", ocr_conf=0.99)] + [PlateRead("WX5021B", ocr_conf=0.7)] * 4
    assert vote(reads).plate == "WX5021B"


def test_character_vote_repairs_inconsistent_reads():
    reads = [
        PlateRead("KN903PF", 0.8),
        PlateRead("KN9O3PF", 0.8),
        PlateRead("KN903PE", 0.8),
        PlateRead("KN903PF", 0.6),
    ]
    assert vote(reads).plate == "KN903PF"


def test_no_valid_reads():
    result = vote([PlateRead("AB", 0.9), PlateRead("KR1234A", 0.1)])
    assert result.plate is None and result.rejected == 2


def test_voting_beats_baselines_on_synthetic_data():
    acc = run(passages=500, seed=1)
    assert acc["score gate + voting"] > acc["best single confidence"] > acc["first read"]
    assert acc["score gate + voting"] > 0.85
