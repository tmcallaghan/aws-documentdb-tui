from __future__ import annotations

from datetime import datetime, timezone

import boto3
from botocore.stub import Stubber

from src.aws.docdb import (
    cluster_parameter_group_status,
    count_elastic_manual_snapshots,
    list_instances,
    list_instance_classes,
    get_cluster_detail,
    get_elastic_cluster_detail,
    list_clusters,
    list_elastic_clusters,
)

ARN = "arn:aws:docdb-elastic:us-east-1:123456789012:cluster/abc"


class FakeSession:
    """Session stand-in that hands out pre-stubbed clients."""

    region_name = "us-east-1"

    def __init__(self, clients: dict) -> None:
        self._clients = clients

    def client(self, name: str):
        return self._clients[name]


def _client(service: str):
    return boto3.client(
        service,
        region_name="us-east-1",
        aws_access_key_id="x",
        aws_secret_access_key="x",
    )


def test_list_clusters_filters_docdb_and_marks_instance_based():
    client = _client("docdb")
    with Stubber(client) as stub:
        stub.add_response("describe_db_clusters", {"DBClusters": [{
            "DBClusterIdentifier": "prod",
            "Status": "available",
            "EngineVersion": "5.0.0",
            "DBClusterMembers": [{"DBInstanceIdentifier": "prod-1"}],
        }]}, {"Filters": [{"Name": "engine", "Values": ["docdb"]}]})
        clusters = list_clusters(FakeSession({"docdb": client}))
    assert clusters[0]["id"] == "prod"
    assert clusters[0]["type"] == "instance-based"
    assert clusters[0]["instance_count"] == 1


def test_list_elastic_clusters_paginates():
    client = _client("docdb-elastic")
    with Stubber(client) as stub:
        stub.add_response(
            "list_clusters",
            {"clusters": [{"clusterName": "e1", "clusterArn": ARN, "status": "ACTIVE"}],
             "nextToken": "t"},
        )
        stub.add_response(
            "list_clusters",
            {"clusters": [{"clusterName": "e2", "clusterArn": ARN + "2", "status": "CREATING"}]},
            {"nextToken": "t"},
        )
        clusters = list_elastic_clusters(FakeSession({"docdb-elastic": client}))
    assert [c["id"] for c in clusters] == ["e1", "e2"]
    assert all(c["type"] == "elastic" for c in clusters)
    assert clusters[1]["arn"] == ARN + "2"
    assert clusters[1]["status"] == "creating"


def test_get_elastic_cluster_detail():
    client = _client("docdb-elastic")
    with Stubber(client) as stub:
        stub.add_response("get_cluster", {"cluster": {
            "clusterName": "e1",
            "clusterArn": ARN,
            "status": "ACTIVE",
            "clusterEndpoint": "e1.us-east-1.docdb-elastic.amazonaws.com",
            "adminUserName": "admin",
            "authType": "PLAIN_TEXT",
            "createTime": "2026-01-01T00:00:00.277Z",
            "kmsKeyId": "AWS_OWNED_KMS_KEY",
            "preferredMaintenanceWindow": "sun:03:00-sun:03:30",
            "shardCapacity": 2,
            "shardCount": 2,
            "shardInstanceCount": 2,
            "backupRetentionPeriod": 7,
            "subnetIds": ["subnet-1"],
            "vpcSecurityGroupIds": ["sg-1"],
            "shards": [
                {"shardId": "s2", "status": "ACTIVE", "createTime": "t"},
                {"shardId": "s1", "status": "ACTIVE", "createTime": "t"},
            ],
        }}, {"clusterArn": ARN})
        detail = get_elastic_cluster_detail(FakeSession({"docdb-elastic": client}), ARN)
    assert detail["id"] == "e1"
    assert detail["resource_id"] == "abc"
    assert detail["region"] == "us-east-1"
    assert detail["create_time"] == datetime(2026, 1, 1, 0, 0, 0, 277000, tzinfo=timezone.utc)
    assert detail["status"] == "active"
    assert {s["status"] for s in detail["shards"]} == {"active"}
    assert detail["shard_count"] == 2
    assert detail["backup_retention"] == 7
    assert detail["backup_window"] == ""
    assert [s["id"] for s in detail["shards"]] == ["s1", "s2"]


def test_get_cluster_detail_includes_arn_backup_created_and_scaling():
    client = _client("docdb")
    created = datetime(2026, 7, 10, 15, 13, 3, tzinfo=timezone.utc)
    arn = "arn:aws:rds:us-east-1:123456789012:cluster:prod"
    with Stubber(client) as stub:
        stub.add_response("describe_db_clusters", {"DBClusters": [{
            "DBClusterIdentifier": "prod", "DBClusterArn": arn, "Status": "available",
            "BackupRetentionPeriod": 7, "ClusterCreateTime": created,
            "ServerlessV2ScalingConfiguration": {"MinCapacity": 0.5, "MaxCapacity": 64.0},
        }]}, {"DBClusterIdentifier": "prod"})
        stub.add_response("describe_db_clusters", {"DBClusters": [{
            "DBClusterIdentifier": "prov", "Status": "available",
        }]}, {"DBClusterIdentifier": "prov"})
        session = FakeSession({"docdb": client})
        detail = get_cluster_detail(session, "prod")
        provisioned = get_cluster_detail(session, "prov")
    assert detail["arn"] == arn
    assert detail["region"] == "us-east-1"
    assert detail["backup_retention"] == 7
    assert detail["create_time"] == created
    assert (detail["serverless_min_dcu"], detail["serverless_max_dcu"]) == (0.5, 64.0)
    assert (provisioned["serverless_min_dcu"], provisioned["serverless_max_dcu"]) == (None, None)


