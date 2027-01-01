"""Round 5 report examples and a deterministic reconstruction of its seven mutation groups.

The independent review published counts and examples, not its generated files.
Each expected action below is specified by construction, before either matcher runs.
"""

from __future__ import annotations

import csv
import io
import json
import string
from dataclasses import dataclass

from round4_cases import EXCLUSIONS, MANUAL, PROSE, Case, Row

GROUPS = {
    "punctuation": 1584,
    "exclusion": 1248,
    "compatibility": 1600,
    "color": 1200,
    "fold": 144,
    "delimiter": 117,
    "tie": 90,
}


@dataclass(frozen=True)
class Trial:
    key: str
    source: str
    query: str
    expected: str = MANUAL  # ID, click:ID (sold-out option), or manual
    choices: tuple[str, ...] = ()  # IDs a person must be able to distinguish

    def input(self):
        return [self.key, self.source, self.query, self.choices]


def trial(key, title, rows, query, expected=MANUAL):
    return Trial(key, Case(key, title, tuple(rows), query).csv(), query, expected)


def table(rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        (
            "title",
            "variant",
            "sku",
            "variant_id",
            "price",
            "currency",
            "in_stock",
            "option1",
            "option2",
        )
    )
    w.writerow(("Desk stand", "Original", "CONTROL", "70", "6", "USD", "true", "", ""))
    for title, v in rows:
        w.writerow(
            (
                title,
                v.label,
                v.sku,
                v.vid,
                v.price,
                "USD",
                str(v.available).lower(),
                *v.options,
                *([""] * (2 - len(v.options))),
            )
        )
    return buf.getvalue()


def overlaps():
    # Five competing pairs. Verify both independent readings, then both row
    # orders, then a variant for which only the shorter reading qualifies.
    for n, (left, right, q, single) in enumerate(
        (
            (
                ("Camera", Row(81, "Body", "Pro EU", 420, False)),
                ("Camera Pro", Row(80, "Accessory", "EU", 20)),
                "Camera Pro EU",
                "81",
            ),
            (
                ("Trail", Row(81, "Bottle", "Flask XL", 42)),
                ("Trail Flask", Row(80, "Cap", "XL", 7)),
                "Trail Flask XL",
                "81",
            ),
            (
                ("Travel cup", Row(81, "Red / Large", "RED-L", 12, False, ("Red", "Large"))),
                ("Travel cup Red", Row(80, "Blue / Large", "BLUE-L", 10, True, ("Blue", "Large"))),
                "Travel cup Red Large",
                "click:81",
            ),
            (
                ("旅行杯", Row(81, "红色 / 大号", "RED-L", 12, False, ("红色", "大号"))),
                ("旅行杯 红色", Row(80, "蓝色 / 大号", "BLUE-L", 10, True, ("蓝色", "大号"))),
                "旅行杯 红色 大号",
                "click:81",
            ),
            (
                ("Flash", Row(81, "Pro EU", "FP", 35)),
                ("Flash Pro", Row(80, "Battery", "EU", 6)),
                "Flash Pro EU",
                "81",
            ),
        )
    ):
        for rev in (0, 1):
            pair = (left, right)[:: -1 if rev else 1]
            yield Trial(f"overlap_{n}_{rev}", table(pair), q, MANUAL, ("80", "81"))
            other = (right[0], Row(82, "Other", "OTHER"))
            rows = (other, left) if rev else (left, other)
            yield Trial(f"shorter_{n}_{rev}", table(rows), q, single)
        yield Trial(f"alone_{n}_0", table([left]), q, single)
        yield Trial(f"alone_{n}_1", table([right]), q, "80")
        # A stand-alone whole label can also compete with a scoped reading.
        whole = ("Separate", Row(82, q, "C", 99))
        yield Trial(f"whole_{n}", table([whole, right]), q, MANUAL, ("80", "82"))
        yield Trial(f"whole_rev_{n}", table([right, whole]), q, MANUAL, ("80", "82"))


