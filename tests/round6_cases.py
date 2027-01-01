"""Round 6. Shared input bytes and buyer outcomes, independent of either importer."""

from __future__ import annotations

import csv
import io
import itertools
import json
from dataclasses import dataclass

from round4_cases import Row
from round5_cases import Trial, nested, table

FORMATS = ("csv", "flat", "major", "compiled")
MARK = "\ufeff"
PAIRS = (("s-X", "\ua7f1-X"), ("a-X", "\U0001ccd6-X"))
LIMIT = 2**53 - 1
REJECT, MANUAL = "rejected", "manual"


@dataclass(frozen=True)
class Case:
    key: str
    source: str
    query: str
    expected: str | dict
    native: bool = False

    @property
    def csv(self):
        return self.key.split("_")[1] == "csv"


def choice(vid, sku, stock, *, kind="id", shipping=True, pid=None):
    return {
        "id": vid,
        "sku": sku,
        "kind": kind,
        "stock": stock,
        "shipping": shipping,
        "total": (1983 if shipping else 1083) if stock else None,
        **({"pid": pid} if pid is not None else {}),
    }


def encode(fmt, data):
    """The same rows as a flat array, CSV, nested major units or compiled cents."""
    if fmt == "major":
        return json.dumps(data, ensure_ascii=False)
    rows = []
    data = json.loads(json.dumps(data))
    for p in data["products"]:
        if fmt == "compiled":
            p["product_id"] = p.pop("id")
        for v in p["variants"]:
            if fmt == "compiled":
                v["price_cents"] = int(v.pop("price")) * 100
            else:
                rows.append(dict(title=p["title"], product_id=p["id"], variant=v.pop("title"), **v))
    if fmt == "csv":
        out = io.StringIO()
        writer = csv.DictWriter(out, list(dict.fromkeys(k for r in rows for k in r)))
        writer.writeheader()
        writer.writerows(rows)
        return out.getvalue()
    return json.dumps(rows if fmt == "flat" else data, ensure_ascii=False)