def test_list_clusters_includes_serverless_minimum():
    client = _client("docdb")
    with Stubber(client) as stub:
        stub.add_response("describe_db_clusters", {"DBClusters": [
            {"DBClusterIdentifier": "sls",
             "ServerlessV2ScalingConfiguration": {"MinCapacity": 0.5, "MaxCapacity": 8.0}},
            {"DBClusterIdentifier": "prov"},
        ]}, {"Filters": [{"Name": "engine", "Values": ["docdb"]}]})
        clusters = list_clusters(FakeSession({"docdb": client}))
    assert [c["serverless_min_dcu"] for c in clusters] == [0.5, None]


def test_list_instance_classes_groups_by_cluster():
    client = _client("docdb")
    with Stubber(client) as stub:
        stub.add_response("describe_db_instances", {"DBInstances": [
            {"DBInstanceIdentifier": "a-1", "DBClusterIdentifier": "a",
             "DBInstanceClass": "db.r6g.large"},
            {"DBInstanceIdentifier": "a-2", "DBClusterIdentifier": "a",
             "DBInstanceClass": "db.serverless"},
            {"DBInstanceIdentifier": "b-1", "DBClusterIdentifier": "b",
             "DBInstanceClass": "db.t4g.medium"},
        ]}, {"Filters": [{"Name": "engine", "Values": ["docdb"]}]})
        result = list_instance_classes(FakeSession({"docdb": client}))
    assert result == {
        "a": [{"id": "a-1", "instance_class": "db.r6g.large"},
              {"id": "a-2", "instance_class": "db.serverless"}],
        "b": [{"id": "b-1", "instance_class": "db.t4g.medium"}],
    }


def test_count_elastic_manual_snapshots():
    client = _client("docdb-elastic")
    snap = {"snapshotArn": "s", "snapshotName": "n", "snapshotCreationTime": "t",
            "status": "ACTIVE"}
    with Stubber(client) as stub:
        stub.add_response("list_cluster_snapshots", {"snapshots": [
            {**snap, "clusterArn": "arn:a"}, {**snap, "clusterArn": "arn:a"},
            {**snap, "clusterArn": "arn:b"},
        ]}, {"snapshotType": "manual"})
        counts = count_elastic_manual_snapshots(FakeSession({"docdb-elastic": client}))
    assert counts == {"arn:a": 2, "arn:b": 1}


def test_cluster_parameter_group_status_aggregates_members():
    def m(status):
        return {"DBInstanceIdentifier": "i", "DBClusterParameterGroupStatus": status}

    assert cluster_parameter_group_status([]) == "—"
    assert cluster_parameter_group_status([m("in-sync"), m("in-sync")]) == "in-sync"
    assert cluster_parameter_group_status([m("in-sync"), m("pending-reboot")]) == "pending-reboot"
    assert cluster_parameter_group_status(
        [m("pending-reboot"), m("applying"), m("in-sync")]) == "applying, pending-reboot"


def test_list_clusters_includes_parameter_group_status():
    client = _client("docdb")
    with Stubber(client) as stub:
        stub.add_response("describe_db_clusters", {"DBClusters": [
            {"DBClusterIdentifier": "a", "DBClusterParameterGroup": "pg",
             "DBClusterMembers": [
                 {"DBInstanceIdentifier": "a-1", "DBClusterParameterGroupStatus": "in-sync"},
                 {"DBInstanceIdentifier": "a-2",
                  "DBClusterParameterGroupStatus": "pending-reboot"}]},
            {"DBClusterIdentifier": "empty"},
        ]}, {"Filters": [{"Name": "engine", "Values": ["docdb"]}]})
        clusters = list_clusters(FakeSession({"docdb": client}))
    assert [c["parameter_group_status"] for c in clusters] == ["pending-reboot", "—"]


def test_list_instances_includes_role_and_parameter_group_status():
    client = _client("docdb")
    with Stubber(client) as stub:
        stub.add_response("describe_db_instances", {"DBInstances": [
            {"DBInstanceIdentifier": "a-1", "DBInstanceClass": "db.r6g.large"},
            {"DBInstanceIdentifier": "a-2", "DBInstanceClass": "db.r6g.large"},
            {"DBInstanceIdentifier": "a-3", "DBInstanceClass": "db.r6g.large"},
        ]}, {"Filters": [{"Name": "db-cluster-id", "Values": ["a"]}]})
        stub.add_response("describe_db_clusters", {"DBClusters": [{
            "DBClusterIdentifier": "a",
            "DBClusterMembers": [
                {"DBInstanceIdentifier": "a-1", "IsClusterWriter": True,
                 "DBClusterParameterGroupStatus": "in-sync"},
                {"DBInstanceIdentifier": "a-2", "IsClusterWriter": False,
                 "DBClusterParameterGroupStatus": "pending-reboot"},
            ],
        }]}, {"DBClusterIdentifier": "a"})
        instances = list_instances(FakeSession({"docdb": client}), "a")
    assert [(i["role"], i["parameter_group_status"]) for i in instances] == [
        ("Writer", "in-sync"), ("Reader", "pending-reboot"), ("Unknown", "—"),
    ]
