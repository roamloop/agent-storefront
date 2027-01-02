"""Round 7 source bytes. Substitute numeric tokens after serialization to avoid rounding."""

import json
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures" / "round7"
LAYOUTS = ("flat", "major", "compiled")
OPTIONS = (
    "selectedOptions",
    "option1",
    "option2",
    "option3",
    "option_values",
    "attributes",
    "attributes.value",
    "title",
)
UNSAFE = (
    "true",
    "false",
    "[]",
    "[81]",
    "{}",
    "81.5",
    "81.0000000000000001",
    "1e-400",
    "9007199254740992",
    "-9007199254740992",
    "9007199254740991.1",
)
FLAGS = (
    ("1.0", True),
    ("0.0", False),
    ("1", True),
    ("0", False),
    ("10e-1", True),
    ("-0e-400", False),
    ("true", True),
    ("false", False),
    ('"yes"', True),
    ('"https://schema.org/OutOfStock"', False),
    ('"1.0"', None),
    ('"\\ufefftrue"', None),
    ('"false\\ufeff"', None),
    ("[true]", None),
    ("[false]", None),
    ("[1]", None),
    ("[0]", None),
    ("{}", None),
    ("1.0000000000000001", None),
    ("0.99999999999999999", None),
    ("1e-400", None),
    ("-1e-400", None),
    ("0.5", None),
    ("2", None),
    ("null", None),
)


def fixture(name):
    return (FIXTURES / (name + ".json")).read_text(encoding="utf-8")


def public(field="id", token="81.0", reverse=False):
    data = json.loads(fixture("products"))
    tea = data["products"][1]
    large = tea["variants"][1]
    if field in ("product_id", "handle"):
        tea["id" if field == "product_id" else "handle"] = "TOKEN"
    else:
        large["id"] = 99
        large[field] = "TOKEN"
    if reverse:
        tea["variants"].reverse()
    return json.dumps(data).replace('"TOKEN"', token)


def encode(rows, layout):
    if layout == "flat":
        return json.dumps(rows)
    products = {}
    for row in rows:
        name = row.pop("title")
        pid = "product_id" if layout == "compiled" else "id"
        product = products.setdefault(name, {pid: name.lower(), "title": name, "variants": []})
        row["title"] = row.pop("variant", "")
        price = row.pop("price_usd")
        if layout == "compiled":
            row["price_cents"] = int(price) * 100
        else:
            row["price"] = price
        row["currency"] = "USD"
        product["variants"].append(row)
    return json.dumps({"products": list(products.values())})


def flag(field, token, layout="flat", reverse=False):
    rows = json.loads(fixture("ship" if field == "requires_shipping" else "stock"))
    if field == "available":
        del rows[1]["in_stock"]
    rows[1][field] = "TOKEN"
    if reverse:
        rows.reverse()
    return encode(rows, layout).replace('"TOKEN"', token)


def fallback_handle(token, layout):
    raw = json.loads(flag("in_stock", "1.0", layout))
    if layout == "flat":
        tea = raw[1]
    else:
        tea = raw["products"][1]
        tea.pop("id" if layout == "major" else "product_id")
    tea["handle"] = "TOKEN"
    return json.dumps(raw).replace('"TOKEN"', token)


def pair(field="selectedOptions", token="81.0", reverse=False, layout="flat", first="81"):
    rows = json.loads(fixture("pair"))
    for row, val in zip(rows[1:], ("FIRST", "SECOND")):
        del row["selectedOptions"]
        if field == "title":
            row["variant"] = val
        elif field == "selectedOptions":
            row[field] = [{"value": val}]
        elif field == "option_values":
            row[field] = [val]
        elif field.startswith("attributes"):
            row["attributes"] = [{"value" if "." in field else "option": val}]
        else:
            row[field] = val
    if reverse:
        rows[1:] = reversed(rows[1:])
    return encode(rows, layout).replace('"FIRST"', first).replace('"SECOND"', token)
