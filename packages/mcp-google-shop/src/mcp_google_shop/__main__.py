import argparse
import asyncio
import json
import os
import sys
from datetime import date, timedelta
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from mcp_google_shop.auth import CredentialsError, TokenProvider, parse_service_account
from mcp_google_shop.client import GoogleClient
from mcp_google_shop.normalize import (
    InputError,
    destination_summary,
    format_date,
    format_price,
    iso_date,
    mcql_string,
    numeric_id,
    product_id_of,
    product_segment,
    report_notes,
    report_table,
    table,
)

app = MCPServer("mcp-google-shop")

READ_ONLY = ToolAnnotations(readOnlyHint=True)
MAX_SCAN_PAGES = 50

CLIENT: GoogleClient | None = None

AccountId = Annotated[
    str | None, Field(description="Merchant Center account ID. Defaults to MERCHANT_ACCOUNT_ID.")
]
PropertyId = Annotated[
    str | None, Field(description="Numeric GA4 property ID (not 'G-...'). Defaults to GA4_PROPERTY_ID.")
]
PageToken = Annotated[str | None, Field(description="Token from the previous page of the same query")]
GaDate = Annotated[str, Field(description="YYYY-MM-DD, 'today', 'yesterday' or 'NdaysAgo'")]


def _build_client() -> GoogleClient:
    """Create the client from GOOGLE_SERVICE_ACCOUNT_JSON. Exits with a clear error if unusable."""
    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    if not raw.strip():
        print("GOOGLE_SERVICE_ACCOUNT_JSON environment variable is required but not set.", file=sys.stderr)
        sys.exit(1)
    try:
        return GoogleClient(TokenProvider(parse_service_account(raw)))
    except CredentialsError as exc:
        print(f"GOOGLE_SERVICE_ACCOUNT_JSON is invalid: {exc}", file=sys.stderr)
        sys.exit(1)


def _client() -> GoogleClient:
    global CLIENT
    if CLIENT is None:
        CLIENT = _build_client()
    return CLIENT


def _resolve_id(value: str | None, env_name: str, argument: str, prefix: str) -> str:
    resolved = value or os.environ.get(env_name)
    if not resolved:
        raise InputError(f"No ID given: pass {argument} or set {env_name}.")
    return numeric_id(resolved, prefix)


def _account(value: str | None) -> str:
    return _resolve_id(value, "MERCHANT_ACCOUNT_ID", "account_id", "accounts")


def _property(value: str | None) -> str:
    return _resolve_id(value, "GA4_PROPERTY_ID", "property_id", "properties")


async def _get_all(path: str, key: str, params: dict) -> tuple[list[dict], bool]:
    """Follow pageToken to the end. Returns the items and whether everything was read."""
    items: list[dict] = []
    token = None
    for _ in range(MAX_SCAN_PAGES):
        data = await _client().merchant("GET", path, params={**params, "pageToken": token})
        items += data.get(key, [])
        token = data.get("nextPageToken")
        if not token:
            return items, True
    return items, False


# --- Merchant Center ---------------------------------------------------------------------------


@app.tool(
    description="List products in Merchant Center with price, availability and status per destination.",
    annotations=READ_ONLY,
)
async def list_products(
    page_size: Annotated[int, Field(ge=1, le=250, description="Products per page")] = 50,
    page_token: PageToken = None,
    account_id: AccountId = None,
) -> str:
    data = await _client().merchant(
        "GET",
        f"/products/v1/accounts/{_account(account_id)}/products",
        params={"pageSize": page_size, "pageToken": page_token},
    )
    rows = []
    for product in data.get("products", []):
        attributes = product.get("productAttributes", {})
        rows.append(
            [
                product_id_of(product),
                attributes.get("title"),
                format_price(attributes.get("price")),
                format_price(attributes.get("salePrice")),
                attributes.get("availability"),
                destination_summary(product),
                len(product.get("productStatus", {}).get("itemLevelIssues", [])),
            ]
        )
    headers = ["product_id", "title", "price", "sale price", "availability", "status", "issues"]
    text = table(headers, rows) if rows else "No products on this page."
    return _with_next_page(text, data)


def _with_next_page(text: str, data: dict) -> str:
    token = data.get("nextPageToken")
    return f"{text}\n\nMore results: page_token = `{token}`" if token else text


