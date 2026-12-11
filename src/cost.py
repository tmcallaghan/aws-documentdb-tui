"""Estimated monthly cost of DocumentDB clusters from list prices and CloudWatch usage.

Assumptions (also shown to the user):
- A month is 730 hours, the convention AWS pricing examples use.
- Clusters are priced as currently deployed and running all month, even if
  they are stopped right now.
- On-demand list prices only: no reserved instances, savings plans, free
  tier, CPU credits (t3/t4g), extended support, data transfer or global
  cluster replicated writes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import boto3

from src.aws.cloudwatch import (
    get_elastic_volume_bytes_used,
    get_volume_bytes_used,
    get_window_averages,
)
from src.aws.docdb import (
    count_elastic_manual_snapshots,
    get_elastic_cluster_detail,
    list_clusters,
    list_elastic_clusters,
    list_instance_classes,
)
from src.aws.pricing import DocDBPrices, get_docdb_prices

HOURS_PER_MONTH = 730
# VolumeReadIOPs/VolumeWriteIOPs report the billed I/Os of each 5-minute period
FIVE_MINUTE_PERIODS_PER_MONTH = HOURS_PER_MONTH * 12
GIB = 1024 ** 3
USAGE_DAYS = 30
SERVERLESS_CLASS = "db.serverless"


@dataclass
class CostEstimate:
    """Estimated monthly USD per category; None where it couldn't be estimated."""

    instance: Optional[float] = None
    storage: Optional[float] = None
    io: Optional[float] = None
    backup: Optional[float] = None
    notes: list[str] = field(default_factory=list)

    @property
    def total(self) -> Optional[float]:
        """Sum of the categories that could be estimated (None if none could)."""
        parts = [p for p in (self.instance, self.storage, self.io, self.backup) if p is not None]
        return sum(parts) if parts else None

    @property
    def complete(self) -> bool:
        return None not in (self.instance, self.storage, self.io, self.backup)


@dataclass
class ClusterUsage:
    """30-day CloudWatch usage of an instance-based cluster (averages per sample)."""

    read_ios_per_5min: Optional[float] = None
    write_ios_per_5min: Optional[float] = None
    backup_billed_bytes: Optional[float] = None
    dcu_by_instance: dict[str, float] = field(default_factory=dict)


def estimate_instance_based(
    cluster: dict[str, Any],
    instances: list[dict[str, str]],
    prices: DocDBPrices,
    volume_bytes: Optional[float],
    usage: ClusterUsage,
) -> CostEstimate:
    """Monthly cost of an instance-based cluster as currently deployed."""
    est = CostEstimate()
    storage_type = cluster["storage_type"]
    if storage_type not in ("standard", "iopt1"):
        est.notes.append(f"unknown storage type '{storage_type}'")
        return est

    # instances: provisioned at their hourly price; serverless at average DCUs
    instance_cost = 0.0
    for inst in instances:
        if inst["instance_class"] == SERVERLESS_CLASS:
            dcu = usage.dcu_by_instance.get(inst["id"])
            if dcu is None:
                dcu = cluster.get("serverless_min_dcu")
                if dcu is None:
                    est.notes.append(f"no DCU data or minimum capacity for {inst['id']}")
                    instance_cost = None
                    break
                est.notes.append(
                    f"no DCU data for {inst['id']} in {USAGE_DAYS} days; "
                    f"used minimum capacity {dcu:g} DCU"
                )
            dcu_price = prices.serverless_dcu_hour.get(storage_type)
            if dcu_price is None:
                est.notes.append("no serverless DCU price")
                instance_cost = None
                break
            instance_cost += dcu * HOURS_PER_MONTH * dcu_price
        else:
            hourly = prices.instance_hour.get((inst["instance_class"], storage_type))
            if hourly is None:
                est.notes.append(f"no price for {inst['instance_class']}")
                instance_cost = None
                break
            instance_cost += hourly * HOURS_PER_MONTH
    est.instance = instance_cost

    gb_price = prices.storage_gb_month.get(storage_type)
    if volume_bytes is None or gb_price is None:
        est.notes.append("no storage size" if volume_bytes is None else "no storage price")
    else:
        est.storage = volume_bytes / GIB * gb_price

    if storage_type == "iopt1":
        est.io = 0.0  # I/O-Optimized storage has no per-request I/O charges
    elif usage.read_ios_per_5min is None or usage.write_ios_per_5min is None:
        est.notes.append(f"no I/O data in {USAGE_DAYS} days")
    elif prices.io_request is None:
        est.notes.append("no I/O price")
    else:
        monthly_ios = (
            usage.read_ios_per_5min + usage.write_ios_per_5min
        ) * FIVE_MINUTE_PERIODS_PER_MONTH
        est.io = monthly_ios * prices.io_request

    # TotalBackupStorageBilled already excludes the free allowance; its average
    # over the days with data is the monthly GB-months
    if usage.backup_billed_bytes is None:
        est.notes.append(f"no backup data in {USAGE_DAYS} days")
    elif prices.backup_gb_month is None:
        est.notes.append("no backup price")
    else:
        est.backup = usage.backup_billed_bytes / GIB * prices.backup_gb_month
    return est


