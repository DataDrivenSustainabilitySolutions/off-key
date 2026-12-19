"""Multi-input replay alignment and stale cutoff tests."""

import pytest
from off_key_domain.services.components.replays import readings_csv


def test_readings_csv_leaves_missing_cells_empty_by_default():
    csv, times = readings_csv(
        ["a", "b"],
        {"a": [(1000, 1.0), (3000, 3.0)], "b": [(2000, 2.0)]},
    )
    assert times == [1000, 2000, 3000]
    assert csv == "time,a,b\n1000,1.0,\n2000,,2.0\n3000,3.0,\n"


def test_readings_csv_holds_latest_value_until_stale_then_recovers():
    csv, times = readings_csv(
        ["a", "b"],
        {
            "a": [(1000, 1.0), (5000, 5.0)],
            "b": [(2000, 2.0), (3000, 3.0), (4000, 4.0)],
        },
        max_stale_ms=2000,
    )
    assert times == [1000, 2000, 3000, 4000, 5000]
    assert csv == (
        "time,a,b\n"
        "1000,1.0,\n"
        "2000,1.0,2.0\n"
        "3000,1.0,3.0\n"
        "4000,,4.0\n"
        "5000,5.0,4.0\n"
    )


def test_readings_csv_zero_stale_matches_exact_timestamps():
    csv, times = readings_csv(
        ["a", "b"],
        {"a": [(1000, 1.0), (2000, 2.0)], "b": [(2000, 20.0), (3000, 30.0)]},
        max_stale_ms=0,
    )
    assert times == [1000, 2000, 3000]
    assert csv == "time,a,b\n1000,1.0,\n2000,2.0,20.0\n3000,,30.0\n"


def test_readings_csv_rejects_negative_max_stale():
    with pytest.raises(ValueError, match="max_stale_ms"):
        readings_csv(["a"], {"a": [(1000, 1.0)]}, max_stale_ms=-1)