def boundary():
    header = "title,variant,sku,variant_id,price,currency,in_stock\n"
    start = "Desk stand,Original,CONTROL,70,6,USD,true\n"
    other = "Tea,Large,tea-1,81,22,USD,false\n"
    for n, sku in enumerate(("\ufeffTEA-1", "TEA-1\ufeff", "TEA\ufeff-1")):
        for quoted in (0, 1):
            token = f'"{sku}"' if quoted else sku
            first = f"Tea,Small,{token},80,10,USD,true\n"
            for k, (rows, q, outcome) in enumerate(
                (
                    (first + other, "TEA-1", "81"),
                    (first, "TEA-1", MANUAL),
                    (first + other, sku, "80"),
                    (other + first, "TEA-1", "81"),
                )
            ):
                yield Trial(f"bom_{n}_{quoted}_{k}", header + start + rows, q, outcome)
    # Both endRow paths, with the SKU in the final field, and a true file BOM.
    for k, end in enumerate(("", "\n", "\r\n")):
        yield Trial(
            f"end_{k}",
            "\ufefftitle,variant,variant_id,price,currency,in_stock,sku\n"
            "Desk stand,Original,70,6,USD,true,CONTROL\n"
            "Tea,Large,81,22,USD,false,tea-1\n"
            "Tea,Small,80,10,USD,true,\ufeffTEA-1" + end,
            "TEA-1",
            "81",
        )


def sold():
    near = Row(80, "Blue (not Red)", "MUG-BLUE")
    red = Row(81, "Red", "MUG-RED", 12, False)
    for k, rows in enumerate(((near, red), (red, near))):
        for n, q in enumerate(
            ("Red", "Travel cup Red", "Red Travel cup", "MUG-RED", "81", "Travel cup MUG-RED")
        ):
            yield trial(f"sold_{k}_{n}", "Travel cup", rows, q, "click:81" if n < 3 else "81")
    for k, sku in enumerate(("TEA-11", "TEA-1", "RL-L")):
        yield trial(f"sold_direct_{k}", "Set", [near, Row(81, "Large", sku, 22, False)], sku, "81")


def unicode_ids():
    for n, (left, right) in enumerate(
        (("s-X", "\ua7f1-X"), ("a-X", "\U0001ccd6-X"), ("STRASSE", "Straße"), ("AZ", "ＡＺ"))
    ):
        rows = (Row(80, "Regular", left), Row(81, "Other", right, 22, False))
        for m, (q, outcome) in enumerate(
            (
                (left.lower(), "80"),
                (left, "80"),
                (right, "81"),
                ("Set " + left.lower(), "80"),
                ("Set " + right, "81"),
            )
        ):
            yield trial(f"unicode_{n}_{m}", "Set", rows, q, outcome)
    for n, sku in enumerate(("Straße", "ＡＢ～Ｃ", "K-1", "ÉCO", "\ua7f1-X", "\U0001ccd6-X")):
        q = ("STRASSE", "ab~c", "k-1", "éco", "s-x", "a-x")[n]
        yield trial(f"opaque_{n}", "Set", [Row(80, "Regular", sku)], q)
        yield trial(f"opaque_suffix_{n}", "Set", [Row(80, "Regular", sku)], "Set " + q)


def nested(mode="major"):
    data = {
        "products": [
            {
                "id": "41",
                "handle": "stand",
                "title": "Stand",
                "variants": [
                    {
                        "title": "Original",
                        "sku": "CONTROL",
                        "available": True,
                        "currency": "USD",
                        "price": "10",
                        "variant_id": "70",
                    }
                ],
            },
            {
                "id": "42",
                "handle": "tea",
                "title": "Tea",
                "variants": [
                    {
                        "title": "81",
                        "sku": "SMALL",
                        "available": True,
                        "currency": "USD",
                        "price": "10",
                        "variant_id": "80",
                    },
                    {
                        "title": "Large",
                        "sku": "LARGE",
                        "available": False,
                        "currency": "USD",
                        "price": "22",
                        "variant_id": "81",
                    },
                ],
            },
        ]
    }
    for product in data["products"]:
        if "compiled" in mode:
            product["product_id"] = product.pop("id")
        for v in product["variants"]:
            if "compiled" in mode:
                v["price_cents"] = 100 * int(v.pop("price"))
            if mode.startswith("id"):
                v["id"] = v.pop("variant_id")
            elif mode.startswith(("equal", "conflict")):
                v["id"] = int(v["variant_id"])
    if mode.startswith("conflict"):
        data["products"][1]["variants"][1]["id"] = "82"
    return json.dumps(data)