@app.tool(
    description="Get one Merchant Center product with all attributes, destination statuses and issues.",
    annotations=READ_ONLY,
)
async def get_product(
    product_id: Annotated[
        str, Field(description="'language~feed_label~offer_id' as shown by list_products, e.g. 'no~NO~123'")
    ],
    account_id: AccountId = None,
) -> str:
    path = f"/products/v1/accounts/{_account(account_id)}/products/{product_segment(product_id)}"
    return json.dumps(await _client().merchant("GET", path), indent=2, ensure_ascii=False)


@app.tool(
    description=(
        "Summarize product approval in Merchant Center: active/pending/disapproved counts per destination "
        "and country, and the number of products affected by each issue. Start here for disapprovals."
    ),
    annotations=READ_ONLY,
)
async def get_product_status_summary(account_id: AccountId = None) -> str:
    statuses, complete = await _get_all(
        f"/issueresolution/v1/accounts/{_account(account_id)}/aggregateProductStatuses",
        "aggregateProductStatuses",
        {"pageSize": 250},
    )
    if not statuses:
        return "No product statuses returned."

    counts, issues = [], []
    for status in statuses:
        where = [status.get("reportingContext"), status.get("country")]
        stats = status.get("stats", {})
        # int64 fields are strings in JSON and are left out when zero.
        keys = ("activeCount", "pendingCount", "disapprovedCount", "expiringCount")
        counts.append(where + [stats.get(key, "0") for key in keys])
        for issue in status.get("itemLevelIssues", []):
            issues.append(
                where
                + [issue.get(key) for key in ("severity", "code", "description", "attribute", "resolution")]
                + [int(issue.get("productCount", 0))]
            )
    issues.sort(key=lambda row: row[-1], reverse=True)

    parts = [
        "## Products per destination",
        table(["destination", "country", "active", "pending", "disapproved", "expiring"], counts),
        "## Issues",
        table(
            [
                "destination",
                "country",
                "severity",
                "code",
                "description",
                "attribute",
                "resolution",
                "products",
            ],
            issues,
        )
        if issues
        else "No item-level issues.",
    ]
    if not complete:
        parts.append("Note: the result was cut off; not all destinations are included.")
    return "\n\n".join(parts)


@app.tool(
    description=(
        "List which products have issues in Merchant Center, one row per product, issue and destination. "
        "Reads the whole catalog, so filter by the codes from get_product_status_summary when possible."
    ),
    annotations=READ_ONLY,
)
async def list_product_issues(
    severity: Annotated[
        Literal["DISAPPROVED", "DEMOTED", "NOT_IMPACTED"] | None, Field(description="Only this severity")
    ] = None,
    destination: Annotated[
        str | None,
        Field(description="Only this destination, e.g. SHOPPING_ADS, FREE_LISTINGS, FREE_LOCAL_LISTINGS"),
    ] = None,
    issue_code: Annotated[str | None, Field(description="Only this issue code")] = None,
    limit: Annotated[int, Field(ge=1, le=1000, description="Max rows to return")] = 100,
    account_id: AccountId = None,
) -> str:
    products, complete = await _get_all(
        f"/products/v1/accounts/{_account(account_id)}/products", "products", {"pageSize": 1000}
    )
    rows = []
    for product in products:
        for issue in product.get("productStatus", {}).get("itemLevelIssues", []):
            if severity and issue.get("severity") != severity:
                continue
            if destination and issue.get("reportingContext") != destination.upper():
                continue
            if issue_code and issue.get("code") != issue_code:
                continue
            rows.append(
                [product_id_of(product), product.get("productAttributes", {}).get("title")]
                + [
                    issue.get(key)
                    for key in ("reportingContext", "severity", "code", "description", "attribute")
                ]
                + [",".join(issue.get("applicableCountries", []))]
            )
    affected = len({row[0] for row in rows})
    text = f"{len(rows)} issue row(s) on {affected} of {len(products)} product(s) read."
    if not complete:
        text += " Note: the catalog is larger than this tool reads, so later products are not included."
    if len(rows) > limit:
        text += f" Showing the first {limit}."
    if rows:
        headers = [
            "product_id",
            "title",
            "destination",
            "severity",
            "code",
            "description",
            "attribute",
            "countries",
        ]
        text += "\n\n" + table(headers, rows[:limit])
    return text


