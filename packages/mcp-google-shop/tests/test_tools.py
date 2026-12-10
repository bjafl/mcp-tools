import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

import mcp_google_shop.__main__ as main_mod
from mcp_google_shop.auth import CredentialsError
from mcp_google_shop.client import GoogleAPIError, GoogleClient
from mcp_google_shop.normalize import InputError


class FakeTokens:
    async def token(self, scope):
        return "test-token"


@pytest.fixture
def google(monkeypatch):
    """Route all HTTP to a fake Google. Set `.reply` to a function of (path, params, body)."""

    fake = SimpleNamespace(calls=[], reply=None)

    def handler(request):
        call = (
            request.url.path,
            dict(request.url.params),
            json.loads(request.content) if request.content else None,
        )
        fake.calls.append(call)
        return httpx.Response(200, json=fake.reply(*call))

    monkeypatch.setattr(main_mod, "CLIENT", GoogleClient(FakeTokens(), httpx.MockTransport(handler)))
    monkeypatch.setenv("MERCHANT_ACCOUNT_ID", "111")
    monkeypatch.setenv("GA4_PROPERTY_ID", "222")
    return fake


def call(name, **arguments):
    """Call through the MCP server, so schemas and validation are exercised too."""
    return asyncio.run(main_mod.app.call_tool(name, arguments)).content[0].text


def issue(code, severity="DISAPPROVED", context="SHOPPING_ADS"):
    return {
        "code": code,
        "severity": severity,
        "reportingContext": context,
        "description": f"About {code}",
        "applicableCountries": ["NO"],
    }


def product(offer_id, *issues):
    return {
        "name": f"accounts/111/products/no~NO~{offer_id}",
        "offerId": offer_id,
        "productAttributes": {
            "title": f"Title {offer_id}",
            "price": {"amountMicros": "100000000", "currencyCode": "NOK"},
            "availability": "IN_STOCK",
        },
        "productStatus": {
            "destinationStatuses": [{"reportingContext": "SHOPPING_ADS", "approvedCountries": ["NO"]}],
            "itemLevelIssues": list(issues),
        },
    }


def test_all_tools_are_marked_read_only():
    tools = asyncio.run(main_mod.app.list_tools())
    assert {t.name for t in tools} == {
        "list_products",
        "get_product",
        "get_product_status_summary",
        "list_product_issues",
        "get_account_issues",
        "search_reports",
        "product_performance",
        "run_report",
        "get_metadata",
        "ecommerce_summary",
    }
    assert all(t.annotations.read_only_hint for t in tools)


def test_expected_errors_reach_the_caller():
    """Newer MCP SDK versions replace the message of anything but ToolError with a generic one."""
    assert all(issubclass(e, ToolError) for e in (CredentialsError, GoogleAPIError, InputError))


def test_list_products(google):
    google.reply = lambda *_: {"products": [product("1", issue("x"))], "nextPageToken": "NEXT"}
    text = call("list_products", page_size=10, page_token="PREV")
    assert google.calls == [
        ("/products/v1/accounts/111/products", {"pageSize": "10", "pageToken": "PREV"}, None)
    ]
    assert "| no~NO~1 | Title 1 | 100.00 NOK |  | IN_STOCK | SHOPPING_ADS: approved NO | 1 |" in text
    assert "page_token = `NEXT`" in text


def test_account_id_argument_overrides_env(google):
    google.reply = lambda *_: {}
    assert call("list_products", account_id="accounts/999") == "No products on this page."
    assert google.calls[0][0] == "/products/v1/accounts/999/products"


def test_missing_id_is_explained(google, monkeypatch):
    monkeypatch.delenv("GA4_PROPERTY_ID")
    with pytest.raises(ToolError, match="set GA4_PROPERTY_ID"):
        call("get_metadata")
    assert google.calls == []


def test_get_product(google):
    google.reply = lambda *_: product("sku/1")
    assert json.loads(call("get_product", product_id="en~US~sku/123"))["offerId"] == "sku/1"
    assert google.calls[0][0] == "/products/v1/accounts/111/products/ZW5-VVN-c2t1LzEyMw"


