from __future__ import annotations

import pytest

from src import cost
from src.aws.pricing import DocDBPrices
from src.cost import (
    ClusterUsage,
    CostEstimate,
    estimate_all,
    estimate_elastic,
    estimate_instance_based,
)

GIB = 1024 ** 3

PRICES = DocDBPrices(
    region="us-east-1",
    instance_hour={("db.r6g.large", "standard"): 0.277, ("db.r6g.large", "iopt1"): 0.3047},
    storage_gb_month={"standard": 0.10, "iopt1": 0.30},
    serverless_dcu_hour={"standard": 0.0822, "iopt1": 0.0905},
    io_request=0.0000002,
    backup_gb_month=0.021,
    elastic_vcpu_hour=0.132,
    elastic_storage_gb_month=0.30,
    elastic_backup_gb_month=0.021,
)


def cluster(storage_type="standard", min_dcu=None):
    return {"id": "c", "storage_type": storage_type, "serverless_min_dcu": min_dcu}


def inst(iid, cls="db.r6g.large"):
    return {"id": iid, "instance_class": cls}


# --- instance-based ----------------------------------------------------------


def test_standard_storage_cluster_matches_aws_pricing_page_example():
    # 2 x db.r6g.large: $0.277 * 730 * 2 = $404.42 (the AWS pricing page example)
    usage = ClusterUsage(read_ios_per_5min=1000.0, write_ios_per_5min=500.0,
                         backup_billed_bytes=50 * GIB)
    est = estimate_instance_based(cluster(), [inst("a"), inst("b")], PRICES, 100 * GIB, usage)
    assert est.instance == pytest.approx(404.42)
    assert est.storage == pytest.approx(10.00)  # 100 GB * $0.10
    # (1000 + 500) I/Os per 5 minutes * 8760 five-minute periods * $0.20/million
    assert est.io == pytest.approx(1500 * 8760 * 0.0000002)
    assert est.io == pytest.approx(2.628)
    assert est.backup == pytest.approx(1.05)  # 50 GB-month * $0.021
    assert est.total == pytest.approx(404.42 + 10 + 2.628 + 1.05)
    assert est.complete and est.notes == []


def test_io_optimized_uses_io_prices_and_has_no_io_charge():
    usage = ClusterUsage(read_ios_per_5min=1e9, write_ios_per_5min=1e9, backup_billed_bytes=0.0)
    est = estimate_instance_based(cluster("iopt1"), [inst("a"), inst("b")], PRICES, 100 * GIB,
                                  usage)
    assert est.instance == pytest.approx(0.3047 * 730 * 2)  # $444.86 on the pricing page
    assert est.storage == pytest.approx(30.00)
    assert est.io == 0.0
    assert est.backup == 0.0


def test_serverless_instances_use_30_day_average_dcus():
    usage = ClusterUsage(backup_billed_bytes=0.0,
                         dcu_by_instance={"s1": 4.5, "s2": 2.0})
    est = estimate_instance_based(
        cluster("iopt1", min_dcu=1.0),
        [inst("s1", "db.serverless"), inst("s2", "db.serverless"), inst("p")],
        PRICES, 10 * GIB, usage,
    )
    assert est.instance == pytest.approx((4.5 + 2.0) * 730 * 0.0905 + 0.3047 * 730)
    assert est.notes == []


def test_serverless_without_data_falls_back_to_minimum_capacity():
    usage = ClusterUsage(backup_billed_bytes=0.0)
    est = estimate_instance_based(cluster("standard", min_dcu=0.5),
                                  [inst("s1", "db.serverless")], PRICES, 0.0, usage)
    assert est.instance == pytest.approx(0.5 * 730 * 0.0822)
    assert est.notes == ["no DCU data for s1 in 30 days; used minimum capacity 0.5 DCU",
                         "no I/O data in 30 days"]
    assert est.io is None  # standard storage but no I/O data


def test_missing_inputs_leave_categories_unestimated():
    est = estimate_instance_based(cluster(), [inst("x", "db.unknown.huge")], PRICES, None,
                                  ClusterUsage())
    assert (est.instance, est.storage, est.io, est.backup) == (None, None, None, None)
    assert est.total is None and not est.complete
    assert est.notes == ["no price for db.unknown.huge", "no storage size",
                         "no I/O data in 30 days", "no backup data in 30 days"]


def test_cluster_without_instances_costs_storage_only():
    est = estimate_instance_based(cluster("iopt1"), [], PRICES, 10 * GIB,
                                  ClusterUsage(backup_billed_bytes=0.0))
    assert est.instance == 0.0
    assert est.total == pytest.approx(3.0)


def test_total_sums_only_known_parts():
    est = CostEstimate(instance=10.0, storage=None, io=0.0, backup=2.5)
    assert est.total == 12.5 and not est.complete


# --- elastic -----------------------------------------------------------------

ELASTIC = {"shard_count": 2, "shard_instance_count": 2, "shard_capacity": 2}


