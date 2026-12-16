from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Optional

import boto3


IN_SYNC = "in-sync"


def cluster_parameter_group_status(members: list[dict[str, Any]]) -> str:
    """One cluster parameter group status from its members' statuses.

    "in-sync" only when every instance is; otherwise the out-of-sync statuses
    (e.g. "pending-reboot"). "—" when the cluster has no instances.
    """
    statuses = {m["DBClusterParameterGroupStatus"] for m in members
                if m.get("DBClusterParameterGroupStatus")}
    if not statuses:
        return "—"
    pending = sorted(statuses - {IN_SYNC})
    return ", ".join(pending) if pending else IN_SYNC


def list_clusters(session: boto3.Session) -> list[dict[str, Any]]:
    client = session.client("docdb")
    clusters = []
    paginator = client.get_paginator("describe_db_clusters")
    # the docdb API also returns Neptune/RDS clusters unless filtered by engine
    for page in paginator.paginate(Filters=[{"Name": "engine", "Values": ["docdb"]}]):
        for cluster in page["DBClusters"]:
            clusters.append({
                "id": cluster["DBClusterIdentifier"],
                "type": "instance-based",
                "status": cluster.get("Status", "unknown"),
                "engine_version": cluster.get("EngineVersion", ""),
                "instance_count": len(cluster.get("DBClusterMembers", [])),
                "storage_type": cluster.get("StorageType", "standard"),
                "parameter_group": cluster.get("DBClusterParameterGroup", ""),
                "parameter_group_status": cluster_parameter_group_status(
                    cluster.get("DBClusterMembers", [])
                ),
                "serverless_min_dcu": cluster.get(
                    "ServerlessV2ScalingConfiguration", {}
                ).get("MinCapacity"),
            })
    return clusters


def list_instance_classes(session: boto3.Session) -> dict[str, list[dict[str, str]]]:
    """Map cluster id -> [{"id", "instance_class"}] for every DocumentDB instance."""
    client = session.client("docdb")
    by_cluster: dict[str, list[dict[str, str]]] = {}
    paginator = client.get_paginator("describe_db_instances")
    for page in paginator.paginate(Filters=[{"Name": "engine", "Values": ["docdb"]}]):
        for inst in page["DBInstances"]:
            by_cluster.setdefault(inst.get("DBClusterIdentifier", ""), []).append({
                "id": inst["DBInstanceIdentifier"],
                "instance_class": inst["DBInstanceClass"],
            })
    return by_cluster


def get_cluster_detail(session: boto3.Session, cluster_id: str) -> dict[str, Any]:
    client = session.client("docdb")
    response = client.describe_db_clusters(DBClusterIdentifier=cluster_id)
    cluster = response["DBClusters"][0]

    # only present on clusters configured for serverless instances
    scaling = cluster.get("ServerlessV2ScalingConfiguration", {})
    return {
        "id": cluster["DBClusterIdentifier"],
        "arn": cluster.get("DBClusterArn", ""),
        # the API is regional: the cluster is in the session's region
        "region": session.region_name or "",
        "backup_retention": cluster.get("BackupRetentionPeriod"),
        "create_time": cluster.get("ClusterCreateTime"),
        "serverless_min_dcu": scaling.get("MinCapacity"),
        "serverless_max_dcu": scaling.get("MaxCapacity"),
        "status": cluster.get("Status", "unknown"),
        "engine_version": cluster.get("EngineVersion", ""),
        "instance_count": len(cluster.get("DBClusterMembers", [])),
        "storage_type": cluster.get("StorageType", "standard"),
        "parameter_group": cluster.get("DBClusterParameterGroup", ""),
        "parameter_group_status": cluster_parameter_group_status(
            cluster.get("DBClusterMembers", [])
        ),
        "endpoint": cluster.get("Endpoint", ""),
        "reader_endpoint": cluster.get("ReaderEndpoint", ""),
        "port": cluster.get("Port", 27017),
    }


def list_instances(session: boto3.Session, cluster_id: str) -> list[dict[str, Any]]:
    client = session.client("docdb")
    instances = []
    paginator = client.get_paginator("describe_db_instances")
    for page in paginator.paginate(
        Filters=[{"Name": "db-cluster-id", "Values": [cluster_id]}]
    ):
        for inst in page["DBInstances"]:
            instances.append({
                "id": inst["DBInstanceIdentifier"],
                "status": inst.get("DBInstanceStatus", "unknown"),
                "instance_class": inst.get("DBInstanceClass", ""),
                "az": inst.get("AvailabilityZone", ""),
            })

    # role and parameter group status come from cluster membership
    cluster_resp = client.describe_db_clusters(DBClusterIdentifier=cluster_id)
    members = {
        m["DBInstanceIdentifier"]: m
        for m in cluster_resp["DBClusters"][0].get("DBClusterMembers", [])
    }
    for inst in instances:
        member = members.get(inst["id"])
        if member is None:
            inst["role"] = "Unknown"
            inst["parameter_group_status"] = "—"
        else:
            inst["role"] = "Writer" if member.get("IsClusterWriter") else "Reader"
            inst["parameter_group_status"] = member.get("DBClusterParameterGroupStatus") or "—"

    return instances


def list_elastic_clusters(session: boto3.Session) -> list[dict[str, Any]]:
    """List DocumentDB elastic clusters (name, ARN, status)."""
    client = session.client("docdb-elastic")
    clusters = []
    paginator = client.get_paginator("list_clusters")
    for page in paginator.paginate():
        for cluster in page.get("clusters", []):
            clusters.append({
                "id": cluster["clusterName"],
                "type": "elastic",
                "arn": cluster["clusterArn"],
                "status": cluster.get("status", "unknown").lower(),
            })
    return clusters