def numeric():
    for fmt in FORMATS:
        for key, val, spelling in (
            ("decimal", 81.0, "81"),
            ("zero", 0, "0"),
            ("negative_zero", -0.0, "0"),
            ("opaque", "81.0", "81.0"),
            ("padded", "0081", "0081"),
            ("max", LIMIT, str(LIMIT)),
            ("min", -LIMIT, str(-LIMIT)),
            ("big_string", str(LIMIT + 1), str(LIMIT + 1)),
        ):
            data = json.loads(nested())
            small, large = data["products"][1]["variants"]
            expected = str(val) if fmt == "csv" else spelling
            small["title"] = expected
            large["variant_id"] = val
            text = encode(fmt, data)
            yield Case(
                f"a_{fmt}_{key}",
                text,
                expected,
                choice(expected, "LARGE", False),
                key in ("decimal", "zero", "opaque"),
            )
            if expected == "81.0":
                yield Case(f"a_{fmt}_{key}_distinct", text, "81", MANUAL)
        for field in ("sku", "variant_id", "id", "product_id"):
            for n, value in enumerate((0, 81.0, 81)):
                if fmt == "csv" and field == "id":
                    continue
                data = json.loads(nested())
                tea = data["products"][1]
                small, large = tea["variants"]
                query = str(value) if fmt == "csv" else str(int(value))
                small["title"] = query
                vid, sku, pid = "99", "LARGE", "42"
                large["variant_id"] = vid
                if field == "product_id":
                    tea["id"] = value
                    pid, query = query, "LARGE"
                elif field == "sku":
                    large["sku"], sku = value, query
                else:
                    large.pop("variant_id")
                    large[field], vid = value, query
                yield Case(
                    f"a_{fmt}_{field}_{n}",
                    encode(fmt, data),
                    query,
                    choice(vid, sku, False, pid=pid),
                    n == 2 and field == "sku",
                )
        if fmt == "csv":
            continue
        # Conversion precedes grouping, uniqueness checks and every fallback.
        for n, (value, spelling) in enumerate(((0, "0"), (81.0, "81"))):
            data = json.loads(nested())
            small, large = data["products"][1]["variants"]
            large.pop("variant_id")
            large["sku"] = value
            yield Case(
                f"a_{fmt}_sku_only_{n}",
                encode(fmt, data),
                spelling,
                choice(spelling, spelling, False),
            )
            small["variant_id"] = spelling
            yield Case(f"a_{fmt}_duplicate_variant_{n}", encode(fmt, data), spelling, REJECT)
            data = json.loads(nested())
            first, second = data["products"]
            first.update(id=spelling, title="Tea")
            second["id"] = value
            # Separate nested products cannot share an ID. Flat rows describe one product.
            goal = choice("81", "LARGE", False, pid=spelling) if fmt == "flat" else REJECT
            yield Case(f"a_{fmt}_duplicate_parent_{n}", encode(fmt, data), "81", goal)
        data = json.loads(nested())
        small, large = data["products"][1]["variants"]
        small["variant_id"], large["variant_id"] = "81.0", 81.0
        same = encode(fmt, data)
        yield Case(f"a_{fmt}_same_digits", same, "81", choice("81", "LARGE", False))
        yield Case(f"a_{fmt}_same_opaque", same, "81.0", choice("81.0", "SMALL", True))
        for n, other in enumerate(("81", 81, 81.0, "81.0", "0081", 0)):
            data = json.loads(nested())
            data["products"][1]["variants"][1].update(variant_id=81.0, id=other)
            yield Case(
                f"a_{fmt}_conflict_{n}",
                encode(fmt, data),
                "81",
                choice("81", "LARGE", False) if n < 3 else REJECT,
                n in (0, 3),
            )
        for n, (token, expected) in enumerate(
            (
                ("81e0", "81"),
                ("8.1e1", "81"),
                ("8100e-2", "81"),
                ("-0e-999", "0"),
                ("9007199254740991.0000000", str(LIMIT)),
                ("-1.50e1", "-15"),
            )
        ):
            data = json.loads(nested())
            data["products"][1]["variants"][1]["variant_id"] = "NUMBER"
            source = encode(fmt, data).replace('"NUMBER"', token)
            yield Case(f"a_{fmt}_exponent_{n}", source, expected, choice(expected, "LARGE", False))


def invalid():
    # Include values for which JSON.parse's binary64 Number alone looks like an integer.
    for fmt in FORMATS[1:]:
        for field in ("id", "variant_id", "sku", "product_id"):
            for n, token in enumerate(
                (
                    "false",
                    "true",
                    "81.5",
                    "9007199254740992",
                    "-9007199254740992",
                    "81.00000000000000001",
                    "9007199254740991.1",
                    "1e-500",
                    "1e500",
                    "NaN",
                    "Infinity",
                    "-Infinity",
                    "{}",
                    "[]",
                )
            ):
                data = json.loads(nested())
                tea = data["products"][1]
                if field == "product_id":
                    tea["id"] = "NUMBER"
                else:
                    v = tea["variants"][1]
                    if field == "id":
                        v.pop("variant_id")
                    v[field] = "NUMBER"
                source = encode(fmt, data).replace('"NUMBER"', token)
                yield Case(
                    f"a_{fmt}_reject_{field}_{n}",
                    source,
                    "81",
                    REJECT,
                    field == "variant_id" and n in (0, 2, 3, 5),
                )
        for key, field, value in (("id", "id", 0), ("sku", "sku", False)):
            data = json.loads(nested())
            data["products"][1]["variants"][1][field] = value
            yield Case(f"a_{fmt}_masked_{key}", encode(fmt, data), "81", REJECT)