def estimate_elastic(
    detail: dict[str, Any],
    prices: DocDBPrices,
    volume_bytes: Optional[float],
    manual_snapshots: Optional[int],
) -> CostEstimate:
    """Monthly cost of an elastic cluster at its current configuration."""
    est = CostEstimate()

    nodes_per_shard = detail["shard_instance_count"]
    if prices.elastic_vcpu_hour is None:
        est.notes.append("no elastic vCPU price")
    elif nodes_per_shard is None:
        est.notes.append("unknown instances per shard")
    else:
        vcpus = detail["shard_count"] * nodes_per_shard * detail["shard_capacity"]
        est.instance = vcpus * HOURS_PER_MONTH * prices.elastic_vcpu_hour

    storage_gb = None if volume_bytes is None else volume_bytes / GIB
    if storage_gb is None or prices.elastic_storage_gb_month is None:
        est.notes.append("no storage size" if storage_gb is None else "no storage price")
    else:
        est.storage = storage_gb * prices.elastic_storage_gb_month

    est.io = 0.0  # elastic cluster I/O is included in the vCPU price

    # only manual snapshots are billed, beyond a free allowance of 100% of storage
    if manual_snapshots is None:
        est.notes.append("could not list snapshots")
    elif manual_snapshots == 0:
        est.backup = 0.0
    elif storage_gb is None or prices.elastic_backup_gb_month is None:
        est.notes.append("no storage size for snapshot estimate")
    else:
        # the API doesn't report snapshot sizes: assume each is the current size
        billed_gb = max(0.0, (manual_snapshots - 1) * storage_gb)
        est.backup = billed_gb * prices.elastic_backup_gb_month
        est.notes.append(
            f"{manual_snapshots} manual snapshot(s) assumed to be the current storage size"
        )
    return est


def _cluster_dims(cluster_id: str) -> list[dict[str, str]]:
    return [{"Name": "DBClusterIdentifier", "Value": cluster_id}]


def _collect_usage(
    session: boto3.Session,
    clusters: list[dict[str, Any]],
    instances: dict[str, list[dict[str, str]]],
) -> dict[str, ClusterUsage]:
    specs: dict[str, tuple[str, str, list[dict[str, str]]]] = {}
    for c in clusters:
        cid = c["id"]
        specs[f"backup|{cid}"] = ("AWS/DocDB", "TotalBackupStorageBilled", _cluster_dims(cid))
        if c["storage_type"] == "standard":
            specs[f"read|{cid}"] = ("AWS/DocDB", "VolumeReadIOPs", _cluster_dims(cid))
            specs[f"write|{cid}"] = ("AWS/DocDB", "VolumeWriteIOPs", _cluster_dims(cid))
        for inst in instances.get(cid, []):
            if inst["instance_class"] == SERVERLESS_CLASS:
                specs[f"dcu|{cid}|{inst['id']}"] = (
                    "AWS/DocDB", "ServerlessDatabaseCapacity",
                    [{"Name": "DBInstanceIdentifier", "Value": inst["id"]}],
                )
    averages = get_window_averages(session, specs, days=USAGE_DAYS)

    usage = {c["id"]: ClusterUsage() for c in clusters}
    for key, (average, _count) in averages.items():
        kind, cid, *rest = key.split("|")
        if kind == "backup":
            usage[cid].backup_billed_bytes = average
        elif kind == "read":
            usage[cid].read_ios_per_5min = average
        elif kind == "write":
            usage[cid].write_ios_per_5min = average
        elif kind == "dcu":
            usage[cid].dcu_by_instance[rest[0]] = average
    return usage


def estimate_all(
    session: boto3.Session,
) -> tuple[dict[tuple[str, str], CostEstimate], list[str]]:
    """Estimate every cluster's monthly cost.

    Returns ({(cluster type, cluster id): estimate}, warnings). Raises if
    prices can't be loaded, since nothing can be estimated without them.
    """
    region = session.region_name
    prices = get_docdb_prices(session, region)
    if not prices.instance_hour and prices.elastic_vcpu_hour is None:
        raise ValueError(f"no Amazon DocumentDB prices found for region {region}")

    estimates: dict[tuple[str, str], CostEstimate] = {}
    warnings: list[str] = []

    clusters = list_clusters(session)
    if clusters:
        instances = list_instance_classes(session)
        volumes = get_volume_bytes_used(session, [c["id"] for c in clusters])
        usage = _collect_usage(session, clusters, instances)
        for c in clusters:
            estimates[("instance-based", c["id"])] = estimate_instance_based(
                c, instances.get(c["id"], []), prices, volumes.get(c["id"]), usage[c["id"]]
            )

    try:
        elastic = list_elastic_clusters(session)
    except Exception as e:
        warnings.append(f"could not list elastic clusters: {e}")
        elastic = []
    if elastic:
        details = []
        for c in elastic:
            try:
                details.append(get_elastic_cluster_detail(session, c["arn"]))
            except Exception as e:
                estimates[("elastic", c["id"])] = CostEstimate(notes=[f"could not load: {e}"])
        volumes = get_elastic_volume_bytes_used(session, details)
        try:
            snapshots: Optional[dict[str, int]] = count_elastic_manual_snapshots(session)
        except Exception as e:
            warnings.append(f"could not list elastic snapshots: {e}")
            snapshots = None
        for d in details:
            estimates[("elastic", d["id"])] = estimate_elastic(
                d, prices, volumes.get(d["id"]),
                None if snapshots is None else snapshots.get(d["arn"], 0),
            )
    return estimates, warnings