@app.tool(
    description="List account-level issues in Merchant Center (policy, setup, suspensions) and their impact.",
    annotations=READ_ONLY,
)
async def get_account_issues(
    language_code: Annotated[str, Field(description="Language for titles and details (BCP-47)")] = "en-US",
    time_zone: Annotated[str, Field(description="IANA time zone for times in the texts")] = "Europe/Oslo",
    account_id: AccountId = None,
) -> str:
    issues, complete = await _get_all(
        f"/accounts/v1/accounts/{_account(account_id)}/issues",
        "accountIssues",
        {"pageSize": 100, "languageCode": language_code, "timeZone": time_zone},
    )
    if not issues:
        return "No account-level issues."
    blocks = []
    for issue in issues:
        lines = [f"## {issue.get('title', '(untitled)')} ({issue.get('severity', '?')})"]
        if issue.get("detail"):
            lines.append(issue["detail"])
        for impacted in issue.get("impactedDestinations", []):
            regions = [
                f"{i.get('regionCode', '?')} {i.get('severity', '?')}" for i in impacted.get("impacts", [])
            ]
            lines.append(
                f"- {impacted.get('reportingContext', '?')}: {', '.join(regions) or 'no regions listed'}"
            )
        if issue.get("documentationUri"):
            lines.append(f"Documentation: {issue['documentationUri']}")
        blocks.append("\n".join(lines))
    if not complete:
        blocks.append("Note: the result was cut off; there are more issues.")
    return "\n\n".join(blocks)


@app.tool(
    description=(
        "Run a Merchant Center Query Language (MCQL) report. Fields are snake_case, SELECT * and OR are not "
        "supported, and ORDER BY fields must be selected. Tables include product_performance_view (requires a "
        "date condition), product_view, price_competitiveness_product_view and price_insights_product_view. "
        "Example: SELECT offer_id, clicks FROM product_performance_view WHERE date DURING LAST_30_DAYS "
        "ORDER BY clicks DESC LIMIT 20"
    ),
    annotations=READ_ONLY,
)
async def search_reports(
    query: Annotated[str, Field(description="MCQL query")],
    page_size: Annotated[int, Field(ge=1, le=1000, description="Rows per page")] = 100,
    page_token: PageToken = None,
    account_id: AccountId = None,
) -> str:
    data = await _search(_account(account_id), query, page_size, page_token)
    rows = data.get("results", [])
    if not rows:
        return _with_next_page("No rows.", data)
    lines = [json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in rows]
    return _with_next_page(f"{len(rows)} row(s), one JSON object per line:\n\n" + "\n".join(lines), data)


async def _search(account: str, query: str, page_size: int, page_token: str | None = None) -> dict:
    body = {"query": query, "pageSize": page_size}
    if page_token:
        body["pageToken"] = page_token
    return await _client().merchant("POST", f"/reports/v1/accounts/{account}/reports:search", body=body)


@app.tool(
    description=(
        "Impressions, clicks and click-through rate per product in Google (ads and free listings), for a period "
        "or per day, sorted by clicks. Products with no impressions or clicks are not returned."
    ),
    annotations=READ_ONLY,
)
async def product_performance(
    start_date: Annotated[
        str | None, Field(description="YYYY-MM-DD. Default: 28 days ending at end_date")
    ] = None,
    end_date: Annotated[str | None, Field(description="YYYY-MM-DD, inclusive. Default: yesterday")] = None,
    by_day: Annotated[
        bool, Field(description="One row per product and day instead of the whole period")
    ] = False,
    offer_ids: Annotated[list[str] | None, Field(description="Only these offer IDs")] = None,
    marketing_method: Annotated[
        Literal["ADS", "ORGANIC", "AFFILIATE"] | None, Field(description="Only this kind of traffic")
    ] = None,
    include_title: Annotated[
        bool, Field(description="Include titles. A product renamed in the period gets one row per title.")
    ] = True,
    limit: Annotated[int, Field(ge=1, le=1000, description="Max rows")] = 100,
    account_id: AccountId = None,
) -> str:
    end = iso_date(end_date) if end_date else (date.today() - timedelta(days=1)).isoformat()
    start = iso_date(start_date) if start_date else (date.fromisoformat(end) - timedelta(days=27)).isoformat()
    if start > end:
        raise InputError(f"start_date {start} is after end_date {end}")

    segments = (["date"] if by_day else []) + ["offer_id"] + (["title"] if include_title else [])
    conditions = [f"date BETWEEN '{start}' AND '{end}'"]
    if offer_ids:
        conditions.append(f"offer_id IN ({', '.join(mcql_string(o) for o in offer_ids)})")
    if marketing_method:
        conditions.append(f"marketing_method = '{marketing_method}'")
    query = (
        f"SELECT {', '.join(segments)}, impressions, clicks, click_through_rate "
        f"FROM product_performance_view WHERE {' AND '.join(conditions)} "
        f"ORDER BY {'date DESC, ' if by_day else ''}clicks DESC, impressions DESC LIMIT {limit}"
    )

    account = _account(account_id)
    results: list[dict] = []
    token = None
    while True:
        # A page may hold fewer rows than requested, so only a missing token means the end.
        data = await _search(account, query, limit, token)
        results += data.get("results", [])
        token = data.get("nextPageToken")
        if not token or len(results) >= limit:
            break

    heading = f"Product performance {start} to {end}" + (
        f", {marketing_method} only" if marketing_method else ""
    )
    if not results:
        return f"{heading}: no rows."
    rows = []
    for result in results[:limit]:
        view = result.get("productPerformanceView", {})
        row = [format_date(view.get("date"))] if by_day else []
        row.append(view.get("offerId"))
        if include_title:
            row.append(view.get("title"))
        row += [
            view.get("impressions", "0"),
            view.get("clicks", "0"),
            f"{view.get('clickThroughRate', 0):.2%}",
        ]
        rows.append(row)
    text = f"{heading}\n\n" + table([*segments, "impressions", "clicks", "ctr"], rows)
    if len(results) >= limit:
        text += f"\n\nStopped at limit={limit}; there may be more rows."
    return text


