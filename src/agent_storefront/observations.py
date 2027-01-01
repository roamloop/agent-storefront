"""Neutral labels shared by live reads, archived receipts and offline exports."""

from __future__ import annotations

UCP_PATH = "/.well-known/ucp"
ACCESS_CODES = (401, 402, 403, 407, 429, 430, 451)
ACCESS_RESULTS = ("restricted", "rate-limited", "challenge response")


def access_result(code):
    """Describe the status observed without inferring why it was returned."""
    if code == 429:
        return "rate-limited"
    if code in ACCESS_CODES:
        return "restricted"
    return None


def receipt_outcome(code, outcome):
    """Keep transport status separate from an application error in a 200 envelope."""
    if result := access_result(code):
        return result
    if outcome == "challenge":
        return "challenge response"
    if code in (404, 410) and outcome in ("not_found", "HTTP 404", "HTTP 410"):
        return f"HTTP {code}"
    return outcome


def document_result(code, path, outcome, detected=False):
    result = receipt_outcome(code, outcome)
    if code in (404, 410) and result == f"HTTP {code}":
        return f"HTTP {code} at {path}"
    if result and result != "ok":
        return result
    return "detected" if detected else "other-content"


def status_receipt(row):
    """Return the endpoint and receipt explaining an interrupted or unavailable sample."""
    receipts = row["receipts"]
    status = row["status"]
    for label, r in receipts.items():
        code = r["http_status"]
        if status in ACCESS_RESULTS and r["outcome"] == status:
            return label, r
        if status == "unavailable" and (
            (code or 0) >= 500 or r["outcome"] in ("timeout", "unavailable")
        ):
            return label, r
        if status == "robots-restricted" and r["outcome"] == "disallowed":
            return label, r
    if status in ("redirect", "robots-unconfirmed", "crawl-delay"):
        return "robots", receipts["robots"]
    return None, None


def describe_status(row):
    _, receipt = status_receipt(row)
    if not receipt:
        return row["status"]
    if receipt["http_status"] is not None:
        return f"HTTP {receipt['http_status']} ({row['status']})"
    if receipt["outcome"] == "timeout":
        return "timeout (unavailable)"
    return row["status"]


def annotate(row):
    """Attach endpoint detail to the sample without treating every HTTP 200 as a valid profile."""
    receipts = row["receipts"]
    for r in receipts.values():
        r["outcome"] = receipt_outcome(r["http_status"], r["outcome"])
        if r["outcome"] in ACCESS_RESULTS:
            row["status"] = r["outcome"]
    ucp = receipts.get("ucp")
    row["ucp_http_code"] = ucp["http_status"] if ucp else None
    row["ucp_status"] = (
        document_result(
            ucp["http_status"], UCP_PATH, ucp["outcome"], row["ucp_status"] == "detected"
        )
        if ucp
        else "unobserved"
    )
    label, event = status_receipt(row)
    row["status_endpoint"] = label
    row["status_http_code"] = event["http_status"] if event else None
    if "prior" in row:
        annotate(row["prior"])
    return row


def describe_ucp(row):
    label, code = row["ucp_status"], row["ucp_http_code"]
    if code is None or label.startswith("HTTP "):
        return label
    return f"HTTP {code} ({label})"
