from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Optional

import boto3

# the Price List API is only served from a few regions; us-east-1 covers all regions' prices
PRICING_API_REGION = "us-east-1"

# Price List storageType values, keyed by the DocumentDB API's StorageType
STORAGE_TYPES = {"standard": "Standard", "iopt1": "I/O-Optimized"}


@dataclass
class DocDBPrices:
    """On-demand list prices (USD) for one region."""

    region: str
    # (instance class, "standard" | "iopt1") -> per hour
    instance_hour: dict[tuple[str, str], float] = field(default_factory=dict)
    # "standard" | "iopt1" -> per GB-month / per DCU-hour
    storage_gb_month: dict[str, float] = field(default_factory=dict)
    serverless_dcu_hour: dict[str, float] = field(default_factory=dict)
    io_request: Optional[float] = None  # per single I/O request
    backup_gb_month: Optional[float] = None
    elastic_vcpu_hour: Optional[float] = None
    elastic_storage_gb_month: Optional[float] = None
    elastic_backup_gb_month: Optional[float] = None


def _on_demand_price(product: dict[str, Any]) -> Optional[float]:
    """The single on-demand USD price of a Price List product, if it has one."""
    prices = [
        float(dim["pricePerUnit"]["USD"])
        for term in product.get("terms", {}).get("OnDemand", {}).values()
        for dim in term["priceDimensions"].values()
        if "USD" in dim["pricePerUnit"] and dim.get("beginRange", "0") == "0"
    ]
    return prices[0] if len(prices) == 1 else None


def _storage_key(price_list_storage_type: str) -> Optional[str]:
    for key, value in STORAGE_TYPES.items():
        if value == price_list_storage_type:
            return key
    return None


def parse_prices(region: str, price_list: list[str]) -> DocDBPrices:
    """Index raw Price List JSON documents for AmazonDocDB into DocDBPrices."""
    prices = DocDBPrices(region=region)
    for document in price_list:
        product = json.loads(document)
        family = product["product"].get("productFamily")
        attrs = product["product"].get("attributes", {})
        price = _on_demand_price(product)
        if price is None:
            continue
        storage = _storage_key(attrs.get("storageType", ""))
        # elastic cluster SKUs use the CreateCluster operation
        elastic = attrs.get("operation") == "CreateCluster"

        if family == "Database Instance" and storage and "instanceType" in attrs:
            prices.instance_hour[(attrs["instanceType"], storage)] = price
        elif family == "Database Storage" and elastic:
            prices.elastic_storage_gb_month = price
        elif family == "Database Storage" and storage:
            prices.storage_gb_month[storage] = price
        elif family == "Serverless" and storage:
            prices.serverless_dcu_hour[storage] = price
        elif family == "System Operation" and attrs.get("group") == "I/O Operation":
            prices.io_request = price
        elif family == "Storage Snapshot" and elastic:
            prices.elastic_backup_gb_month = price
        elif family == "Storage Snapshot":
            prices.backup_gb_month = price
        elif family == "Database Utilization" and elastic:
            prices.elastic_vcpu_hour = price
    return prices


def get_docdb_prices(session: boto3.Session, region: str) -> DocDBPrices:
    """Fetch current on-demand Amazon DocumentDB list prices for a region."""
    client = session.client("pricing", region_name=PRICING_API_REGION)
    price_list: list[str] = []
    paginator = client.get_paginator("get_products")
    for page in paginator.paginate(
        ServiceCode="AmazonDocDB",
        Filters=[{"Type": "TERM_MATCH", "Field": "regionCode", "Value": region}],
    ):
        price_list.extend(page["PriceList"])
    return parse_prices(region, price_list)