def flags():
    for fmt in FORMATS:
        for field in ("in_stock", "available", "requires_shipping"):
            for n, token in enumerate(
                (
                    MARK + "true",
                    "true" + MARK,
                    MARK + "false",
                    "false" + MARK,
                    MARK,
                    "\x1c true \x1f",
                    "\u2003false\u2003",
                    "true",
                    "false",
                )
            ):
                data = json.loads(nested())
                tea = data["products"][1]
                tea["variants"] = tea["variants"][:1]
                v = tea["variants"][0]
                v.pop("available")
                v.update(sku="TEA-1", title="Small")
                if field == "requires_shipping":
                    v["in_stock"] = True
                v[field] = token
                source = encode(fmt, data)
                if fmt == "csv" and n == 0 and field == "in_stock":
                    source = (
                        "title,variant,sku,variant_id,price,currency,in_stock\n"
                        "Desk stand,Original,CONTROL,70,6,USD,true\n"
                        "Tea,Small,TEA-1,80,10,USD,\ufefftrue\n"
                    )
                flag = [None, None, None, None, None, True, False, True, False][n]
                ship = field == "requires_shipping"
                yield Case(
                    f"b_{fmt}_{field}_{n}",
                    source,
                    "TEA-1",
                    choice(
                        "80",
                        "TEA-1",
                        True if ship else flag,
                        shipping=not ship or flag is not False,
                    ),
                    n == (2 if ship else 0) or (ship and n == 8),
                )
        for field in (
            "in_stock",
            "currency",
            "price",
            "sku",
            "variant_id",
            "option1",
            "option2",
            "option3",
            "title",
            "variant",
        ):
            data = json.loads(nested())
            tea = data["products"][1]
            v = tea["variants"][0]
            query = "SMALL"
            expected = REJECT
            if field == "title":
                tea["title"] = MARK + "Tea"
                query, expected = "Tea SMALL", MANUAL
            elif field == "variant" or field.startswith("option"):
                v["title" if field == "variant" else field] = MARK + "Cobalt"
                query, expected = "Cobalt", MANUAL
            elif field in ("sku", "variant_id"):
                v[field] = MARK + "TARGET"
                query, expected = "TARGET", MANUAL
            elif field == "price" and fmt == "compiled":
                source = encode(fmt, data).replace(
                    '"price_cents": 1000', '"price_cents": "\\ufeff"', 1
                )
            else:
                # A bare mark is present. It cannot be silently discarded or inherit a default.
                v[field] = MARK
            if not (field == "price" and fmt == "compiled"):
                source = encode(fmt, data)
            yield Case(f"b_{fmt}_mark_{field}", source, query, expected)
        yield Case(
            f"b_{fmt}_file_bom",
            MARK + encode(fmt, json.loads(nested())),
            "SMALL",
            choice("80", "SMALL", True),
            True,
        )


