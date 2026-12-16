from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone

import pytest
from textual.widgets import DataTable, Static

from src.app import ClusterDetailScreen, DocDBApp, ElasticClusterDetailScreen
from src.ui.views import cluster_detail, cluster_list, elastic_cluster_detail
from src.ui.status import TRANSITIONAL_STYLE
from src.ui.views.elastic_cluster_detail import format_elastic_detail

ELASTIC_DETAIL = {
    "id": "beta-elastic",
    "arn": "arn:elastic/beta",
    "resource_id": "beta",
    "region": "us-east-1",
    "status": "active",
    "endpoint": "beta.docdb-elastic.amazonaws.com",
    "port": 27017,
    "admin_user": "admin",
    "auth_type": "PLAIN_TEXT",
    "shard_count": 2,
    "shard_capacity": 4,
    "shard_instance_count": 2,
    "backup_retention": 7,
    "backup_window": "",
    "maintenance_window": "sun:03:00-sun:03:30",
    "kms_key_id": "AWS_OWNED_KMS_KEY",
    "subnet_ids": ["subnet-1", "subnet-2"],
    "security_group_ids": ["sg-1"],
    "create_time": datetime(2026, 1, 1, tzinfo=timezone.utc),
    "shards": [
        {"id": "shard-a", "status": "active", "create_time": "2026-01-01"},
        {"id": "shard-b", "status": "active", "create_time": "2026-01-01"},
    ],
}


def _patch_aws(monkeypatch, elastic_error: Exception | None = None):
    monkeypatch.setattr(cluster_list, "list_clusters", lambda s: [
        {"id": "Zeta", "type": "instance-based", "status": "available",
         "engine_version": "5.0.0", "instance_count": 1,
         "storage_type": "standard", "parameter_group": "default.docdb5.0",
         "parameter_group_status": "in-sync"},
        {"id": "alpha", "type": "instance-based", "status": "available",
         "engine_version": "4.0.0", "instance_count": 3,
         "storage_type": "iopt1", "parameter_group": "default.docdb4.0",
         "parameter_group_status": "pending-reboot"},
    ])

    def fake_elastic(session):
        if elastic_error:
            raise elastic_error
        return [{"id": "beta-elastic", "type": "elastic",
                 "arn": "arn:elastic/beta", "status": "active"}]

    volume_calls = []

    def fake_volume(session, ids):
        volume_calls.append(list(ids))
        return {"alpha": 1234.5 * 1024 ** 3}

    monkeypatch.setattr(cluster_list, "list_elastic_clusters", fake_elastic)
    monkeypatch.setattr(cluster_list, "get_volume_bytes_used", fake_volume)
    monkeypatch.setattr(
        cluster_list, "get_elastic_cluster_detail", lambda s, arn: ELASTIC_DETAIL
    )

    def fake_elastic_volume(session, clusters):
        assert [c["id"] for c in clusters] == ["beta-elastic"]
        return {"beta-elastic": 7022.4 * 1024 ** 3}

    monkeypatch.setattr(cluster_list, "get_elastic_volume_bytes_used", fake_elastic_volume)
    monkeypatch.setattr(
        elastic_cluster_detail, "get_elastic_cluster_detail", lambda s, arn: ELASTIC_DETAIL
    )
    monkeypatch.setattr(elastic_cluster_detail, "get_elastic_shard_metrics", lambda s, c: {
        "shard-a": {"volume_bytes": 1500.25 * 1024 ** 3, "primary_cpu": 12.34,
                    "replica_cpu": 5.0, "replica_lag_ms": 1234.4},
        "shard-b": {"volume_bytes": 2 * 1024 ** 3},  # stopped: no recent CPU/lag
    })
    monkeypatch.setattr(cluster_detail, "get_cluster_detail", lambda s, cid: {
        "id": cid, "status": "available", "engine_version": "4.0.0",
        "instance_count": 0, "storage_type": "standard", "parameter_group": "pg",
        "parameter_group_status": "in-sync", "endpoint": "e", "reader_endpoint": "r",
        "port": 27017,
        "arn": f"arn:aws:rds:us-east-1:123456789012:cluster:{cid}",
        "region": "us-east-1",
        "backup_retention": 7,
        "create_time": datetime(2026, 7, 10, 15, 13, 3, 475000, tzinfo=timezone.utc),
        "serverless_min_dcu": 4.0, "serverless_max_dcu": 256.0,
    })
    monkeypatch.setattr(
        cluster_detail, "get_volume_bytes_used", lambda s, ids: {ids[0]: 1651.3 * 1024 ** 3}
    )
    monkeypatch.setattr(cluster_detail, "list_instances", lambda s, cid: [])
    monkeypatch.setattr(cluster_detail, "get_instance_metrics", lambda s, ids: {})
    return volume_calls