# --- Google Analytics 4 ------------------------------------------------------------------------


async def _run_report(
    property_id: str,
    dimensions: list[str],
    metrics: list[str],
    start_date: str,
    end_date: str,
    order_by: list[str] | None = None,
    limit: int = 100,
    **extra: object,
) -> dict:
    body: dict = {
        "dimensions": [{"name": name} for name in dimensions],
        "metrics": [{"name": name} for name in metrics],
        "dateRanges": [{"startDate": start_date, "endDate": end_date}],
        "limit": str(limit),
        **{key: value for key, value in extra.items() if value is not None},
    }
    if order_by:
        body["orderBys"] = [_order_by(field, dimensions, metrics) for field in order_by]
    return await _client().analytics("POST", f"/v1beta/properties/{property_id}:runReport", body=body)


def _order_by(field: str, dimensions: list[str], metrics: list[str]) -> dict:
    name = field.removeprefix("-")
    if name in metrics:
        order: dict = {"metric": {"metricName": name}}
    elif name in dimensions:
        order = {"dimension": {"dimensionName": name}}
    else:
        raise InputError(f"order_by field '{name}' must be one of the requested dimensions or metrics")
    return {**order, "desc": field.startswith("-")}


@app.tool(
    description="Run a GA4 report with any dimensions and metrics. Use get_metadata to find valid names.",
    annotations=READ_ONLY,
)
async def run_report(
    metrics: Annotated[list[str], Field(min_length=1, description="E.g. ['sessions', 'purchaseRevenue']")],
    dimensions: Annotated[list[str] | None, Field(description="E.g. ['date', 'sessionSourceMedium']")] = None,
    start_date: GaDate = "28daysAgo",
    end_date: GaDate = "yesterday",
    dimension_filter: Annotated[
        dict | None,
        Field(
            description=(
                "GA4 FilterExpression on dimensions, e.g. {'filter': {'fieldName': 'country', 'stringFilter': "
                "{'matchType': 'EXACT', 'value': 'Norway'}}}. Combine with andGroup, orGroup, notExpression."
            )
        ),
    ] = None,
    metric_filter: Annotated[dict | None, Field(description="GA4 FilterExpression on metrics")] = None,
    order_by: Annotated[
        list[str] | None, Field(description="Requested fields to sort by; prefix with '-' for descending")
    ] = None,
    limit: Annotated[int, Field(ge=1, le=1000, description="Max rows")] = 100,
    offset: Annotated[int, Field(ge=0, description="Rows to skip, for paging")] = 0,
    property_id: PropertyId = None,
) -> str:
    report = await _run_report(
        _property(property_id),
        dimensions or [],
        metrics,
        start_date,
        end_date,
        order_by,
        limit,
        offset=str(offset),
        dimensionFilter=dimension_filter,
        metricFilter=metric_filter,
    )
    total, shown = report.get("rowCount", 0), len(report.get("rows", []))
    meta = report.get("metadata", {})
    heading = (
        f"GA4 {start_date} to {end_date}: {shown} of {total} row(s). "
        f"Currency: {meta.get('currencyCode', '?')}, time zone: {meta.get('timeZone', '?')}."
    )
    lines = [
        heading,
        *report_notes(report),
        "",
        report_table(report),
    ]
    if shown and offset + shown < total:
        lines += ["", f"More results: offset = {offset + shown}"]
    return "\n".join(lines)


