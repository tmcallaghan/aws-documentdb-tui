from __future__ import annotations

import asyncio

from textual.widgets import DataTable, Static

from src.app import ClusterDetailScreen, DocDBApp, ElasticClusterDetailScreen
from src.ui.views import cluster_detail, cluster_list, elastic_cluster_detail
from src.ui.views.elastic_cluster_detail import format_elastic_detail

ELASTIC_DETAIL = {
    "id": "beta-elastic",
    "arn": "arn:elastic/beta",
    "resource_id": "beta",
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
    "create_time": "2026-01-01T00:00:00Z",
    "shards": [
        {"id": "shard-a", "status": "active", "create_time": "2026-01-01"},
        {"id": "shard-b", "status": "active", "create_time": "2026-01-01"},
    ],
}


def _patch_aws(monkeypatch, elastic_error: Exception | None = None):
    monkeypatch.setattr(cluster_list, "list_clusters", lambda s: [
        {"id": "Zeta", "type": "instance-based", "status": "available",
         "engine_version": "5.0.0", "instance_count": 1,
         "storage_type": "standard", "parameter_group": "default.docdb5.0"},
        {"id": "alpha", "type": "instance-based", "status": "available",
         "engine_version": "4.0.0", "instance_count": 3,
         "storage_type": "iopt1", "parameter_group": "default.docdb4.0"},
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
    monkeypatch.setattr(cluster_detail, "get_cluster_detail", lambda s, cid: {
        "id": cid, "status": "available", "engine_version": "4.0.0",
        "instance_count": 0, "storage_type": "standard", "parameter_group": "pg",
        "parameter_group_status": "in-sync", "endpoint": "e", "reader_endpoint": "r",
        "port": 27017,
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
            assert rows[0][5] == "1,234.5"
            assert rows[1][2] == "active"
            # elastic: 2 shards * 2 instances per shard, summed shard volume
            assert rows[1][4] == "4"
            assert rows[1][5] == "7,022.4"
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

            await pilot.press("escape")
            await pilot.pause()
            await pilot.press("up", "enter")
            await pilot.pause()
            assert isinstance(app.screen, ClusterDetailScreen)
            assert app.screen.cluster_id == "alpha"
            info = str(app.screen.query_one("#cluster-info", Static).content)
            assert "Storage (GB):     1,651.3 GB" in info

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
            assert rows[1][4:6] == ["—", "—"]

    asyncio.run(run())


def test_format_elastic_detail_handles_missing_values():
    text = format_elastic_detail(ELASTIC_DETAIL)
    assert "  Backup Window:    —" in text
    assert "  Backup Retention: 7 day(s)" in text
    assert "  Subnets:          subnet-1, subnet-2" in text