def _row_values(table: DataTable) -> list[list[str]]:
    return [[str(cell) for cell in table.get_row_at(i)] for i in range(table.row_count)]


def test_main_screen_lists_all_clusters_sorted_by_name(monkeypatch):
    volume_calls = _patch_aws(monkeypatch)

    async def run() -> None:
        app = DocDBApp(session=None)
        async with app.run_test() as pilot:
            await pilot.pause()
            rows = _row_values(app.screen.query_one("#cluster-table", DataTable))
            assert [r[0] for r in rows] == ["alpha", "beta-elastic", "Zeta"]
            assert [r[1] for r in rows] == ["Instance-based", "Elastic", "Instance-based"]
            # no start/stop issued yet
            assert [r[3] for r in rows] == ["—"] * 3
            assert rows[0][6] == "1,234.5"
            assert rows[1][2] == "active"
            # elastic: 2 shards * 2 instances per shard, summed shard volume
            assert rows[1][5] == "4"
            assert rows[1][6] == "7,022.4"
            # parameter group status follows the parameter group name
            assert [r[8:10] for r in rows] == [
                ["default.docdb4.0", "pending-reboot"], ["—", "—"],
                ["default.docdb5.0", "in-sync"],
            ]
            table = app.screen.query_one("#cluster-table", DataTable)
            assert [str(c.label) for c in table.columns.values()][8:] == [
                "Parameter Group", "PG Status"]
            assert str(table.get_row_at(0)[9].style) == TRANSITIONAL_STYLE
            errors = [n.message for n in app._notifications if n.severity == "error"]
            assert errors == []

    asyncio.run(run())
    # elastic clusters are not part of the VolumeBytesUsed query
    assert volume_calls == [["alpha", "Zeta"]]


def test_selecting_elastic_cluster_opens_elastic_detail(monkeypatch):
    _patch_aws(monkeypatch)

    async def run() -> None:
        app = DocDBApp(session=None)
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("down", "enter")
            await pilot.pause()
            assert isinstance(app.screen, ElasticClusterDetailScreen)
            info = str(app.screen.query_one("#elastic-cluster-info", Static).content)
            assert "beta-elastic" in info
            assert "beta.docdb-elastic.amazonaws.com:27017" in info
            assert "4 vCPU" in info
            shards = _row_values(app.screen.query_one("#shard-table", DataTable))
            assert [r[0] for r in shards] == ["shard-a", "shard-b"]
            shard_table = app.screen.query_one("#shard-table", DataTable)
            assert [str(c.label) for c in shard_table.columns.values()] == [
                "Shard ID ▲", "Status", "Storage (GB)", "Primary CPU %", "Replica CPU %",
                "Replica Lag (ms)",
            ]
            assert shards[0] == ["shard-a", "active", "1,500.2", "12.3", "5.0", "1,234"]
            assert shards[1] == ["shard-b", "active", "2.0", "—", "—", "—"]
            assert "  Created             2026-01-01 00:00:00 UTC" in info

            await pilot.press("escape")
            await pilot.pause()
            await pilot.press("up", "enter")
            await pilot.pause()
            assert isinstance(app.screen, ClusterDetailScreen)
            assert app.screen.cluster_id == "alpha"
            info = str(app.screen.query_one("#cluster-info", Static).content)
            assert "  Storage (GB)        1,651.3 GB" in info
            lines = info.splitlines()
            assert [re.split(r"\s{2,}", line.strip())[0] for line in lines] == [
                "ARN", "Backup Retention", "Cluster", "Created", "Endpoint", "Engine",
                "Instances", "op secs", "Parameter Group", "Reader Endpoint", "Region",
                "Serverless DCU", "Status", "Storage (GB)", "Storage Type", "Type",
            ]
            assert "  Backup Retention    7 day(s)" in lines
            assert "  Created             2026-07-10 15:13:03 UTC" in lines
            assert "  Serverless DCU      min 4 / max 256" in lines
            assert lines[0] == "  ARN                 arn:aws:rds:us-east-1:123456789012:cluster:alpha"
            assert "  Type                Instance-based" in lines
            assert "  Region              us-east-1" in lines
            assert "  Parameter Group     pg (in-sync)" in lines

    asyncio.run(run())


