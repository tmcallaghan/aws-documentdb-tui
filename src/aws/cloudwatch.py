from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import boto3


def get_volume_bytes_used(session: boto3.Session, cluster_ids: list[str]) -> dict[str, float]:
    """Returns a mapping of cluster_id -> volume bytes used (latest value)."""
    if not cluster_ids:
        return {}

    client = session.client("cloudwatch")
    now = datetime.now(timezone.utc)
    start = now - timedelta(hours=6)

    queries = []
    for i, cluster_id in enumerate(cluster_ids):
        queries.append({
            "Id": f"m{i}",
            "MetricStat": {
                "Metric": {
                    "Namespace": "AWS/DocDB",
                    "MetricName": "VolumeBytesUsed",
                    "Dimensions": [
                        {"Name": "DBClusterIdentifier", "Value": cluster_id},
                    ],
                },
                "Period": 300,
                "Stat": "Average",
            },
        })

    result = {}
    # GetMetricData accepts max 500 queries per call
    for batch_start in range(0, len(queries), 500):
        batch = queries[batch_start : batch_start + 500]
        response = client.get_metric_data(
            MetricDataQueries=batch,
            StartTime=start,
            EndTime=now,
        )
        for metric in response["MetricDataResults"]:
            idx = int(metric["Id"][1:])
            cluster_id = cluster_ids[batch_start + idx]
            if metric["Values"]:
                result[cluster_id] = metric["Values"][0]

    return result


# metric name -> key in the per-instance result
INSTANCE_METRICS = {
    "CPUUtilization": "cpu_percent",
    "DatabaseConnections": "connections",
    "DBInstanceReplicaLag": "replica_lag_ms",
    "ReadIOPS": "read_iops",
    "WriteIOPS": "write_iops",
    "ServerlessDatabaseCapacity": "serverless_dcu",
    "DCUUtilization": "dcu_utilization",
}


def get_instance_metrics(
    session: boto3.Session, instance_ids: list[str]
) -> dict[str, dict[str, Any]]:
    """Returns instance_id -> latest value (last hour) for each INSTANCE_METRICS key.

    Missing values are omitted (e.g. replica lag on the writer, DCUs on
    provisioned instances); "connections" is an int.
    """
    if not instance_ids:
        return {}

    queries = []
    targets: dict[str, tuple[str, str]] = {}  # query id -> (instance id, result key)
    for i, instance_id in enumerate(instance_ids):
        for j, (metric, key) in enumerate(INSTANCE_METRICS.items()):
            query_id = f"m{i}_{j}"
            targets[query_id] = (instance_id, key)
            queries.append({
                "Id": query_id,
                "MetricStat": {
                    "Metric": {
                        "Namespace": "AWS/DocDB",
                        "MetricName": metric,
                        "Dimensions": [
                            {"Name": "DBInstanceIdentifier", "Value": instance_id},
                        ],
                    },
                    "Period": 300,
                    "Stat": "Average",
                },
            })

    now = datetime.now(timezone.utc)
    latest = _latest_values(
        session.client("cloudwatch"), queries, now - timedelta(hours=1), now
    )
    result: dict[str, dict[str, Any]] = {iid: {} for iid in instance_ids}
    for query_id, value in latest.items():
        instance_id, key = targets[query_id]
        result[instance_id][key] = int(value) if key == "connections" else value
    return result

def _metric_values(
    client: Any, queries: list[dict[str, Any]], start: datetime, end: datetime
) -> dict[str, list[float]]:
    """Run GetMetricData (batched, paginated); query id -> values, newest first."""
    values: dict[str, list[float]] = {}
    for batch_start in range(0, len(queries), 500):
        kwargs: dict[str, Any] = {
            "MetricDataQueries": queries[batch_start : batch_start + 500],
            "StartTime": start,
            "EndTime": end,
            "ScanBy": "TimestampDescending",
        }
        while True:
            response = client.get_metric_data(**kwargs)
            for metric in response["MetricDataResults"]:
                # pages continue in timestamp order, so appending keeps newest first
                values.setdefault(metric["Id"], []).extend(metric["Values"])
            if not response.get("NextToken"):
                break
            kwargs["NextToken"] = response["NextToken"]
    return values


def _latest_values(
    client: Any, queries: list[dict[str, Any]], start: datetime, end: datetime
) -> dict[str, float]:
    """Run GetMetricData and return query id -> newest value (ids without data omitted)."""
    return {
        query_id: values[0]
        for query_id, values in _metric_values(client, queries, start, end).items()
        if values
    }


