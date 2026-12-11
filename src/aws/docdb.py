from __future__ import annotations

from typing import Any

import boto3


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
            })
    return clusters


def get_cluster_detail(session: boto3.Session, cluster_id: str) -> dict[str, Any]:
    client = session.client("docdb")
    response = client.describe_db_clusters(DBClusterIdentifier=cluster_id)
    cluster = response["DBClusters"][0]

    param_group = cluster.get("DBClusterParameterGroup", "")
    param_group_status = "unknown"
    for member in cluster.get("DBClusterMembers", []):
        statuses = member.get("DBClusterParameterGroupStatus", "")
        if statuses:
            param_group_status = statuses
            break

    return {
        "id": cluster["DBClusterIdentifier"],
        "status": cluster.get("Status", "unknown"),
        "engine_version": cluster.get("EngineVersion", ""),
        "instance_count": len(cluster.get("DBClusterMembers", [])),
        "storage_type": cluster.get("StorageType", "standard"),
        "parameter_group": param_group,
        "parameter_group_status": param_group_status,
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
            is_writer = False
            # Check cluster membership to determine role
            cluster_resp = inst.get("DBClusterIdentifier", "")
            instances.append({
                "id": inst["DBInstanceIdentifier"],
                "status": inst.get("DBInstanceStatus", "unknown"),
                "instance_class": inst.get("DBInstanceClass", ""),
                "az": inst.get("AvailabilityZone", ""),
                "region": session.region_name or "",
            })

    # Determine roles from cluster membership
    cluster_resp = client.describe_db_clusters(DBClusterIdentifier=cluster_id)
    members = cluster_resp["DBClusters"][0].get("DBClusterMembers", [])
    role_map = {
        m["DBInstanceIdentifier"]: "Writer" if m.get("IsClusterWriter") else "Reader"
        for m in members
    }
    for inst in instances:
        inst["role"] = role_map.get(inst["id"], "Unknown")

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
        "create_time": cluster.get("createTime", ""),
        "shards": shards,
    }
