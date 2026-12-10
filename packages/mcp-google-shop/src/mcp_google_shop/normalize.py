import base64
import re
from collections.abc import Iterable, Sequence
from datetime import date

from mcp.server.mcpserver.exceptions import ToolError


class InputError(ToolError):
    """An argument is missing or malformed. The message is shown to the caller."""


def numeric_id(value: str, prefix: str) -> str:
    """Accept '123' or '<prefix>/123' and return '123'."""
    candidate = value.strip().removeprefix(f"{prefix}/")
    if not re.fullmatch(r"[0-9]+", candidate):
        raise InputError(f"'{value}' is not a valid ID (expected digits, or '{prefix}/<digits>')")
    return candidate


def product_segment(product_id: str) -> str:
    """Encode 'language~feed_label~offer_id' (or a full resource name) as a URL-safe path segment."""
    plain = re.sub(r"^accounts/\d+/products/", "", product_id.strip())
    if plain.count("~") < 2:
        raise InputError(
            f"'{product_id}' is not a product ID (expected 'language~feed_label~offer_id', e.g. 'no~NO~123'). "
            "Use list_products to find it."
        )
    return base64.urlsafe_b64encode(plain.encode()).decode().rstrip("=")


def product_id_of(product: dict) -> str:
    return product.get("name", "").split("/products/", 1)[-1]


def iso_date(value: str) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise InputError(f"'{value}' is not a valid date (expected YYYY-MM-DD)") from None


def mcql_string(value: str) -> str:
    """Quote a string literal. MCQL documents no escape syntax, so unsafe characters are rejected."""
    if re.search(r"['\"\\\n\r]", value):
        raise InputError(f"{value!r} contains quotes, backslashes or line breaks, which MCQL cannot escape")
    return f"'{value}'"


def format_price(price: dict | None) -> str:
    if not price or price.get("amountMicros") is None:
        return ""
    return f"{int(price['amountMicros']) / 1_000_000:.2f} {price.get('currencyCode', '')}".strip()


def format_date(value: dict | None) -> str:
    if not value:
        return ""
    return f"{value.get('year', 0):04d}-{value.get('month', 0):02d}-{value.get('day', 0):02d}"


def destination_summary(product: dict) -> str:
    """E.g. 'SHOPPING_ADS: approved NO; FREE_LISTINGS: disapproved NO'."""
    parts = []
    for status in product.get("productStatus", {}).get("destinationStatuses", []):
        states = [
            f"{label} {','.join(status[key])}"
            for key, label in (
                ("approvedCountries", "approved"),
                ("pendingCountries", "pending"),
                ("disapprovedCountries", "disapproved"),
            )
            if status.get(key)
        ]
        parts.append(f"{status.get('reportingContext', '?')}: {', '.join(states) or 'no countries'}")
    return "; ".join(parts)


def table(headers: Sequence[str], rows: Iterable[Sequence[object]]) -> str:
    def line(cells: Sequence[object]) -> str:
        return "| " + " | ".join(_cell(c) for c in cells) + " |"

    return "\n".join([line(headers), "|" + "---|" * len(headers), *(line(row) for row in rows)])


def _cell(value: object) -> str:
    return " ".join(str("" if value is None else value).split()).replace("|", "\\|")


def report_table(report: dict) -> str:
    headers = [h["name"] for h in report.get("dimensionHeaders", []) + report.get("metricHeaders", [])]
    rows = [
        [v.get("value", "") for v in row.get("dimensionValues", []) + row.get("metricValues", [])]
        for row in report.get("rows", [])
    ]
    return table(headers, rows) if rows else "No rows."


def report_notes(report: dict) -> list[str]:
    """Caveats that change how the numbers should be read."""
    meta = report.get("metadata", {})
    notes = []
    if meta.get("emptyReason"):
        notes.append(f"Empty because: {meta['emptyReason']}")
    if meta.get("subjectToThresholding"):
        notes.append("Some rows may be withheld by GA4 (thresholding).")
    if meta.get("dataLossFromOtherRow"):
        notes.append("Some rows are rolled into '(other)'.")
    if meta.get("samplingMetadatas"):
        notes.append("The report is based on sampled data.")
    if meta.get("dataTruncationReasons"):
        notes.append("GA4 truncated the data in this report.")
    return notes
