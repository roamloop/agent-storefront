"""Independent inputs and expected choices for the three-rule search contract."""

from __future__ import annotations

import csv
import io
import random
from dataclasses import dataclass

SEED = 20270104
TEA = (
    "Imperial Single Origin May Green Tea Sampler in Reusable Stainless Steel "
    "Gift Tin with Natural Bamboo Scoop and Illustrated Brewing Guide for Loose Leaves"
)
ARM = "SO-101 6-DOF Follower Arm Kit (STS3215)"
SEPARATORS = (
    "~",
    "～",
    "#",
    "@",
    "^",
    "&",
    "*",
    ";",
    ",",
    "|",
    ":",
    "：",
    "+",
    "＋",
    "/",
    ".",
    "_",
    "-",
    "!",
    "?",
    "—",
    "、",
    "。",
    "=",
    "%",
    "'",
    "\\",
    "／",
    "＃",
)
EXCLUSIONS = (
    "not",
    "except",
    "without",
    "非",
    "不含",
    "excluding",
    "sans",
    "außer",
    "제외",
    "以外",
)
PROSE = (
    "Made for",
    "Can be paired with",
    "Supports",
    "Slides over",
    "Suitable for",
    "Perfect with",
    "Passend für",
    "Designed around",
    "Conçu pour",
    "専用",
    "搭配",
    "适用于",
    "호환 기종",
    "Funciona con",
    "Insert for",
    "Works alongside",
    "Remplace",
)
MANUAL = "manual"
BLOCK = "blocked"


@dataclass(frozen=True)
class Row:
    vid: int
    label: str
    sku: str
    price: int = 10
    available: bool = True
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class Case:
    key: str
    title: str
    rows: tuple[Row, ...]
    query: str
    expected: str = MANUAL  # ID resolved by search
    click_only: bool = False  # Sold-out option. Enter must leave the prior choice intact.

    @property
    def target(self):
        return next((v for v in self.rows if str(v.vid) == self.expected), None)

    def csv(self):
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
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
                "option3",
            )
        )
        writer.writerow(("Desk stand", "Original", "CONTROL", 70, 6, "USD", "true", "", "", ""))
        for v in self.rows:
            writer.writerow(
                (
                    self.title,
                    v.label,
                    v.sku,
                    v.vid,
                    v.price,
                    "USD",
                    str(v.available).lower(),
                    *v.options,
                    *([""] * (3 - len(v.options))),
                )
            )
        return buf.getvalue()


def prose():
    for n, (label, q) in enumerate(
        (
            ("Compatible with iPad", "iPad"),
            ("Suits RLL", "RLL"),
            ("Fits US plug", "US plug"),
            ("兼容 小米", "小米"),
            ("Suits RL-L", "RL-L"),
            ("Blue (not Red)", "Red"),
            ("Blue (not Red)", "Blue"),
            ("Not for use with EU/UK plug", "EU/UK"),
            ("海蓝 大号", "海蓝"),
            ("City · for iPad", "iPad"),
        )
    ):
        title = "Travel cup" if label.startswith("Blue") else "Tablet sleeve"
        sku = "MUG-BLUE" if title == "Travel cup" else "CASE-PAD"
        rows = (Row(80, label, sku),)
        yield Case(f"p0a_{n}_word", title, rows, q)
        yield Case(f"p0a_{n}_scoped", title, rows, title + " " + q)
        yield Case(f"p0a_{n}_id", title, rows, sku, "80")
    bad, good = Row(80, "Blue (not Red)", "MUG-BLUE"), Row(81, "Red", "MUG-RED", 12, False)
    for n, rows in enumerate(((bad, good), (good, bad))):
        for m, q in enumerate(("Red", "Travel cup Red", "Red Travel cup", "MUG-RED")):
            yield Case(f"p0a_sold_{n}_{m}", "Travel cup", rows, q, "81", click_only=q != "MUG-RED")


