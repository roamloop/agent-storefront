"""Validate every operator-supplied URL before scheduling any public reads."""

import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from agent_storefront.transport import split_store


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Target names must be unique")
    return result


def operator_targets(parser, path, *, origins_only=False):
    if path is None:
        parser.error("Supply --targets FILE with your authorized HTTPS stores")
    if path.resolve() == Path(__file__).with_name("brands.json").resolve():
        parser.error(
            "The archived manifest is for offline replay only. Supply your own --targets FILE"
        )
    try:
        entries = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
        if not isinstance(entries, dict) or not entries:
            raise ValueError("Expected a nonempty JSON object mapping labels to HTTPS URLs")
        targets, hosts = {}, set()
        for name, url in entries.items():
            if not re.fullmatch(r"[\w][\w ’'&.,()-]{0,95}", name):
                raise ValueError("Use plain, distinct store labels")
            if (
                not isinstance(url, str)
                or not url.startswith("https://")
                or url != url.strip()
                or "?" in url
                or "#" in url
            ):
                raise ValueError("Use HTTPS URLs without query strings or fragments")
            origin, page = split_store(url)
            if origin in hosts:
                raise ValueError("List each store origin once")
            if origins_only and page != "/":
                raise ValueError("Use store origins only for the legacy document scan")
            if (
                urlsplit(url).netloc.lower() != origin[8:]
                and urlsplit(url).netloc.lower() != origin[8:] + ":443"
            ):
                raise ValueError("Use canonical store hostnames")
            hosts.add(origin)
            targets[name] = origin + ("" if page == "/" else page)
        return targets
    except (ValueError, OSError) as exc:
        parser.error(f"Invalid --targets file. {exc}")
