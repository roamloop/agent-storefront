"""Minimize optional smoke-test evidence before writing any merchant responses to disk."""

import hashlib
import json
import re
from urllib.parse import urlsplit

from agent_storefront.scanner import DOCS


def digest(value):
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def store_origin(url):
    from agent_storefront.transport import split_store

    if not url.startswith("https://") or urlsplit(url).query or urlsplit(url).fragment:
        raise ValueError("Use an approved HTTPS store origin without parameters")
    base, path = split_store(url)
    if path != "/":
        raise ValueError("Use a store origin")
    return base


def handoff_receipt(url):
    """Bind the original URL digest to the same path with a one-way variant reference."""
    aliased = re.sub(
        r"(?<=/buy/)\d+(?=:)|(?<=/cart/)\d+(?=:)|(?<=add-to-cart=)\d+(?=&)",
        lambda match: digest(match[0]),
        url,
    )
    return {
        "checkout_url_sha256": digest(url),
        "checkout_binding_sha256": digest(aliased + "\n" + digest(url)),
    }


PRIVATE_FIELDS = {
    "command",
    "url",
    "excerpt",
    "description",
    "error",
    "title",
    "product",
    "sku",
    "product_id",
    "variant_id",
    "handle",
    "product_id_or_handle",
    "query",
    "question",
    "topic",
}


def public_record(value):
    """Retain machine fields, replacing prose, commands and URLs with digests."""
    if isinstance(value, list):
        return [public_record(v) for v in value]
    if not isinstance(value, dict):
        return value
    clean = {}
    for k, v in value.items():
        if k == "next_step":
            continue
        if k == "checkout_url":
            if v:
                clean.update(handoff_receipt(v))
        elif k in PRIVATE_FIELDS:
            if v is not None and v != "":
                clean[k + "_sha256"] = digest(v)
        else:
            clean[k] = public_record(v)
    if "observations" in clean and "ucp" in clean:
        for channel, path in DOCS:
            code = clean["observations"].get(channel)
            if code in (404, 410):
                label = f"HTTP {code} at {path}"
                if channel == "llms":
                    clean["llms_txt"] = label
                elif channel == "mcp_index":
                    clean["mcp"]["index"] = label
                else:
                    clean[channel]["status"] = label
    return clean


def terminal_record(record):
    """Record the receipt of a link without publishing a runnable command or purchase URL."""
    clean = public_record(record)
    display = clean.pop("stderr")
    pattern = r"https://([a-zA-Z0-9.-]+)/(buy|cart)/(\d+):1"
    link = re.search(pattern, display)
    assert "in stock" in display and "SKU " in display and "Ctrl-D exits." in display
    host = urlsplit(record["command"][-1]).hostname
    if link:
        assert link[1] == host
        clean.update(
            path_type=link[2], variant_id_sha256=digest(link[3]), **handoff_receipt(link[0])
        )
    else:
        assert "No automatic link" in display
    clean.update(
        stderr_sha256=digest(display),
        store=host,
        sku_lines=display.count("SKU "),
        stock_shown=True,
        ready=True,
    )
    return clean
