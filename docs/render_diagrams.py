"""Render the architecture, database-schema and processing-pipeline diagrams from
docs/ARCHITECTURE.md to PNG images for the README (docs/images/*.png).

The Mermaid source in ARCHITECTURE.md stays the single source of truth: after changing a
diagram, run this again (same container as the PDF build):

  docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD:/work" -w /work \\
    mcr.microsoft.com/playwright/python:v1.49.0-noble \\
    sh -c "pip install -q --user playwright==1.49.0 && python docs/render_diagrams.py"
"""
import html
import re
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "ARCHITECTURE.md"
OUT = ROOT / "docs" / "images"
MERMAID = "https://cdn.jsdelivr.net/npm/mermaid@11.4.1/dist/mermaid.min.js"
# output file -> first line of the Mermaid block it comes from
DIAGRAMS = {"architecture.png": "flowchart LR", "database-schema.png": "erDiagram",
            "processing-pipeline.png": "flowchart TD"}

PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8">
<style>body {{ margin: 0; background: #fff; font-family: Arial, sans-serif; }}
#d {{ display: inline-block; padding: 24px; background: #fff; }}</style>
<script src="{mermaid}"></script></head>
<body><div id="d"><pre class="mermaid">{code}</pre></div>
<script>
  mermaid.initialize({{startOnLoad: false, theme: 'neutral', securityLevel: 'loose',
                      flowchart: {{htmlLabels: true, useMaxWidth: false}}, er: {{useMaxWidth: false}}}});
  mermaid.run({{querySelector: 'pre.mermaid'}}).then(() => document.body.dataset.done = '1');
</script></body></html>"""


def blocks(md: str) -> dict[str, str]:
    found = {}
    for code in re.findall(r"```mermaid\n(.*?)```", md, re.S):
        for name, first in DIAGRAMS.items():
            if code.startswith(first):
                found[name] = code
    missing = set(DIAGRAMS) - set(found)
    if missing:
        raise SystemExit(f"diagram(s) not found in {SRC.name}: {', '.join(sorted(missing))}")
    return found


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 2000, "height": 1200}, device_scale_factor=2)
        for name, code in blocks(SRC.read_text()).items():
            # top to bottom, as in the PDF: left to right is too wide to read at README width
            code = code.replace("flowchart LR", "flowchart TB", 1)
            page.set_content(PAGE.format(mermaid=MERMAID, code=html.escape(code)), wait_until="networkidle")
            page.wait_for_selector("body[data-done='1']", timeout=30_000)
            page.locator("#d").screenshot(path=str(OUT / name))
            print(f"docs/images/{name}")
        browser.close()


if __name__ == "__main__":
    main()