def test_status_summary_follows_pages_and_sorts_issues(google):
    def reply(path, params, body):
        if "pageToken" not in params:
            status = {
                "reportingContext": "SHOPPING_ADS",
                "country": "NO",
                "stats": {"activeCount": "90", "disapprovedCount": "10"},
                "itemLevelIssues": [
                    {"code": "few", "productCount": "9"},
                    {"code": "many", "productCount": "10"},
                ],
            }
            return {"aggregateProductStatuses": [status], "nextPageToken": "p2"}
        return {"aggregateProductStatuses": [{"reportingContext": "FREE_LISTINGS", "country": "NO"}]}

    google.reply = reply
    text = call("get_product_status_summary")
    assert "| SHOPPING_ADS | NO | 90 | 0 | 10 | 0 |" in text
    assert "| FREE_LISTINGS | NO | 0 | 0 | 0 | 0 |" in text
    assert text.index("many") < text.index("few")


def test_list_product_issues_filters_across_pages(google):
    pages = {
        None: {"products": [product("1", issue("gtin"), issue("img", "DEMOTED"))], "nextPageToken": "p2"},
        "p2": {
            "products": [product("2", issue("gtin", context="FREE_LISTINGS")), product("3", issue("gtin"))]
        },
    }
    google.reply = lambda path, params, body: pages[params.get("pageToken")]
    text = call("list_product_issues", severity="DISAPPROVED", destination="shopping_ads", issue_code="gtin")
    assert text.startswith("2 issue row(s) on 2 of 3 product(s) read.")
    assert "no~NO~1" in text and "no~NO~3" in text
    assert "no~NO~2" not in text and "img" not in text


def test_list_product_issues_says_when_rows_or_catalog_are_cut(google, monkeypatch):
    monkeypatch.setattr(main_mod, "MAX_SCAN_PAGES", 2)
    google.reply = lambda *_: {"products": [product("1", issue("a"))], "nextPageToken": "more"}
    text = call("list_product_issues", limit=1)
    assert len(google.calls) == 2
    assert "later products are not included" in text
    assert "Showing the first 1." in text


def test_account_issues(google):
    google.reply = lambda *_: {
        "accountIssues": [
            {
                "title": "Missing return policy",
                "severity": "ERROR",
                "detail": "Add one.",
                "impactedDestinations": [
                    {
                        "reportingContext": "FREE_LISTINGS",
                        "impacts": [{"regionCode": "NO", "severity": "ERROR"}],
                    }
                ],
            }
        ]
    }
    text = call("get_account_issues", language_code="nb")
    path, params, _ = google.calls[0]
    assert path == "/accounts/v1/accounts/111/issues"
    assert (params["languageCode"], params["timeZone"]) == ("nb", "Europe/Oslo")
    assert "## Missing return policy (ERROR)\nAdd one.\n- FREE_LISTINGS: NO ERROR" in text


def test_search_reports(google):
    google.reply = lambda *_: {"results": [{"productView": {"offerId": "1"}}], "nextPageToken": "n"}
    text = call("search_reports", query="SELECT offer_id FROM product_view", page_token="t")
    assert google.calls == [
        (
            "/reports/v1/accounts/111/reports:search",
            {},
            {"query": "SELECT offer_id FROM product_view", "pageSize": 100, "pageToken": "t"},
        )
    ]
    assert '{"productView":{"offerId":"1"}}' in text
    assert "`n`" in text


def test_product_performance_by_day(google):
    view = {
        "date": {"year": 2026, "month": 1, "day": 2},
        "offerId": "A1",
        "impressions": "200",
        "clicks": "5",
        "clickThroughRate": 0.025,
    }
    google.reply = lambda *_: {"results": [{"productPerformanceView": view}]}
    text = call(
        "product_performance",
        start_date="2026-01-01",
        end_date="2026-01-31",
        by_day=True,
        include_title=False,
        offer_ids=["A1", "B2"],
        marketing_method="ORGANIC",
        limit=20,
    )
    assert google.calls[0][2]["query"] == (
        "SELECT date, offer_id, impressions, clicks, click_through_rate FROM product_performance_view "
        "WHERE date BETWEEN '2026-01-01' AND '2026-01-31' AND offer_id IN ('A1', 'B2') "
        "AND marketing_method = 'ORGANIC' ORDER BY date DESC, clicks DESC, impressions DESC LIMIT 20"
    )
    assert "| 2026-01-02 | A1 | 200 | 5 | 2.50% |" in text