@app.tool(
    description="Find GA4 dimension and metric names for run_report, including the property's custom ones.",
    annotations=READ_ONLY,
)
async def get_metadata(
    search: Annotated[
        str | None,
        Field(
            description="Text to match in name, category or description. Without it, only names are listed."
        ),
    ] = None,
    kind: Annotated[Literal["dimensions", "metrics"] | None, Field(description="Only this kind")] = None,
    property_id: PropertyId = None,
) -> str:
    data = await _client().analytics("GET", f"/v1beta/properties/{_property(property_id)}/metadata")
    parts = []
    for section in (kind,) if kind else ("dimensions", "metrics"):
        fields = data.get(section, [])
        if search:
            keys = ("apiName", "uiName", "category", "description")
            fields = [f for f in fields if search.lower() in " ".join(f.get(k, "") for k in keys).lower()]
            body = table(keys, [[f.get(k) for k in keys] for f in fields]) if fields else "No matches."
        else:
            by_category: dict[str, list[str]] = {}
            for field in fields:
                by_category.setdefault(field.get("category", "Other"), []).append(field.get("apiName", "?"))
            body = "\n".join(f"- {category}: {', '.join(names)}" for category, names in by_category.items())
        parts.append(f"## {section.capitalize()} ({len(fields)})\n\n{body or 'None.'}")
    return "\n\n".join(parts)


@app.tool(
    description=(
        "GA4 e-commerce overview for a period: sessions, purchases and revenue in total and per session "
        "source/medium, plus top items by revenue."
    ),
    annotations=READ_ONLY,
)
async def ecommerce_summary(
    start_date: GaDate = "28daysAgo",
    end_date: GaDate = "yesterday",
    top: Annotated[int, Field(ge=1, le=100, description="Rows in each list")] = 15,
    property_id: PropertyId = None,
) -> str:
    prop = _property(property_id)
    metrics = ["sessions", "ecommercePurchases", "purchaseRevenue"]
    # Item-scoped metrics get a report of their own instead of being mixed with session data.
    totals, sources, items = await asyncio.gather(
        _run_report(prop, [], metrics, start_date, end_date),
        _run_report(
            prop,
            ["sessionSourceMedium"],
            metrics,
            start_date,
            end_date,
            ["-purchaseRevenue", "-sessions"],
            top,
        ),
        _run_report(
            prop,
            ["itemId", "itemName"],
            ["itemsViewed", "itemsPurchased", "itemRevenue"],
            start_date,
            end_date,
            ["-itemRevenue", "-itemsPurchased"],
            top,
        ),
    )
    currency = totals.get("metadata", {}).get("currencyCode", "?")
    parts = [f"# GA4 e-commerce {start_date} to {end_date} (currency: {currency})"]
    for title, report in (("Total", totals), ("By source / medium", sources), ("Top items", items)):
        shown, total = len(report.get("rows", [])), report.get("rowCount", 0)
        suffix = f" ({shown} of {total})" if total > shown else ""
        parts.append("\n".join([f"## {title}{suffix}", *report_notes(report), "", report_table(report)]))
    return "\n\n".join(parts)


def main() -> None:
    parser = argparse.ArgumentParser(prog="mcp-google-shop")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="MCP transport to serve over (default: stdio)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind (streamable-http only)")
    parser.add_argument("--port", type=int, default=8000, help="Port to bind (streamable-http only)")
    parser.add_argument(
        "--path", default="/mcp", help="HTTP path for the MCP endpoint (streamable-http only)"
    )
    args = parser.parse_args()

    _client()  # fail fast if the service account key is missing or malformed

    if args.transport == "streamable-http":
        app.run(transport="streamable-http", host=args.host, port=args.port, streamable_http_path=args.path)
    else:
        app.run()


if __name__ == "__main__":
    main()