def test_elastic_matches_aws_pricing_page_example():
    # 2 shards * 2 nodes * 2 vCPUs * 730 h * $0.132 = $770.88; 500 GB * $0.30 = $150
    est = estimate_elastic(ELASTIC, PRICES, 500 * GIB, manual_snapshots=0)
    assert est.instance == pytest.approx(770.88)
    assert est.storage == pytest.approx(150.0)
    assert est.io == 0.0
    assert est.backup == 0.0
    assert est.total == pytest.approx(920.88)
    assert est.notes == []


def test_elastic_manual_snapshots_beyond_free_allowance():
    # 3 snapshots of 100 GB = 300 GB, minus 100 GB free (100% of storage) = 200 GB
    est = estimate_elastic(ELASTIC, PRICES, 100 * GIB, manual_snapshots=3)
    assert est.backup == pytest.approx(200 * 0.021)
    one = estimate_elastic(ELASTIC, PRICES, 100 * GIB, manual_snapshots=1)
    assert one.backup == 0.0  # a single snapshot fits in the free allowance
    assert "assumed to be the current storage size" in est.notes[0]


def test_elastic_missing_inputs():
    est = estimate_elastic({**ELASTIC, "shard_instance_count": None}, DocDBPrices(region="r"),
                           None, manual_snapshots=None)
    assert (est.instance, est.storage, est.backup) == (None, None, None)
    assert est.io == 0.0
    assert est.notes == ["no elastic vCPU price", "no storage size", "could not list snapshots"]


# --- estimate_all wiring -------------------------------------------------------


def test_estimate_all_wires_inputs_to_each_cluster(monkeypatch):
    monkeypatch.setattr(cost, "get_docdb_prices", lambda s, region: PRICES)
    monkeypatch.setattr(cost, "list_clusters", lambda s: [
        {"id": "std", "storage_type": "standard", "serverless_min_dcu": None},
        {"id": "sls", "storage_type": "iopt1", "serverless_min_dcu": 1.0},
    ])
    monkeypatch.setattr(cost, "list_instance_classes", lambda s: {
        "std": [inst("std-1")], "sls": [inst("sls-1", "db.serverless")],
    })
    monkeypatch.setattr(cost, "get_volume_bytes_used",
                        lambda s, ids: {"std": 100 * GIB, "sls": 10 * GIB})
    requested = {}

    def fake_window(session, specs, days):
        requested.update(specs)
        assert days == 30
        return {"backup|std": (50 * GIB, 30), "read|std": (1000.0, 8640),
                "write|std": (500.0, 8640), "backup|sls": (0.0, 30),
                "dcu|sls|sls-1": (3.0, 2592000)}

    monkeypatch.setattr(cost, "get_window_averages", fake_window)
    monkeypatch.setattr(cost, "list_elastic_clusters", lambda s: [
        {"id": "el", "type": "elastic", "arn": "arn:el", "status": "active"},
    ])
    monkeypatch.setattr(cost, "get_elastic_cluster_detail", lambda s, arn: {
        "id": "el", "arn": arn, "resource_id": "x", "shards": [{"id": "s"}], **ELASTIC,
    })
    monkeypatch.setattr(cost, "get_elastic_volume_bytes_used", lambda s, d: {"el": 500 * GIB})
    monkeypatch.setattr(cost, "count_elastic_manual_snapshots", lambda s: {"arn:other": 4})

    class Session:
        region_name = "us-east-1"

    estimates, warnings = estimate_all(Session())
    assert warnings == []
    assert set(estimates) == {("instance-based", "std"), ("instance-based", "sls"),
                              ("elastic", "el")}
    # I/O metrics are only requested for standard storage; DCUs only for serverless
    assert set(requested) == {"backup|std", "read|std", "write|std", "backup|sls",
                              "dcu|sls|sls-1"}
    std = estimates[("instance-based", "std")]
    assert (std.instance, std.storage, std.io, std.backup) == pytest.approx(
        (0.277 * 730, 10.0, 2.628, 1.05))
    sls = estimates[("instance-based", "sls")]
    assert sls.instance == pytest.approx(3.0 * 730 * 0.0905)
    el = estimates[("elastic", "el")]
    assert el.total == pytest.approx(920.88)  # another cluster's snapshots don't count


def test_estimate_all_survives_elastic_failures(monkeypatch):
    monkeypatch.setattr(cost, "get_docdb_prices", lambda s, region: PRICES)
    monkeypatch.setattr(cost, "list_clusters", lambda s: [])

    def boom(*args):
        raise RuntimeError("not available")

    monkeypatch.setattr(cost, "list_elastic_clusters", boom)

    class Session:
        region_name = "us-east-1"

    estimates, warnings = estimate_all(Session())
    assert estimates == {}
    assert warnings == ["could not list elastic clusters: not available"]


def test_estimate_all_without_prices_raises(monkeypatch):
    monkeypatch.setattr(cost, "get_docdb_prices", lambda s, region: DocDBPrices(region=region))

    class Session:
        region_name = "mars-north-1"

    with pytest.raises(ValueError, match="no Amazon DocumentDB prices found for region"):
        estimate_all(Session())
