from __future__ import annotations

import json

from src.aws.pricing import DocDBPrices, get_docdb_prices, parse_prices
from tests.test_docdb import FakeSession


def product(family, attrs, usd, unit="Hrs", begin="0"):
    """A Price List document shaped like the real AmazonDocDB ones."""
    return json.dumps({
        "product": {"productFamily": family, "attributes": attrs},
        "terms": {"OnDemand": {"T1": {"priceDimensions": {"D1": {
            "pricePerUnit": {"USD": usd}, "unit": unit, "beginRange": begin,
        }}}}},
    })


INSTANCE_OP = "CreateDBInstance:0023"
PRICE_LIST = [
    product("Database Instance", {"instanceType": "db.r6g.large", "storageType": "Standard",
                                  "operation": INSTANCE_OP}, "0.277"),
    product("Database Instance", {"instanceType": "db.r6g.large", "storageType": "I/O-Optimized",
                                  "operation": INSTANCE_OP}, "0.3047"),
    product("Database Storage", {"storageType": "Standard", "operation": INSTANCE_OP}, "0.10"),
    product("Database Storage", {"storageType": "I/O-Optimized", "operation": INSTANCE_OP},
            "0.30"),
    product("Database Storage", {"usagetype": "USE1-ElasticStorageUsage",
                                 "operation": "CreateCluster"}, "0.31"),
    product("Serverless", {"storageType": "Standard"}, "0.0822", "DCU-Hr"),
    product("Serverless", {"storageType": "I/O-Optimized"}, "0.0905", "DCU-Hr"),
    product("System Operation", {"group": "I/O Operation", "operation": INSTANCE_OP},
            "0.0000002000", "IOs"),
    # global cluster replicated writes are a different charge and must be ignored
    product(None, {"group": "Global Cluster I/O Operation", "operation": INSTANCE_OP},
            "0.0000009", "IOs"),
    product("Storage Snapshot", {"operation": INSTANCE_OP}, "0.021", "GB-Mo"),
    product("Storage Snapshot", {"operation": "CreateCluster"}, "0.022", "GB-Mo"),
    product("Database Utilization", {"usagetype": "USE1-ElasticCPUUsage",
                                     "operation": "CreateCluster"}, "0.132", "vCPU-hour"),
    product("Database Utilization", {"usagetype": "ExtendedSupport:Yr1-Yr2:DocumentDB3.6:r5",
                                     "operation": INSTANCE_OP}, "0.1"),
    product("CPU Credits", {"usagetype": "CPUCredits:db.t3"}, "0.09"),
]


def test_parse_prices_indexes_every_category():
    prices = parse_prices("us-east-1", PRICE_LIST)
    assert prices == DocDBPrices(
        region="us-east-1",
        instance_hour={("db.r6g.large", "standard"): 0.277,
                       ("db.r6g.large", "iopt1"): 0.3047},
        storage_gb_month={"standard": 0.10, "iopt1": 0.30},
        serverless_dcu_hour={"standard": 0.0822, "iopt1": 0.0905},
        io_request=0.0000002,
        backup_gb_month=0.021,
        elastic_vcpu_hour=0.132,
        elastic_storage_gb_month=0.31,
        elastic_backup_gb_month=0.022,
    )


def test_parse_prices_skips_tiered_or_missing_prices():
    tiered = json.dumps({
        "product": {"productFamily": "Storage Snapshot", "attributes": {"operation": "x"}},
        "terms": {"OnDemand": {"T1": {"priceDimensions": {
            "D1": {"pricePerUnit": {"USD": "0.021"}, "beginRange": "0"},
            "D2": {"pricePerUnit": {"USD": "0.010"}, "beginRange": "0"},
        }}}},
    })
    no_terms = json.dumps({"product": {"productFamily": "Storage Snapshot", "attributes": {}}})
    prices = parse_prices("r", [tiered, no_terms])
    assert prices.backup_gb_month is None


def test_get_docdb_prices_uses_pricing_api_with_region_filter():
    calls = []

    class FakePaginator:
        def paginate(self, **kwargs):
            calls.append(kwargs)
            return [{"PriceList": PRICE_LIST[:2]}, {"PriceList": PRICE_LIST[2:]}]

    class FakePricing:
        def get_paginator(self, name):
            assert name == "get_products"
            return FakePaginator()

    class Session(FakeSession):
        def client(self, name, region_name=None):
            assert (name, region_name) == ("pricing", "us-east-1")
            return FakePricing()

    prices = get_docdb_prices(Session({}), "eu-west-1")
    assert calls == [{
        "ServiceCode": "AmazonDocDB",
        "Filters": [{"Type": "TERM_MATCH", "Field": "regionCode", "Value": "eu-west-1"}],
    }]
    assert prices.region == "eu-west-1"
    assert prices.elastic_vcpu_hour == 0.132  # from the second page
