"""Stage a standalone Explorer and its social image. No deployment or network reads."""

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "src"))

from agent_storefront.studio_html import render_explorer

PREVIEW = ROOT / "og-preview.png"


def render_preview(index):
    """Photograph the actual Explorer SVG and calculated receipt with a print layout."""
    from playwright.sync_api import sync_playwright

    with (
        sync_playwright() as pw,
        pw.chromium.launch(
            channel="chrome", headless=True, args=["--disable-background-networking"]
        ) as browser,
    ):
        page = browser.new_page(
            offline=True, viewport={"width": 1200, "height": 630}, device_scale_factor=1
        )
        page.goto(index.resolve().as_uri())
        page.wait_for_selector("#heroArm svg")
        page.add_style_tag(path=ROOT / "scripts" / "og-preview.css")
        page.evaluate("document.fonts.ready")
        for key in (".logo", "#heroArm", ".artLabel small", "figcaption", "#sampleTotal"):
            box = page.locator(key).bounding_box()
            if not box or not (
                0 <= box["x"] < box["x"] + box["width"] <= 1200
                and 0 <= box["y"] < box["y"] + box["height"] <= 630
            ):
                raise ValueError(f"Social preview would clip {key}")
        page.screenshot(path=PREVIEW, animations="disabled")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, default=ROOT / "build" / "pages")
    cli.add_argument(
        "--render-preview",
        action="store_true",
        help="Regenerate og-preview.png from the current sample with Playwright and Google Chrome",
    )
    args = cli.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    index = args.out / "index.html"
    index.write_text(render_explorer(), encoding="utf-8")
    if args.render_preview:
        render_preview(index)
    shutil.copyfile(PREVIEW, args.out / PREVIEW.name)
    print(f"Staged {index.name} and {PREVIEW.name} in {args.out.name}/")


if __name__ == "__main__":
    main()