def multiple_readings():
    # One suffix can itself be a cross-field tie. Still surface every reading.
    cases = (
        (
            ("Set", Row(80, "Seat", "A")),
            ("Set", Row(81, "Rear", "80")),
            ("Spare", Row(82, "Set 80", "X")),
        ),
        (
            ("Camera", Row(80, "Pro EU", "EU-W")),
            ("Camera Pro", Row(81, "EU", "EU-A")),
            ("Case", Row(82, "Camera Pro EU", "X")),
        ),
    )
    for n, rows in enumerate(cases):
        for order in (0, 1):
            yield Trial(
                f"triple_{n}_{order}",
                table(rows[::-1] if order else rows),
                ("Set 80", "Camera Pro EU")[n],
                MANUAL,
                ("80", "81", "82"),
            )
    for n, q in enumerate(("Blue Set", "BLUE Set", "Set Blue", "Blue")):
        yield trial(f"repeated_{n}", "Set", [Row(80, "Blue", "Blue")], q, "80")
    yield trial("repeated_opaque", "Set", [Row(80, "Straße", "Straße")], "STRASSE")
    yield trial("repeated_explicit", "Set", [Row(80, "Small", "A")], "Set 80", "80")
    yield trial("repeated_title", "Set", [Row(80, "Set", "A")], "Set Set", "80")


def focus():
    yield from overlaps()
    yield from multiple_readings()
    yield from boundary()
    yield from sold()
    yield from unicode_ids()


