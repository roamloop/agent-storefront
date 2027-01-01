"""The same local inputs drive the Round 2 CLI, protocol and Chrome controls."""

import csv
import io

ARM = "SO-101 6-DOF Follower Arm Kit (STS3215)"
EU_ID = "so101-12v-eu"
EU_SKU = "KRS-SO101-12V-EU"
ARM_OPTIONS = [
    ("12V Bus · US PSU", "KRS-SO101-12V", "so101-12v-us", "249"),
    ("12V Bus · EU/UK PSU", EU_SKU, EU_ID, "254"),
    ("Leader + Follower Pair", "KRS-SO101-DUAL", "so101-dual", "469"),
]
EU_QUERIES = [ARM + " " + term for term in ("EU/UK", EU_SKU, EU_ID)] + ["EU/UK plug"]
# Product title, option label, actual SKU, buyer query.
NEAR = {
    "red_first": ("Textured Travel Cup", "Blue", "MUG-Blue", "red travel cup"),
    "red_last": ("Textured Travel Cup", "Blue", "MUG-Blue", "Travel cup red"),
    "green": ("Textured Travel Cup", "Blue", "MUG-Blue", "green travel cup"),
    "case": ("Rail Kit soft case", "Fits RL-L", "CASE-L", "RL-L"),
    "accessory": ("Rail Kit sleeve", "Compatible with RL-L", "COVER", "RL-L"),
    "plus": ("Rail Kit", "RL-L+", "RL-L+", "RL-L"),
    "bundle": ("Tea", "Gift pack", "TEA-1+2", "TEA-1"),
    "wide_plus": ("Tea", "One", "TEA-1", "TEA-1＋"),
    "overlap": ("RL-L sleeve", "Fits RL-L", "COVER", "RL-L"),
}
TWINS = (("tea-1", "TEA-1", "Tea-1"), ("Straße", "STRASSE", "Strasse"), ("rl-l", "RL-L", "Rl-L"))
BAD_PRICES = ("12.345", "0.0001", "1,200.00")
HEADER = "title,variant,sku,variant_id,price,currency,in_stock,requires_shipping"
BOX = ("Plain Box", "Small", "BOX-1", "box-id", "3", "CNY", True, True)


def table(*rows):
    data = io.StringIO()
    writer = csv.writer(data)
    writer.writerow(HEADER.split(","))
    writer.writerows(rows)
    return data.getvalue()


ARM_CSV = table(
    *[(ARM, title, sku, vid, price, "USD", True, True) for title, sku, vid, price in ARM_OPTIONS]
)
# Preserve the historical PSU labels. A separate column declares the plug option.
arm_data = io.StringIO()
arm_writer = csv.writer(arm_data)
arm_writer.writerow([*HEADER.split(","), "option1"])
for label, code, key, cost in ARM_OPTIONS:
    arm_writer.writerow(
        [ARM, label, code, key, cost, "USD", True, True, "EU/UK plug" if key == EU_ID else ""]
    )
ARM_DECLARED = arm_data.getvalue()
CROSS = table(
    ("Tea", "Small", "SML", "TEA-1", 12, "USD", True, True),
    ("Tea", "Large", "TEA-1", "LARGE", 22, "USD", False, True),
)


def twins(available, sold):
    return table(
        ("Tea", "Small", available, available, "12.50", "USD", True, True),
        ("Tea", "Large", sold, sold, "22.00", "USD", False, True),
    )


def shop_json(*, unit="USD", **fields):
    return {
        "currency": unit,
        "products": [
            {
                "id": 12,
                "title": "Travel cup",
                "vendor": "Alto",
                "variants": [
                    {"id": 111, "title": "Sea", "sku": "TEA-1", "available": True, **fields}
                ],
            }
        ],
    }