def spellings():
    for fmt in FORMATS:
        for n, (plain, other) in enumerate(PAIRS):
            for column in ("option1", "title", "label", "option2", "option3"):
                for reverse in (0, 1):
                    data = json.loads(nested())
                    tea = data["products"][1]
                    a, b = tea["variants"]
                    a.update(sku="FIRST", title="Regular")
                    b.update(sku="SECOND", title="Other")
                    q, q2 = plain.lower(), other[:-1] + "x"
                    if column == "title":
                        a["title"] = b["title"] = "Large"
                        tea.update(title=plain, variants=[a])
                        data["products"].append(
                            {"id": "43", "handle": "other", "title": other, "variants": [b]}
                        )
                        if reverse:
                            data["products"][1:] = data["products"][1:][::-1]
                        q, q2 = q + " Large", q2 + " Large"
                    else:
                        field = "title" if column == "label" else column
                        a[field], b[field] = plain, other
                        if reverse:
                            tea["variants"].reverse()
                    key = f"c_{fmt}_{column}_{n}_{reverse}"
                    native = column in ("option1", "title")
                    text = encode(fmt, data)
                    if fmt == "csv" and column in ("option1", "title"):
                        # Also exercise the review's exact headers without explicit product IDs.
                        source = io.StringIO()
                        writer = csv.writer(source, lineterminator="\n")
                        writer.writerow(
                            [
                                "title",
                                "variant",
                                "sku",
                                "variant_id",
                                "price",
                                "currency",
                                "in_stock",
                                "option1",
                            ]
                        )
                        for p in data["products"]:
                            for v in p["variants"]:
                                writer.writerow(
                                    [
                                        p["title"],
                                        v["title"],
                                        v["sku"],
                                        v["variant_id"],
                                        v["price"],
                                        "USD",
                                        str(v["available"]).lower(),
                                        v.get("option1", ""),
                                    ]
                                )
                        text = source.getvalue()
                    yield Case(key, text, q, choice("80", "FIRST", True, kind="option"), native)
                    yield Case(
                        key + "_literal", text, q2, choice("81", "SECOND", False, kind="option")
                    )
                    if column == "title":
                        yield Case(
                            key + "_sku",
                            text,
                            plain.lower() + " FIRST",
                            choice("80", "FIRST", True),
                        )
                        yield Case(key + "_wrong_sku", text, plain.lower() + " SECOND", MANUAL)
        for n, (value, q) in enumerate(
            (
                ("Straße", "STRASSE"),
                ("ÉCO", "éco"),
                ("ＡＢ", "ab"),
                ("K", "k"),
                ("Office", "Oﬃce"),
                ("Café", "Cafe\u0301"),
                ("ＥＵ/ＵＫ plug", "EU/UK"),
                ("A / Ｂ", "b"),
                ("A · Ｂ", "A · B"),
                ("A | Ｂ", "b"),
                ("\ua7f1-X", "s-x"),
                ("\U0001ccd6-X", "a-x"),
            )
        ):
            data = json.loads(nested())
            data["products"][1]["variants"][0]["title"] = value
            yield Case(f"c_{fmt}_near_{n}", encode(fmt, data), q, MANUAL)
            data["products"][1].update(title=value)
            data["products"][1]["variants"][0]["title"] = "Small"
            for k, suffix in enumerate(("SMALL", "Small", "80")):
                yield Case(f"c_{fmt}_parent_{n}_{k}", encode(fmt, data), q + " " + suffix, MANUAL)
        if fmt != "csv":
            for field, shape in (
                ("selectedOptions", [{"value": "ＡＢ"}]),
                ("option_values", ["ＡＢ"]),
                ("attributes", [{"option": "ＡＢ"}]),
            ):
                data = json.loads(nested())
                data["products"][1]["variants"][0][field] = shape
                text = encode(fmt, data)
                yield Case(f"c_{fmt}_{field}", text, "ab", MANUAL)
                yield Case(
                    f"c_{fmt}_{field}_literal",
                    text,
                    "ＡＢ",
                    choice("80", "SMALL", True, kind="option"),
                )


def cases():
    for make in (numeric, invalid, flags, spellings):
        yield from make()


def variations():
    """1,152 independent negative controls. A similar prefix cannot authorize a suffix."""
    aliases = (
        *PAIRS,
        ("Café", "Cafe\u0301"),
        ("Office", "Oﬃce"),
        ("STRASSE", "Straße"),
        ("AZ", "ＡＺ"),
    )
    axes = (
        aliases,
        ("{}", "Kit {}", "{} Kit"),
        ("FIRST", "80", "Blue", "Blue Large"),
        (0, 1, 2, 3),
        (False, True),
        (0, 9),
    )
    for n, ((near, actual), template, suffix, stock, reverse, depth) in enumerate(
        itertools.product(*axes)
    ):
        title = template.format(actual)
        target = (title, Row(80, "Blue / Large", "FIRST", 10, bool(stock & 1), ("Blue", "Large")))
        other = (title + " Case", Row(81, "Large", "SECOND", 5, bool(stock & 2)))
        rows = [(title, Row(101 + i, "Other", f"OTHER-{i}")) for i in range(depth)]
        rows.extend([other, target] if reverse else [target, other])
        yield Trial(f"pair_{n}", table(rows), template.format(near) + " " + suffix)
