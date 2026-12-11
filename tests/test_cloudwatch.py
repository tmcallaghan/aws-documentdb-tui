from __future__ import annotations

from botocore.stub import ANY, Stubber

from src.aws.cloudwatch import (
    get_elastic_shard_metrics,
    get_elastic_volume_bytes_used,
    get_instance_metrics,
)
from tests.test_docdb import FakeSession, _client

GB = 1024 ** 3


def _cluster(name: str, shard_ids: list[str]) -> dict:
    return {"id": name, "resource_id": f"{name}-uuid",
            "shards": [{"id": s} for s in shard_ids]}


def test_sums_latest_value_of_each_shard_across_pages():
    client = _client("cloudwatch")
    params = {"MetricDataQueries": ANY, "StartTime": ANY, "EndTime": ANY,
              "ScanBy": "TimestampDescending"}
    with Stubber(client) as stub:
        stub.add_response("get_metric_data", {
            "MetricDataResults": [
                {"Id": "v0", "Values": [3 * GB, 1 * GB]},
                {"Id": "v1", "Values": [2 * GB]},
                {"Id": "v2", "Values": []},
            ],
            "NextToken": "page2",
        }, params)
        stub.add_response("get_metric_data", {
            "MetricDataResults": [
                {"Id": "v0", "Values": [0.5 * GB]},  # older value, ignored
                {"Id": "v2", "Values": [4 * GB]},
            ],
        }, {**params, "NextToken": "page2"})
        totals = get_elastic_volume_bytes_used(
            FakeSession({"cloudwatch": client}),
            [_cluster("a", ["s1", "s2"]), _cluster("b", ["s3"])],
        )
    assert totals == {"a": 5 * GB, "b": 4 * GB}


def test_queries_each_shard_with_all_dimensions():
    client = _client("cloudwatch")
    seen = {}

    def capture(**kwargs):
        seen.update(kwargs)
        return {"MetricDataResults": []}

    client.get_metric_data = capture
    totals = get_elastic_volume_bytes_used(
        FakeSession({"cloudwatch": client}), [_cluster("a", ["s1"])]
    )
    assert totals == {}
    metric = seen["MetricDataQueries"][0]["MetricStat"]["Metric"]
    assert metric["Namespace"] == "AWS/DocDB-Elastic"
    assert metric["Dimensions"] == [
        {"Name": "ClusterName", "Value": "a"},
        {"Name": "ClusterId", "Value": "a-uuid"},
        {"Name": "ShardId", "Value": "s1"},
    ]


def test_no_shards_makes_no_call():
    assert get_elastic_volume_bytes_used(FakeSession({}), [_cluster("a", [])]) == {}


def test_shard_metrics_maps_each_metric_to_its_shard():
    client = _client("cloudwatch")
    calls = []

    def fake_get_metric_data(**kwargs):
        calls.append(kwargs)
        results = []
        for q in kwargs["MetricDataQueries"]:
            metric = q["MetricStat"]["Metric"]
            shard = metric["Dimensions"][2]["Value"]
            if shard == "s2" and metric["MetricName"] != "VolumeBytesUsed":
                results.append({"Id": q["Id"], "Values": []})  # no recent activity
                continue
            value = {"VolumeBytesUsed": 10.0, "PrimaryInstanceCPUUtilization": 1.0,
                     "ReplicaInstanceCPUUtilization": 2.0, "DBInstanceReplicaLag": 3.0}
            bump = 100 if shard == "s2" else 0
            results.append({"Id": q["Id"], "Values": [value[metric["MetricName"]] + bump]})
        return {"MetricDataResults": results}

    client.get_metric_data = fake_get_metric_data
    metrics = get_elastic_shard_metrics(
        FakeSession({"cloudwatch": client}), _cluster("a", ["s1", "s2"])
    )
    assert metrics == {
        "s1": {"volume_bytes": 10.0, "primary_cpu": 1.0, "replica_cpu": 2.0,
               "replica_lag_ms": 3.0},
        "s2": {"volume_bytes": 110.0},
    }
    # volume looks back 14 days hourly; activity metrics the last hour at 5 minutes
    volume_call, activity_call = calls
    assert {q["MetricStat"]["Period"] for q in volume_call["MetricDataQueries"]} == {3600}
    assert (volume_call["EndTime"] - volume_call["StartTime"]).days == 14
    assert {q["MetricStat"]["Period"] for q in activity_call["MetricDataQueries"]} == {300}
    assert (activity_call["EndTime"] - activity_call["StartTime"]).total_seconds() == 3600


def test_shard_metrics_no_shards():
    assert get_elastic_shard_metrics(FakeSession({}), _cluster("a", [])) == {}


def test_instance_metrics_maps_each_metric_and_omits_missing():
    client = _client("cloudwatch")
    calls = []
    values = {"CPUUtilization": 3.2, "DatabaseConnections": 12.7, "DBInstanceReplicaLag": 21.8,
              "ReadIOPS": 1.5, "WriteIOPS": 9.5, "ServerlessDatabaseCapacity": 5.0,
              "DCUUtilization": 1.9}

    def fake_get_metric_data(**kwargs):
        calls.append(kwargs)
        results = []
        for q in kwargs["MetricDataQueries"]:
            metric = q["MetricStat"]["Metric"]
            instance = metric["Dimensions"][0]["Value"]
            name = metric["MetricName"]
            # the writer has no replica lag; the provisioned reader has no DCU metrics
            missing = (instance == "w" and name == "DBInstanceReplicaLag") or (
                instance == "rr" and name in ("ServerlessDatabaseCapacity", "DCUUtilization"))
            results.append({"Id": q["Id"], "Values": [] if missing else [values[name]]})
        return {"MetricDataResults": results}

    client.get_metric_data = fake_get_metric_data
    metrics = get_instance_metrics(FakeSession({"cloudwatch": client}), ["w", "rr"])
    assert metrics["w"] == {"cpu_percent": 3.2, "connections": 12, "read_iops": 1.5,
                            "write_iops": 9.5, "serverless_dcu": 5.0, "dcu_utilization": 1.9}
    assert metrics["rr"] == {"cpu_percent": 3.2, "connections": 12, "replica_lag_ms": 21.8,
                             "read_iops": 1.5, "write_iops": 9.5}
    (call,) = calls
    assert {q["MetricStat"]["Period"] for q in call["MetricDataQueries"]} == {300}
    assert (call["EndTime"] - call["StartTime"]).total_seconds() == 3600


def test_instance_metrics_no_instances():
    assert get_instance_metrics(FakeSession({}), []) == {}
