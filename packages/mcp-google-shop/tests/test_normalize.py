import base64

import pytest

from mcp_google_shop.normalize import (
    InputError,
    destination_summary,
    format_date,
    format_price,
    iso_date,
    mcql_string,
    numeric_id,
    product_segment,
    report_notes,
    table,
)


def test_numeric_id():
    assert numeric_id(" 123 ", "accounts") == "123"
    assert numeric_id("properties/456", "properties") == "456"


@pytest.mark.parametrize("value", ["G-ABC123", "", "12/34", "properties/1", "١٢"])
def test_numeric_id_rejects(value):
    with pytest.raises(InputError, match="not a valid ID"):
        numeric_id(value, "accounts")


@pytest.mark.parametrize("value", ["no~NO~a/b%1", "accounts/9/products/no~NO~a/b%1"])
def test_product_segment_is_unpadded_base64url(value):
    segment = product_segment(value)
    assert "=" not in segment
    assert base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)) == b"no~NO~a/b%1"


def test_product_segment_matches_googles_documented_example():
    assert product_segment("en~US~sku/123") == "ZW5-VVN-c2t1LzEyMw"


def test_product_segment_rejects_bare_offer_id():
    with pytest.raises(InputError, match="list_products"):
        product_segment("123")


def test_formatting():
    assert format_price({"amountMicros": "1299500000", "currencyCode": "NOK"}) == "1299.50 NOK"
    assert format_price(None) == ""
    assert format_date({"year": 2026, "month": 3, "day": 7}) == "2026-03-07"
    assert table(["a"], [["x|y\nz"], [None]]) == "| a |\n|---|\n| x\\|y z |\n|  |"


def test_iso_date_and_mcql_string_reject_unsafe_input():
    assert iso_date("2026-01-31") == "2026-01-31"
    assert mcql_string("sku 1") == "'sku 1'"
    with pytest.raises(InputError):
        iso_date("2026-02-30")
    with pytest.raises(InputError):
        mcql_string("a' OR 'b")


def test_destination_summary():
    statuses = [
        {
            "reportingContext": "SHOPPING_ADS",
            "approvedCountries": ["NO"],
            "disapprovedCountries": ["SE", "DK"],
        },
        {"reportingContext": "FREE_LISTINGS", "pendingCountries": ["NO"]},
    ]
    assert destination_summary({"productStatus": {"destinationStatuses": statuses}}) == (
        "SHOPPING_ADS: approved NO, disapproved SE,DK; FREE_LISTINGS: pending NO"
    )


def test_report_notes():
    meta = {"subjectToThresholding": True, "dataLossFromOtherRow": True, "samplingMetadatas": [{}]}
    assert len(report_notes({"metadata": meta})) == 3
    assert report_notes({}) == []