def mutations():
    """Reconstruct the published group sizes. Include controls within each family."""
    symbols = list(
        dict.fromkeys(
            string.punctuation
            + "～＃＠＾＆＊；，｜：＋／．＿－—、。！？＝％＼＠•·– ‘“”’…×÷±∕∶".replace(" ", "")
        )
    )
    symbols += [
        "::",
        "//",
        "--",
        "++",
        "..",
        "~2",
        "=>",
        "#!",
        "?!",
        ";,",
        "~~",
        "＋＋",
        "—-",
        "\\/",
        "._",
        "-_",
        "/+",
        "@@",
        "_:",
        "+.",
        "&&",
        "^^",
        "##",
        "~~:",
        ";;",
        "||",
        "：:",
        "～~",
        "·/",
        "+~",
        "**",
        ":::",
        ".-",
        "_..",
        "::*",
        "@~",
        "===",
    ]
    assert len(set(symbols[:99])) == 99
    for n, sep in enumerate(symbols[:99]):
        for k, base in enumerate(("TEA-1", "PRO", "A-7", "试样")):
            code = base + sep + "2"
            key = f"punctuation_{n}_{k}_"
            yield trial(key + "split", "Tea", [Row(2, "Small", base)], code)
            yield trial(key + "prefix", "Tea", [Row(80, code, code)], base)
            yield trial(key + "exact", "Tea", [Row(80, "Small", code)], code, "80")
            yield trial(
                key + "sold",
                "Tea",
                [Row(2, "Small", base), Row(81, "Other", code, 12, False)],
                code,
                "81",
            )

    exclusions = (
        *EXCLUSIONS,
        "other than",
        "but not",
        "not including",
        "except for",
        "au lieu de",
        "sin",
        "salvo",
        "tranne",
        "nicht",
        "ohne",
        "不适用",
        "不包括",
        "除外",
        "ではない",
        "아님",
        "sem",
    )
    assert len(exclusions) == 26
    for n, word in enumerate(exclusions):
        for k, term in enumerate(("Red", "Sea Blue", "TEA-1", "红色", "藍色", "小米")):
            for m, (a, b) in enumerate((("(", ")"), ("[", "]"), ("— ", ""), ("（", "）"))):
                label = "Black " + a + word + " " + term + b
                rows = [Row(80, label, "BLACK")]
                key = f"exclusion_{n}_{k}_{m}_"
                yield trial(key + "alone", "Mug", rows, term)
                yield trial(
                    key + "sold", "Mug", [*rows, Row(81, term, "ALT", 15, False)], term, "click:81"
                )

    prose = (
        *PROSE,
        "Compatible with",
        "Suits",
        "Fits",
        "Matches",
        "For",
        "Made to fit",
        "Replacement for",
        "Built for",
        "Use on",
        "Designed for",
        "Use with",
        "Replaces",
        "Works with",
        "Intended for",
        "Pairs with",
        "Best for",
        "Mounts on",
        "For use with",
        "Requires",
        "For models",
        "Works on",
        "Compatible avec",
        "Adapté à",
        "Prévu pour",
        "Für",
        "Kompatibel mit",
        "Geeignet für",
        "Compatibile con",
        "Para",
        "Diseñado para",
        "Compatível com",
        "Substitui",
        "适配",
        "适用",
        "兼容",
        "为",
        "可配合",
        "匹配",
        "支持",
        "适合",
        "适用于以下型号",
        "用於",
        "對應",
        "対応",
        "用",
        "호환",
        "사용 가능",
    )
    assert len(set(prose)) == len(prose) == 64
    for n, phrase in enumerate(prose):
        for k, model in enumerate(("iPad", "RLL", "US plug", "小米", "M2-X")):
            label = phrase + " " + model
            for m, (q, result) in enumerate(
                (
                    (model, MANUAL),
                    ("Case " + model, MANUAL),
                    (model + " Case", MANUAL),
                    (label, "80"),
                    ("CASE-L", "80"),
                )
            ):
                yield trial(
                    f"compatibility_{n}_{k}_{m}", "Case", [Row(80, label, "CASE-L")], q, result
                )

    for n, (absent, present, large, small) in enumerate(
        (
            ("Red", "Blue", "Large", "Small"),
            ("红色", "蓝色", "大号", "小号"),
            ("白色", "米白色", "加大", "中号"),
            ("青", "紺青", "大", "小"),
            ("Rouge", "Bleu", "Grand", "Petit"),
            ("Rojo", "Azul", "Grande", "Pequeño"),
            ("Rot", "Blau", "Groß", "Klein"),
            ("Rosso", "Blu", "Grande", "Piccolo"),
            ("빨강", "파랑", "대형", "소형"),
            ("Amber", "Dark Green", "Extra Large", "XS"),
        )
    ):
        for k, join in enumerate((" or ", " / ", " | ", " · ", " ", " & ")):
            title = "Cup " + absent + join + present
            a = Row(80, present + " / " + large, "A-L", options=(present, large))
            b = Row(81, present + " / " + small, "A-S", options=(present, small))
            for order, rows in enumerate(((a, b), (b, a))):
                for m, q in enumerate(
                    (
                        absent + " " + large,
                        large + " " + absent,
                        title + " " + absent + " " + large,
                        absent + " " + title + " " + large,
                        absent + " " + small,
                        present + " " + large,
                        large + " " + present,
                        title + " " + present + " " + large,
                        present + " " + title + " " + large,
                        small + " " + present,
                    )
                ):
                    result = MANUAL if m < 5 else "81" if m == 9 else "80"
                    yield trial(f"color_{n}_{k}_{order}_{m}", title, rows, q, result)

    for n, base in enumerate(
        ("TEA-", "RL-", "AX", "G+", "F:", "D/", "AA.", "X#", "ZZ_", "ZM", "Q;", "BB~")
    ):
        code = base + str(n)
        rows = (Row(80, "Small", code.lower()), Row(81, "Large", code, 22, False))
        for k in (0, 1):
            for m, q in enumerate(
                (
                    code,
                    code.lower(),
                    code.title(),
                    "Set " + code,
                    "Set " + code.lower(),
                    "Set " + code.title(),
                )
            ):
                expected = (
                    ("81", "80", MANUAL)[m % 3]
                    if len(base.rstrip("-+:/._#;~")) > 1
                    else ("81", "80", "81")[m % 3]
                )
                yield trial(f"fold_{n}_{k}_{m}", "Set", rows[::-1] if k else rows, q, expected)

    for n, sep in enumerate(
        (" / ", " · ", " | ", "/", "|", "·", "-", "—", ",", "，", "、", " + ", " ~ ")
    ):
        label = "Deep Blue" + sep + "Large"
        for m, q in enumerate(
            (
                "Deep Blue",
                "Large",
                "Large Deep Blue",
                "Deep Blue Large",
                "Deep",
                "Blue",
                "Cup Large",
                label,
                "Cup " + label,
            )
        ):
            expected = "80" if m >= 7 or (n < 3 and m not in (4, 5)) else MANUAL
            yield trial(f"delimiter_{n}_{m}", "Cup", [Row(80, label, "MUG")], q, expected)

    for n in range(10):
        siblings = [Row(100 + i, str(i) + " ml", "TEA-" + str(i)) for i in range(11, 21 + n)]
        low, high = Row(80, "Red", "tea-1"), Row(81, "Red", "TEA-1", 50, False)
        for k, rows in enumerate(
            ([*siblings, low, high], [high, *siblings, low], [low, high, *siblings])
        ):
            for m, (q, outcome) in enumerate((("Tea-1", MANUAL), ("Red", MANUAL), ("TEA-1", "81"))):
                yield trial(f"tie_{n}_{k}_{m}", "Tea", rows, q, outcome)