def punctuation():
    for n, symbol in enumerate(("~", "～", "#", ";", "@", "&", "|", ",")):
        code = "TEA-1" + symbol + "2"
        for k, (title, row) in enumerate(
            (
                ("Tea", Row(2, "Small", "TEA-1")),
                ("Tea", Row(117, "2", "TEA-1")),
                ("Series", Row(117, "2", "TEA-1", 9)),
            )
        ):
            yield Case(f"p0b_{n}_split_{k}", title, (row,), code)
        longer = "PRO" + symbol + "MAX"
        yield Case(f"p0b_{n}_prefix", "Series", (Row(117, longer, longer, 9),), "PRO")
        yield Case(f"p0b_{n}_exact", "Series", (Row(117, longer, longer, 9),), longer, "117")
        yield Case(
            f"p0b_{n}_sold",
            "Tea",
            (Row(2, "Small", "TEA-1"), Row(117, "Big", code, 22, False)),
            code,
            "117",
        )
    for n, q in enumerate(
        ("TEA-1 2", "TEA-1 Small", "TEA-1 Tea", "2 Tea", "Tea TEA-1 extra", "Tea~TEA-1")
    ):
        yield Case(f"p0b_opaque_{n}", "Tea", (Row(2, "Small", "TEA-1"),), q)
    rows = (Row(80, "Small", "TEA-1~2"), Row(81, "Large", "TEA-1～2", 22, False))
    for n, (q, expected) in enumerate(
        (("TEA-1～2", "81"), ("Tea TEA-1～2", "81"), ("tea-1~2", "80"), ("Tea TEA-1~2", "80"))
    ):
        yield Case(f"p0b_twin_{n}", "Tea", rows, q, expected)


def colors():
    for n, (title, missing, present, large, small) in enumerate(
        (
            ("Travel cup in Red or Blue", "Red", "Blue", "Large", "Small"),
            ("旅行杯 红色 蓝色", "红色", "蓝色", "大号", "小号"),
            ("Travel cup", "Red", "Blue", "Large", "Small"),
        )
    ):
        a, b = (
            Row(80, present + " / " + large, "BLUE-L", options=(present, large)),
            Row(81, present + " / " + small, "BLUE-S", 12, options=(present, small)),
        )
        for m, rows in enumerate(((a, b), (b, a))):
            for k, q in enumerate(
                (missing + " " + large, large + " " + missing, title + " " + missing + " " + large)
            ):
                yield Case(f"p0c_{n}_{m}_wrong_{k}", title, rows, q)
            for k, q in enumerate(
                (
                    present + " " + large,
                    large + " " + present,
                    title + " " + present + " " + large,
                    present + " " + title + " " + large,
                )
            ):
                yield Case(f"p0c_{n}_{m}_whole_{k}", title, rows, q, "80")
    for n, delimiter in enumerate((" / ", " · ", " | ")):
        row = Row(80, "Sky Blue" + delimiter + "Extra Large", "BLUE-X")
        for k, q in enumerate(
            ("Sky Blue", "Extra Large", "Sky Blue Extra Large", "Extra Large Sky Blue", row.label)
        ):
            yield Case(f"p0c_segment_{n}_{k}", "Travel cup", (row,), q, "80")
        for k, q in enumerate(("Sky", "Blue", "Large", "Blue Large", "Sky Blue XL")):
            yield Case(f"p0c_fragment_{n}_{k}", "Travel cup", (row,), q)
    # The selected values, when supplied, define the axes even if display prose differs.
    row = Row(80, "Red / Small", "BLUE-L", options=("Blue", "Large"))
    for k, q in enumerate(("Red", "Small", "Red Small", "Red / Small")):
        yield Case(f"p0c_metadata_{k}", "Travel cup", (row,), q)
    yield Case("p0c_axes", "Travel cup", (row,), "Blue Large", "80")
    yield Case(
        "p0c_intact",
        "Travel cup",
        (Row(80, "Blue / Large", "B", options=("Blue / Large",)),),
        "Blue",
    )


def families():
    for n, (title, short, base, alt, primary, label, term) in enumerate(
        (
            (ARM, "SO-101 Arm Kit", "SO-101", "SO-101-EU", "US plug", "EU/UK plug", "EU/UK"),
            (
                "SO-101 Arm Kit",
                "SO-101 Arm",
                "SO-101",
                "SO-101-EU",
                "US plug",
                "EU/UK plug",
                "EU/UK",
            ),
            ("PRO Camera (2027 Edition)", "PRO Camera", "PRO", "PRO-MAX", "Base", "Max", "Max"),
            ("M2 Dock (2027 Edition)", "M2 Dock", "M2", "M2-EU", "US", "EU", "EU"),
        )
    ):
        a, b = Row(80, primary, base, 249), Row(81, label, alt, 254)
        for m, rows in enumerate(((a, b), (b, a))):
            for k, q in enumerate(
                (short, short + " " + term, title, alt + " " + title, short + " " + alt)
            ):
                yield Case(f"p1a_{n}_{m}_manual_{k}", title, rows, q)
            for k, q in enumerate(
                (title + " " + term, title + " " + alt, title + " 81", alt, term)
            ):
                yield Case(f"p1a_{n}_{m}_explicit_{k}", title, rows, q, "81")
            yield Case(f"p1a_{n}_{m}_base", title, rows, base, "80")
    for n, q in enumerate(("Travel cup", "cup", "", "  ")):
        yield Case(f"p1a_browse_{n}", "Travel cup", (Row(80, "Purple", "MUG-Purple"),), q)