def test_product_performance_default_period_and_short_pages(google):
    def reply(path, params, body):
        row = {"productPerformanceView": {"offerId": "1", "title": "T", "impressions": "3"}}
        return {"results": [row]} if "pageToken" in body else {"results": [row], "nextPageToken": "p2"}

    google.reply = reply
    text = call("product_performance", end_date="2026-03-28")
    assert "date BETWEEN '2026-03-01' AND '2026-03-28'" in google.calls[0][2]["query"]
    assert [c[2].get("pageToken") for c in google.calls] == [None, "p2"]
    assert text.count("| 1 | T | 3 | 0 | 0.00% |") == 2


def test_product_performance_rejects_reversed_dates(google):
    with pytest.raises(ToolError, match="is after end_date"):
        call("product_performance", start_date="2026-02-01", end_date="2026-01-01")


def ga_report(dimensions, metrics, rows, **extra):
    return {
        "dimensionHeaders": [{"name": d} for d in dimensions],
        "metricHeaders": [{"name": m} for m in metrics],
        "rows": [
            {
                "dimensionValues": [{"value": v} for v in row[: len(dimensions)]],
                "metricValues": [{"value": v} for v in row[len(dimensions) :]],
            }
            for row in rows
        ],
        "rowCount": len(rows),
        "metadata": {"currencyCode": "NOK", "timeZone": "Europe/Oslo"},
        **extra,
    }


def test_run_report(google):
    google.reply = lambda *_: ga_report(["country"], ["sessions"], [["Norway", "12"]], rowCount=40)
    dimension_filter = {"filter": {"fieldName": "country", "stringFilter": {"value": "Norway"}}}
    text = call(
        "run_report",
        dimensions=["country"],
        metrics=["sessions"],
        dimension_filter=dimension_filter,
        order_by=["-sessions", "country"],
        limit=1,
        offset=3,
    )
    path, _, body = google.calls[0]
    assert path == "/v1beta/properties/222:runReport"
    assert body == {
        "dimensions": [{"name": "country"}],
        "metrics": [{"name": "sessions"}],
        "dateRanges": [{"startDate": "28daysAgo", "endDate": "yesterday"}],
        "limit": "1",
        "offset": "3",
        "dimensionFilter": dimension_filter,
        "orderBys": [
            {"metric": {"metricName": "sessions"}, "desc": True},
            {"dimension": {"dimensionName": "country"}, "desc": False},
        ],
    }
    assert "1 of 40 row(s). Currency: NOK" in text
    assert "| Norway | 12 |" in text
    assert "offset = 4" in text


def test_run_report_rejects_unknown_order_field(google):
    with pytest.raises(ToolError, match="must be one of the requested"):
        call("run_report", metrics=["sessions"], order_by=["-revenue"])


def test_get_metadata(google):
    google.reply = lambda *_: {
        "dimensions": [
            {"apiName": "itemName", "category": "Ecommerce", "description": "The name of the item."}
        ],
        "metrics": [{"apiName": "sessions", "category": "Session", "description": "Number of sessions."}],
    }
    assert "- Ecommerce: itemName" in call("get_metadata")
    text = call("get_metadata", search="NAME OF", kind="dimensions")
    assert "The name of the item." in text
    assert "sessions" not in text


def test_ecommerce_summary(google):
    def reply(path, params, body):
        names = [d["name"] for d in body["dimensions"]]
        metrics = [m["name"] for m in body["metrics"]]
        if not names:
            return ga_report(names, metrics, [["1000", "20", "15000.5"]])
        if names == ["sessionSourceMedium"]:
            return ga_report(names, metrics, [["google / organic", "600", "12", "9000"]], rowCount=30)
        return ga_report(names, metrics, [["A1", "Pump", "50", "4", "4000"]])

    google.reply = reply
    text = call("ecommerce_summary", top=1)
    assert len(google.calls) == 3
    assert "| 1000 | 20 | 15000.5 |" in text
    assert "## By source / medium (1 of 30)" in text
    assert "| A1 | Pump | 50 | 4 | 4000 |" in text
