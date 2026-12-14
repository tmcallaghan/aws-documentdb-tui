from __future__ import annotations

from typing import Any, Optional

import boto3


def list_cluster_parameter_groups(session: boto3.Session) -> list[dict[str, str]]:
    """Every cluster parameter group in the region: [{"name", "family", "description"}].

    The docdb API shares its backend with RDS, so groups of other engines
    (e.g. aurora-postgresql) are included; filter by family.
    """
    client = session.client("docdb")
    groups = []
    paginator = client.get_paginator("describe_db_cluster_parameter_groups")
    for page in paginator.paginate():
        for group in page["DBClusterParameterGroups"]:
            groups.append({
                "name": group["DBClusterParameterGroupName"],
                "family": group.get("DBParameterGroupFamily", ""),
                "description": group.get("Description", ""),
            })
    return groups


def get_cluster_parameters(session: boto3.Session, group_name: str) -> dict[str, Optional[str]]:
    """Map parameter name -> value (None when the group sets no value) for one group."""
    client = session.client("docdb")
    parameters: dict[str, Optional[str]] = {}
    paginator = client.get_paginator("describe_db_cluster_parameters")
    for page in paginator.paginate(DBClusterParameterGroupName=group_name):
        for parameter in page["Parameters"]:
            parameters[parameter["ParameterName"]] = parameter.get("ParameterValue")
    return parameters


def set_cluster_parameter_group(
    session: boto3.Session, cluster_id: str, group_name: str
) -> dict[str, Any]:
    """Associate a different cluster parameter group with an instance-based cluster.

    The change is made right away (ApplyImmediately is deliberately not set, so
    other pending modifications stay in the maintenance window). Instances pick
    up parameters with a pending-reboot apply method only after they reboot.
    """
    client = session.client("docdb")
    response = client.modify_db_cluster(
        DBClusterIdentifier=cluster_id, DBClusterParameterGroupName=group_name
    )
    return response.get("DBCluster", {})
