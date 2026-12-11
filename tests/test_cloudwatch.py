from __future__ import annotations

from botocore.stub import ANY, Stubber

from src.aws.cloudwatch import get_elastic_volume_bytes_used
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
