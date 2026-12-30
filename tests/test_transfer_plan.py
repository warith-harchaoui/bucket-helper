"""Part sizes and worker counts, as pure functions of size and throughput.

The limits come from the AWS S3 quotas page and MinIO's thresholds page:
parts of 5 MiB to 5 GiB, at most 10,000 parts per upload.
"""

import math

from bucket_helper import transfer_plan as tp

MIB = tp.MIB
TIB = 1024 * 1024 * MIB


def test_unknown_throughput_keeps_boto3s_8_mib():
    assert tp.part_size(100 * MIB, None) == 8 * MIB


def test_a_huge_object_still_fits_in_10000_parts():
    for total in (1 * TIB, 10 * TIB, int(48.8 * TIB)):
        part = tp.part_size(total, None)
        assert math.ceil(total / part) <= tp.MAX_PARTS
        assert tp.MIN_PART <= part <= tp.MAX_PART
        assert part % MIB == 0


def test_a_slow_link_never_goes_below_5_mib():
    assert tp.part_size(100 * MIB, 100e3) == tp.MIN_PART


def test_a_part_lasts_about_ten_seconds_at_the_measured_throughput():
    part = tp.part_size(10 * 1024 * MIB, 4e6)
    assert 39e6 <= part <= 41e6 + MIB


def test_a_fast_link_stops_at_the_memory_bound():
    assert tp.part_size(50 * 1024 * MIB, 1e9) == tp.MEMORY_PART


def test_the_10000_part_limit_wins_over_the_memory_bound():
    total = 40 * TIB
    assert tp.part_size(total, 1e9) >= total / tp.MAX_PARTS > tp.MEMORY_PART


def test_a_measured_part_never_exceeds_a_quarter_of_the_object():
    assert tp.part_size(200 * MIB, 1e9) == 50 * MIB


def test_meter_ignores_small_transfers_and_averages_the_rest():
    meter = tp.ThroughputMeter()
    meter.record("h", MIB, 0.001)
    assert meter.throughput("h") is None
    meter.record("h", 100 * MIB, 10.0)
    assert meter.throughput("h") == 10 * MIB
    meter.record("h", 200 * MIB, 10.0)
    assert meter.throughput("h") == 10 * MIB + 0.3 * (10 * MIB)
    meter.reset()
    assert meter.throughput("h") is None
