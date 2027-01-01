"""Shared adversarial inputs for the local catalog, mounted fixture and real browser."""

import csv
import io

CONTROL = ("Desk stand", "Black", "CONTROL", 70, "6", "USD", True)
COLORS = (
    ("红色", "粉红色", "MUG-RED", "MUG-PINK"),
    ("绿色", "墨绿色", "MUG-GREEN", "MUG-JADE"),
    ("蓝色", "海蓝色", "MUG-BLUE", "MUG-SEA"),
    ("白色", "米白色", "MUG-WHITE", "MUG-IVORY"),
)
SEPARATORS = (":", "：", "+", "＋", "/", "／", ".", "．", "_", "＿", "-", "－")
BOUNDARIES = (" ", "/", "·", "•", "|", ",", "，", "、", "(", ")", "（", "）", "-", "—")
PHRASES = (
    "Suits",
    "Fits",
    "Matches",
    "Compatible with",
    "Works with",
    "For",
    "Replacement for",
    "Replaces",
    "Designed for",
    "Made for",
    "Use with",
    "适配",
    "适用",
    "兼容",
    "Accompanies",
    "Pensé pour",
    "同捆",
)
CUP = "旅行杯"
CASE = "Rail Kit soft case"
FAMILIES = (
    ("SO-101 Arm Kit", "SO-101", "US plug", "SO-101-EU", "EU/UK plug", "EU/UK"),
    ("PRO Camera", "PRO", "Base", "PRO-MAX", "Max", "Max"),
)
TEA = [(80, "Small", "tea-1", "12.50", True), (81, "Large", "TEA-1", "22", False)]


def colors(pair):
    color, compound, exact, near = pair
    return (80, compound, near, "10", True), (81, color, exact, "12", False)


def family(group):
    title, sku, first, alt, second, term = group
    rows = [(80, first, sku, "249", True), (81, second, alt, "254", True)]
    return title, rows, term


def catalog_csv(title, rows, *, control=False):
    data = io.StringIO()
    writer = csv.writer(data)
    writer.writerow(("title", "variant", "sku", "variant_id", "price", "currency", "in_stock"))
    if control:
        writer.writerow(CONTROL)
    for vid, label, sku, price, live in rows:
        writer.writerow((title, label, sku, vid, price, "USD", live))
    return data.getvalue()