def lengths():
    assert len(TEA) == 154
    rows = (Row(80, "Small", "TEA-1"), Row(81, "Large", "TEA-11", 22, False))
    for length in (160, 161, 180, 181):
        title = TEA.replace("May", "UK") if length == 160 else TEA + "X" * (length - 161)
        q = title + " TEA-11"
        assert len(q) == length
        yield Case(f"p1b_ascii_{length}", title, rows, q, "81" if length <= 180 else BLOCK)
        for n, glyph in enumerate(("茶", "🫖")):
            title = glyph * (length - 7)
            yield Case(
                f"p1b_unicode_{n}_{length}",
                title,
                rows,
                title + " TEA-11",
                "81" if length <= 180 else BLOCK,
            )
        code = "🍵" * (length - 1) + "A"
        yield Case(
            f"p1b_code_{length}",
            "Tea",
            (Row(81, "Large", code),),
            code,
            "81" if length <= 180 else BLOCK,
        )
    for n, q in enumerate((" " * 176 + "TEA-1", "TEA-1" + " " * 176, " " * 181)):
        yield Case(f"p1b_space_{n}", "Tea", rows, q, BLOCK)


def controls():
    for n, (title, label, sku, q, expected) in enumerate(
        (
            ("Travel cup", "Purple", "MUG-Purple", "MUG-Purple", "113"),
            ("Travel cup", "Purple", "MUG-Purple", "Travel cup Purple", "113"),
            ("Travel cup", "海蓝 / 350 ml", "CUP", "海蓝", "113"),
            ("Travel cup", "粉红色", "MUG-PINK", "红色", MANUAL),
            ("Flask", "750 ml", "TF-750", "TF-750", "113"),
            ("Desk arm", "12V · EU/UK plug", "KRS-SO101-12V-EU", "EU/UK", "113"),
            ("Tea", "Small", "Straße", "STRASSE", MANUAL),
            ("Tea", "Small", "ＡＢ～Ｃ", "ab~c", MANUAL),
        )
    ):
        yield Case(f"control_{n}", title, (Row(113, label, sku, 20),), q, expected)
    for n, sku in enumerate(("RL-L", "TEA-1")):
        yield Case(
            f"control_sold_{n}",
            "Group",
            (Row(80, "Short", "OTHER"), Row(81, "Long", sku, 12, False)),
            sku,
            "81",
        )


def adversarial():
    # A display default cannot turn into variant evidence. An alias names one axis.
    for n, (label, query, outcome) in enumerate(
        (
            ("", "Standard", MANUAL),
            ("Standard", "Standard", "80"),
            ("EU/UK plug", "EU/UK EU/UK plug", MANUAL),
            ("EU/UK plug", "EU/UK plug EU/UK", MANUAL),
            ("Queen / Extra Large", "Extra Large Queen", "80"),
            ("Blue", "Blu", MANUAL),
            ("Blue", "Blue-", MANUAL),
            ("Blue / Large", "Blue Cup Large", "80"),
        )
    ):
        yield Case(f"whole_{n}", "Cup", (Row(80, label, "Q"),), query, outcome)
    # Opaque spelling survives transport and CSV import in both directions.
    for n, (code, other) in enumerate(
        (
            ("AA  BB", "AA BB"),
            ("TEA&copy2", "TEA©2"),
            ("AX@青", "AX"),
            ("Pro 5 / D", "Pro 5"),
            ("!@;+#~_", "!@;+#"),
            ("a-b.c_d", "a-b.c"),
        )
    ):
        rows = (Row(80, "Other", code),)
        for i, (q, outcome) in enumerate(((code, "80"), (other, MANUAL))):
            yield Case(f"literal_{n}_{i}", "Widget", rows, q, outcome)
            yield Case(f"suffix_{n}_{i}", "Widget", rows, "Widget " + q, outcome)
    for n, (term, label) in enumerate(
        (
            ("Blue", "Blue / Large"),
            ("EU/UK", "12V · EU/UK plug"),
            ("250", "250 ml"),
            ("Rose", "Rose | Mini"),
            ("Silver", "Silver-Gray"),
            ("PRO", "PRO～MAX"),
        )
    ):
        # An actual declared field is opaque even when it looks like a shorthand label.
        row = Row(80, label, "PACK", options=(label,))
        yield Case(f"axis_{n}_fragment", "Pack", (row,), term)
        yield Case(f"axis_{n}_whole", "Pack", (row,), label, "80")
    for n, q in enumerate(("Purple", "Cup Purple", "Purple Cup")):
        rows = (Row(80, "Purple", "FIRST"), Row(81, "Purple", "SECOND", 12, False))
        yield Case(f"duplicate_option_{n}", "Cup", rows, q)
    for n, q in enumerate(("80", "Cup 80")):
        rows = (Row(80, "Small", "A"), Row(81, "Large", "80", 12, False))
        yield Case(f"cross_field_{n}", "Cup", rows, q)
    for n, (q, outcome) in enumerate(
        (
            ("Flow Blue Large", "80"),
            ("Flow Large Blue", "80"),
            ("Blue Flow Large", "80"),
            ("Blue Blue", MANUAL),
            ("Blue wrong Large", MANUAL),
            ("Large, Blue", MANUAL),
        )
    ):
        yield Case(
            f"tuple_{n}",
            "Flow",
            (Row(80, "Alternate", "BX", options=("Blue", "Large")),),
            q,
            outcome,
        )