def get_window_averages(
    session: boto3.Session,
    metrics: dict[str, tuple[str, str, list[dict[str, str]]]],
    days: int = 30,
) -> dict[str, tuple[float, int]]:
    """Average of every raw sample over the last `days` days.

    `metrics` maps a caller key to (namespace, metric name, dimensions).
    Returns key -> (average, sample count); keys without samples are omitted.
    Daily Sum and SampleCount are combined, so the average weights each
    sample equally even when some days are partial or missing.
    """
    queries = []
    for i, (namespace, metric, dimensions) in enumerate(metrics.values()):
        for stat in ("Sum", "SampleCount"):
            queries.append({
                "Id": f"w{i}_{stat.lower()}",
                "MetricStat": {
                    "Metric": {
                        "Namespace": namespace,
                        "MetricName": metric,
                        "Dimensions": dimensions,
                    },
                    "Period": 86400,
                    "Stat": stat,
                },
            })
    if not queries:
        return {}

    now = datetime.now(timezone.utc)
    values = _metric_values(
        session.client("cloudwatch"), queries, now - timedelta(days=days), now
    )
    result: dict[str, tuple[float, int]] = {}
    for i, key in enumerate(metrics):
        count = int(sum(values.get(f"w{i}_samplecount", [])))
        if count:
            result[key] = (sum(values.get(f"w{i}_sum", [])) / count, count)
    return result

def _shard_query(
    query_id: str, cluster: dict[str, Any], shard_id: str, metric: str, period: int
) -> dict[str, Any]:
    return {
        "Id": query_id,
        "MetricStat": {
            "Metric": {
                "Namespace": "AWS/DocDB-Elastic",
                "MetricName": metric,
                "Dimensions": [
                    {"Name": "ClusterName", "Value": cluster["id"]},
                    {"Name": "ClusterId", "Value": cluster["resource_id"]},
                    {"Name": "ShardId", "Value": shard_id},
                ],
            },
            "Period": period,
            "Stat": "Average",
        },
    }


# stopped elastic clusters stop publishing metrics; volume size doesn't change
# while stopped, so look back far enough to find the last value
VOLUME_LOOKBACK = timedelta(days=14)


def get_elastic_volume_bytes_used(
    session: boto3.Session, clusters: list[dict[str, Any]]
) -> dict[str, float]:
    """Returns cluster name -> sum of the latest VolumeBytesUsed of each shard.

    Each cluster dict needs "id" (name), "resource_id" and "shards" (list of
    {"id": ...}).
    """
    queries = []
    owners: dict[str, str] = {}
    for cluster in clusters:
        for shard in cluster["shards"]:
            query_id = f"v{len(queries)}"
            owners[query_id] = cluster["id"]
            queries.append(_shard_query(query_id, cluster, shard["id"], "VolumeBytesUsed", 3600))
    if not queries:
        return {}

    now = datetime.now(timezone.utc)
    latest = _latest_values(session.client("cloudwatch"), queries, now - VOLUME_LOOKBACK, now)
    totals: dict[str, float] = {}
    for query_id, value in latest.items():
        name = owners[query_id]
        totals[name] = totals.get(name, 0.0) + value
    return totals


# metric name -> key in the per-shard result
SHARD_ACTIVITY_METRICS = {
    "PrimaryInstanceCPUUtilization": "primary_cpu",
    "ReplicaInstanceCPUUtilization": "replica_cpu",
    "DBInstanceReplicaLag": "replica_lag_ms",
}


def get_elastic_shard_metrics(
    session: boto3.Session, cluster: dict[str, Any]
) -> dict[str, dict[str, float]]:
    """Returns shard id -> {volume_bytes, primary_cpu, replica_cpu, replica_lag_ms}.

    CPU and replica lag use the last hour, so they are absent for stopped
    clusters; volume uses the 14-day lookback. Missing values are omitted.
    """
    shard_ids = [shard["id"] for shard in cluster["shards"]]
    if not shard_ids:
        return {}

    volume_queries = []
    activity_queries = []
    targets: dict[str, tuple[str, str]] = {}  # query id -> (shard id, result key)
    for i, shard_id in enumerate(shard_ids):
        query_id = f"vol{i}"
        targets[query_id] = (shard_id, "volume_bytes")
        volume_queries.append(_shard_query(query_id, cluster, shard_id, "VolumeBytesUsed", 3600))
        for j, (metric, key) in enumerate(SHARD_ACTIVITY_METRICS.items()):
            query_id = f"act{i}_{j}"
            targets[query_id] = (shard_id, key)
            activity_queries.append(_shard_query(query_id, cluster, shard_id, metric, 300))

    client = session.client("cloudwatch")
    now = datetime.now(timezone.utc)
    latest = _latest_values(client, volume_queries, now - VOLUME_LOOKBACK, now)
    latest.update(_latest_values(client, activity_queries, now - timedelta(hours=1), now))

    result: dict[str, dict[str, float]] = {shard_id: {} for shard_id in shard_ids}
    for query_id, value in latest.items():
        shard_id, key = targets[query_id]
        result[shard_id][key] = value
    return result