def _parse_iso_time(value: str) -> Optional[datetime]:
    """Parse the ISO 8601 strings the elastic API uses, e.g. "2026-12-02T17:57:27.277Z"."""
    value = value.replace("Z", "+00:00")
    # Python 3.9's fromisoformat only accepts 3 or 6 fractional digits
    value = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6].ljust(6, "0"), value)
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def get_elastic_cluster_detail(session: boto3.Session, cluster_arn: str) -> dict[str, Any]:
    """Return configuration and shard details for one elastic cluster."""
    client = session.client("docdb-elastic")
    cluster = client.get_cluster(clusterArn=cluster_arn)["cluster"]
    shards = sorted(
        (
            {
                "id": shard["shardId"],
                "status": shard.get("status", "unknown").lower(),
                "create_time": shard.get("createTime", ""),
            }
            for shard in cluster.get("shards", [])
        ),
        key=lambda s: s["id"],
    )
    return {
        "id": cluster["clusterName"],
        "arn": cluster["clusterArn"],
        # CloudWatch identifies elastic clusters by the ID at the end of the ARN
        "resource_id": cluster["clusterArn"].rsplit("/", 1)[-1],
        # the API is regional: the cluster is in the session's region
        "region": session.region_name or "",
        "status": cluster.get("status", "unknown").lower(),
        "endpoint": cluster.get("clusterEndpoint", ""),
        "port": 27017,
        "admin_user": cluster.get("adminUserName", ""),
        "auth_type": cluster.get("authType", ""),
        "shard_count": cluster.get("shardCount", 0),
        "shard_capacity": cluster.get("shardCapacity", 0),
        "shard_instance_count": cluster.get("shardInstanceCount"),
        "backup_retention": cluster.get("backupRetentionPeriod"),
        "backup_window": cluster.get("preferredBackupWindow", ""),
        "maintenance_window": cluster.get("preferredMaintenanceWindow", ""),
        "kms_key_id": cluster.get("kmsKeyId", ""),
        "subnet_ids": cluster.get("subnetIds", []),
        "security_group_ids": cluster.get("vpcSecurityGroupIds", []),
        "create_time": _parse_iso_time(cluster.get("createTime", "")),
        "shards": shards,
    }


def get_cluster_status(session: boto3.Session, cluster: dict[str, Any]) -> str:
    """Fetch the current status of a cluster ({"type", "id", "arn"}) from AWS."""
    if cluster["type"] == "elastic":
        client = session.client("docdb-elastic")
        response = client.get_cluster(clusterArn=cluster["arn"])
        return response["cluster"].get("status", "unknown").lower()
    client = session.client("docdb")
    response = client.describe_db_clusters(DBClusterIdentifier=cluster["id"])
    return response["DBClusters"][0].get("Status", "unknown")


def get_cluster_state(
    session: boto3.Session, cluster: dict[str, Any]
) -> tuple[str, dict[str, str]]:
    """Live status of a cluster ({"type", "id", "arn"}) and of each of its members.

    Members are instances (instance-based) or shards (elastic), as id -> status.
    """
    if cluster["type"] == "elastic":
        response = session.client("docdb-elastic").get_cluster(clusterArn=cluster["arn"])
        detail = response["cluster"]
        shards = {
            shard["shardId"]: shard.get("status", "unknown").lower()
            for shard in detail.get("shards", [])
        }
        return detail.get("status", "unknown").lower(), shards
    client = session.client("docdb")
    status = client.describe_db_clusters(
        DBClusterIdentifier=cluster["id"]
    )["DBClusters"][0].get("Status", "unknown")
    instances = {}
    paginator = client.get_paginator("describe_db_instances")
    for page in paginator.paginate(
        Filters=[{"Name": "db-cluster-id", "Values": [cluster["id"]]}]
    ):
        for inst in page["DBInstances"]:
            instances[inst["DBInstanceIdentifier"]] = inst.get("DBInstanceStatus", "unknown")
    return status, instances


def start_cluster(session: boto3.Session, cluster: dict[str, Any]) -> None:
    """Start a stopped cluster."""
    if cluster["type"] == "elastic":
        session.client("docdb-elastic").start_cluster(clusterArn=cluster["arn"])
    else:
        session.client("docdb").start_db_cluster(DBClusterIdentifier=cluster["id"])


def stop_cluster(session: boto3.Session, cluster: dict[str, Any]) -> None:
    """Stop a running cluster."""
    if cluster["type"] == "elastic":
        session.client("docdb-elastic").stop_cluster(clusterArn=cluster["arn"])
    else:
        session.client("docdb").stop_db_cluster(DBClusterIdentifier=cluster["id"])


def get_instance_status(session: boto3.Session, instance_id: str) -> str:
    """Fetch the current status of an instance from AWS."""
    client = session.client("docdb")
    response = client.describe_db_instances(DBInstanceIdentifier=instance_id)
    return response["DBInstances"][0].get("DBInstanceStatus", "unknown")


def reboot_instance(session: boto3.Session, instance_id: str) -> None:
    """Reboot an available instance (no forced failover)."""
    session.client("docdb").reboot_db_instance(DBInstanceIdentifier=instance_id)


def count_elastic_manual_snapshots(session: boto3.Session) -> dict[str, int]:
    """Map elastic cluster ARN -> number of manual snapshots."""
    client = session.client("docdb-elastic")
    counts: dict[str, int] = {}
    paginator = client.get_paginator("list_cluster_snapshots")
    for page in paginator.paginate(snapshotType="manual"):
        for snapshot in page.get("snapshots", []):
            counts[snapshot["clusterArn"]] = counts.get(snapshot["clusterArn"], 0) + 1
    return counts