def replay():
    for cases in (prose, punctuation, colors, families, lengths, controls, adversarial):
        yield from cases()


def fuzz(seed=SEED, rounds=96):
    """A reproducible generator. Expectations come from construction, never the matcher."""
    rng = random.Random(seed)
    choose = rng.choice
    for i in range(rounds):
        prefix = f"fuzz_{i}_"
        code = choose(("PRO", "AX", "RLL", "X1", "T+", "试样")) + str(rng.randrange(20, 500))
        separator = SEPARATORS[i % len(SEPARATORS)]
        longer = code + separator + "2"
        yield Case(prefix + "split", "Series", (Row(2, "Small", code),), longer)
        yield Case(prefix + "opaque", "Series", (Row(117, longer, longer),), code)
        yield Case(prefix + "exact", "Series", (Row(117, longer, longer),), longer, "117")
        model = choose(
            ("Tablet", "Nano", "PRO", "iPad", "Air Max", "Mini", "小米", "白色", "크림", "青緑")
        )
        prose_label = PROSE[i % len(PROSE)] + " " + model
        negated = (
            choose(("Blue", "Large", "Classic", "原色"))
            + " ("
            + EXCLUSIONS[i % len(EXCLUSIONS)]
            + " "
            + model
            + ")"
        )
        for key, label in (("prose", prose_label), ("negation", negated)):
            yield Case(prefix + key, "Accessory", (Row(80, label, code),), model)
        sold = (Row(80, negated, code), Row(81, model, code + "-S", 25, False))
        yield Case(
            prefix + "priority",
            "Accessory",
            tuple(rng.sample(sold, k=2)),
            model,
            "81",
            click_only=True,
        )
        lost, real = rng.sample(
            ("Amber", "Jade", "Rose", "Black", "红色", "粉红色", "青緑", "藍色", "靛青", "緑"), 2
        )
        size = choose(("Extra Large", "小号", "Large", "XS", "Tall"))
        title = (
            choose(("Mug", "Flask", "Coat", "旅行杯", "Cup"))
            + " "
            + lost
            + choose((" or ", " and ", " ", " · ", " | "))
            + real
        )
        row = Row(80, real + choose((" / ", " · ", " | ")) + size, code, options=(real, size))
        words = [lost, size]
        rng.shuffle(words)
        yield Case(prefix + "conflict", title, (row,), " ".join(words))
        yield Case(prefix + "tuple", title, (row,), real + " " + size, "80")
        part = choose(("Lens", "Light", "Dock", "Arm", "Case"))
        title = code + " " + part + " (" + str(2020 + i) + ")"
        rows = (Row(80, "Base", code), Row(81, "Extended", code + "X"))
        yield Case(prefix + "short", title, rows, code + " " + part)
        yield Case(prefix + "parent_id", title, rows, title + " " + code + "X", "81")
        length = (160, 161, 180, 181)[i % 4]
        title = choose(("🟣", "茶", "Z", "𐐀")) * (length - len(code) - 2)
        yield Case(
            prefix + "length",
            title,
            rows,
            title + " " + code + "X",
            "81" if length <= 180 else BLOCK,
        )
        yield Case(prefix + "suffix", "Clip", (Row(80, "Mini", code),), code + " Clip")