def test_elastic_error_still_shows_instance_clusters(monkeypatch):
    _patch_aws(monkeypatch, elastic_error=RuntimeError("not supported in region"))

    async def run() -> None:
        app = DocDBApp(session=None)
        async with app.run_test() as pilot:
            await pilot.pause()
            rows = _row_values(app.screen.query_one("#cluster-table", DataTable))
            assert [r[0] for r in rows] == ["alpha", "Zeta"]

    asyncio.run(run())


def test_elastic_detail_failure_shows_dashes(monkeypatch):
    _patch_aws(monkeypatch)

    def boom(session, arn):
        raise RuntimeError("cluster is being deleted")

    monkeypatch.setattr(cluster_list, "get_elastic_cluster_detail", boom)
    monkeypatch.setattr(cluster_list, "get_elastic_volume_bytes_used", lambda s, c: {})

    async def run() -> None:
        app = DocDBApp(session=None)
        async with app.run_test() as pilot:
            await pilot.pause()
            rows = _row_values(app.screen.query_one("#cluster-table", DataTable))
            assert [r[0] for r in rows] == ["alpha", "beta-elastic", "Zeta"]
            assert rows[1][5:7] == ["—", "—"]

    asyncio.run(run())


def test_format_elastic_detail_shows_only_selected_fields_sorted():
    lines = format_elastic_detail(ELASTIC_DETAIL).plain.splitlines()
    assert [re.split(r"\s{2,}", line.strip())[0] for line in lines] == [
        "ARN", "Backup Retention", "Cluster", "Created", "Endpoint",
        "Instances/Shard", "Region", "Shard Capacity", "Shards", "Status", "Type",
    ]
    assert "  Backup Retention    7 day(s)" in lines
    assert "  Region              us-east-1" in lines


def test_format_elastic_detail_handles_missing_values():
    text = format_elastic_detail(
        {**ELASTIC_DETAIL, "shard_instance_count": None, "endpoint": ""}
    ).plain
    assert "  Instances/Shard     —" in text
    assert "  Endpoint            —" in text


def test_format_elastic_detail_colors_transitional_status():
    text = format_elastic_detail({**ELASTIC_DETAIL, "status": "starting"})
    assert [text.plain[s.start:s.end] for s in text.spans if str(s.style) == TRANSITIONAL_STYLE] == [
        "starting",
    ]
    steady = format_elastic_detail(ELASTIC_DETAIL)
    assert [str(s.style) for s in steady.spans] == ["#5FD75F"]  # "active" is green


def test_shard_metrics_error_still_lists_shards(monkeypatch):
    _patch_aws(monkeypatch)

    def boom(session, cluster):
        raise RuntimeError("throttled")

    monkeypatch.setattr(elastic_cluster_detail, "get_elastic_shard_metrics", boom)

    async def run() -> None:
        app = DocDBApp(session=None)
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("down", "enter")
            await pilot.pause()
            shards = _row_values(app.screen.query_one("#shard-table", DataTable))
            assert [r[0] for r in shards] == ["shard-a", "shard-b"]
            assert all(r[2:] == ["—"] * 4 for r in shards)
            assert any("Error loading shard metrics: throttled" in n.message
                       for n in app._notifications)

    asyncio.run(run())


def test_instance_table_new_columns_and_provisioned_cluster(monkeypatch):
    _patch_aws(monkeypatch)
    real_detail = cluster_detail.get_cluster_detail
    monkeypatch.setattr(cluster_detail, "get_cluster_detail", lambda s, cid: {
        **real_detail(s, cid), "serverless_min_dcu": None, "serverless_max_dcu": None,
    })
    monkeypatch.setattr(cluster_detail, "list_instances", lambda s, cid: [
        {"id": "w", "status": "available", "role": "Writer", "az": "a",
         "instance_class": "db.serverless",
         "parameter_group_status": "in-sync"},
        {"id": "rr", "status": "available", "role": "Reader", "az": "b",
         "instance_class": "db.r6g.large",
         "parameter_group_status": "pending-reboot"},
    ])
    monkeypatch.setattr(cluster_detail, "get_instance_metrics", lambda s, ids: {
        "w": {"cpu_percent": 3.21, "connections": 1200, "read_iops": 0.0,
              "write_iops": 9.53, "serverless_dcu": 5.0, "dcu_utilization": 1.953},
        "rr": {"cpu_percent": 1.0, "connections": 2, "replica_lag_ms": 21.8,
               "read_iops": 1234.56, "write_iops": 0.0},
    })

    async def run() -> None:
        app = DocDBApp(session=None)
        async with app.run_test(size=(180, 40)) as pilot:
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            table = app.screen.query_one("#instance-table", DataTable)
            assert [str(c.label) for c in table.columns.values()][:5] == [
                "Instance", "Status", "Role ▲", "AZ", "Instance Class"]
            assert [str(c.label) for c in table.columns.values()][5:] == [
                "PG Status", "CPU %", "Connections", "Replica Lag (ms)", "Read IOPS", "Write IOPS",
                "DCU/Util %",
            ]
            rows = _row_values(table)
            assert rows[0][5:] == ["in-sync", "3.2", "1,200", "—", "0.0", "9.5", "5.0/2.0"]
            assert rows[1][5:] == ["pending-reboot", "1.0", "2", "22", "1,234.6", "0.0", "—"]
            info = str(app.screen.query_one("#cluster-info", Static).content)
            assert "Serverless DCU" not in info

    asyncio.run(run())


def _fail(*args):
    raise RuntimeError("AccessDenied: cloudwatch:GetMetricData")


@pytest.mark.parametrize("failing", ["storage", "instances", "both"])
def test_cloudwatch_failure_keeps_cluster_details_and_instances(monkeypatch, failing):
    _patch_aws(monkeypatch)
    monkeypatch.setattr(cluster_detail, "list_instances", lambda s, cid: [
        {"id": "alpha-1", "status": "available", "role": "Writer", "az": "a",
         "instance_class": "db.r6g.large"},
    ])
    monkeypatch.setattr(cluster_detail, "get_instance_metrics",
                        lambda s, ids: {"alpha-1": {"cpu_percent": 12.5}})
    if failing in ("storage", "both"):
        monkeypatch.setattr(cluster_detail, "get_volume_bytes_used", _fail)
    if failing in ("instances", "both"):
        monkeypatch.setattr(cluster_detail, "get_instance_metrics", _fail)

    async def run() -> None:
        app = DocDBApp(session=None)
        async with app.run_test(size=(180, 40)) as pilot:
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            info = str(app.screen.query_one("#cluster-info", Static).content)
            assert "Error loading cluster" not in info
            assert "  Cluster             alpha" in info.splitlines()
            storage = "—" if failing in ("storage", "both") else "1,651.3 GB"
            assert f"  Storage (GB)        {storage}" in info.splitlines()

            rows = _row_values(app.screen.query_one("#instance-table", DataTable))
            assert [r[:5] for r in rows] == [
                ["alpha-1", "available", "Writer", "a", "db.r6g.large"]]
            assert rows[0][5] == "—"  # no parameter group status given
            cpu = "—" if failing in ("instances", "both") else "12.5"
            assert rows[0][6] == cpu

            errors = [n.message for n in app._notifications if n.severity == "error"]
            expected = []
            if failing in ("storage", "both"):
                expected.append(
                    "Error loading storage metrics: AccessDenied: cloudwatch:GetMetricData")
            if failing in ("instances", "both"):
                expected.append(
                    "Error loading instance metrics: AccessDenied: cloudwatch:GetMetricData")
            assert errors == expected

    asyncio.run(run())
