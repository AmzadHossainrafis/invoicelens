"""Build documentation/InvoiceLens-Documentation.pdf from the Markdown documentation.

  docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD:/work" -w /work mcr.microsoft.com/playwright/python:v1.49.0-noble \\
    sh -c "pip install -q --user markdown==3.7 playwright==1.49.0 && python docs/build_pdf.py"

The README and the docs/ files become one PDF with a title page, a contents page, one chapter
per file, clickable links between chapters, bookmarks and page numbers. The Mermaid diagrams
(architecture, pipeline, database schema) are rendered by Mermaid in Chromium, which needs
internet access to load Mermaid. Re-run after changing any of the Markdown files.
"""
import base64
import datetime as dt
import html
import os
import posixpath
import re
from pathlib import Path

import markdown
from markdown.extensions.toc import slugify
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "documentation" / "InvoiceLens-Documentation.pdf"
REPO_URL = "https://github.com/AmzadHossainrafis/invoicelens/blob/master/"
MERMAID = "https://cdn.jsdelivr.net/npm/mermaid@11.4.1/dist/mermaid.min.js"

# (file, anchor id, chapter title in the PDF)
CHAPTERS = [
    ("README.md", "overview", "Overview"),
    ("docs/ARCHITECTURE.md", "architecture", "Architecture"),
    ("docs/API.md", "api", "API reference"),
    ("docs/MONITORING.md", "monitoring", "Monitoring"),
    ("docs/TESTING.md", "testing", "Testing"),
    ("docs/EVALUATION.md", "evaluation", "Evaluation"),
    ("docs/AI_DISCLOSURE.md", "ai-disclosure", "AI use disclosure"),
]
CHAPTER_OF = {path: cid for path, cid, _ in CHAPTERS}

CSS = """
@page { size: A4; margin: 16mm 15mm 18mm 15mm; }
* { box-sizing: border-box; }
body { font-family: "Liberation Sans", "DejaVu Sans", Arial, sans-serif; font-size: 9.6pt;
       line-height: 1.5; color: #1f2937; margin: 0; }
section.chapter { break-before: page; }
h1 { font-size: 21pt; color: #0f172a; border-bottom: 3px solid #2563eb; padding-bottom: 6px; margin: 0 0 14px; }
h2 { font-size: 14pt; color: #1e3a8a; margin: 20px 0 6px; break-after: avoid; }
h3 { font-size: 11.5pt; color: #0f172a; margin: 14px 0 4px; break-after: avoid; }
h4 { font-size: 10pt; margin: 12px 0 4px; break-after: avoid; }
p, li { orphans: 3; widows: 3; }
a { color: #1d4ed8; text-decoration: none; }
table { border-collapse: collapse; width: 100%; font-size: 8.4pt; margin: 8px 0 12px; }
th, td { border: 1px solid #d1d5db; padding: 4px 6px; vertical-align: top; text-align: left; }
th { background: #eef2f7; }
tr { break-inside: avoid; }
code { font-family: "DejaVu Sans Mono", "Liberation Mono", monospace; font-size: 8.2pt;
       background: #f1f5f9; padding: 0 3px; border-radius: 3px; overflow-wrap: anywhere; }
pre { background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; padding: 8px 10px;
      white-space: pre-wrap; overflow-wrap: anywhere; font-size: 7.8pt; line-height: 1.4; }
pre code { background: none; padding: 0; font-size: inherit; }
pre.mermaid { background: none; border: none; text-align: center; white-space: pre; break-inside: avoid; }
img { max-width: 100%; }
pre.mermaid svg { max-width: 100% !important; height: auto; max-height: 235mm; }
img { max-width: 100%; }
blockquote { border-left: 3px solid #cbd5e1; margin: 8px 0; padding: 2px 12px; color: #475569; }
.cover { height: 255mm; display: flex; flex-direction: column; justify-content: center; }
.cover h1 { font-size: 40pt; border: none; margin: 0; }
.cover .sub { font-size: 15pt; color: #475569; margin: 6px 0 28px; }
.cover .meta { font-size: 10pt; color: #64748b; }
.cover img { margin: 26px 0; border: 1px solid #e2e8f0; border-radius: 12px; }
nav.toc { break-before: page; }
nav.toc ol { padding-left: 18px; }
nav.toc > ol > li { font-weight: 700; margin-top: 8px; }
nav.toc li li { font-weight: 400; margin-top: 1px; }
"""


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def svg_data_uri(path: Path) -> str:
    """Images are embedded: the page is built with set_content, which has no base URL."""
    mime = "image/png" if path.suffix.lower() == ".png" else "image/svg+xml"
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode()


def fix_links(body: str, src: str, cid: str) -> str:
    """Links between the docs become jumps inside the PDF; links to code go to GitHub."""
    base = posixpath.dirname(src)

    def repl(m):
        href = html.unescape(m.group(1))
        if href.startswith(("http://", "https://", "mailto:")):
            return m.group(0)
        if href.startswith("#"):
            return f'href="#{cid}-{href[1:]}"'
        path, _, frag = href.partition("#")
        target = posixpath.normpath(posixpath.join(base, path))
        if target in CHAPTER_OF:
            other = CHAPTER_OF[target]
            return f'href="#{other}-{frag}"' if frag else f'href="#{other}"'
        return f'href="{REPO_URL}{target}{"#" + frag if frag else ""}"'

    return re.sub(r'href="([^"]+)"', repl, body)


def chapter(src: str, cid: str, title: str) -> tuple[str, list]:
    text = read(src)
    text = re.sub(r"\A# .*\n", "", text)  # the file's own title: replaced by the chapter title
    if src == "README.md":  # the links line points at the separate files and at this PDF
        text = re.sub(r"^\*\*\[Documentation \(PDF\)\].*\n", "", text, flags=re.M)
        # the diagram images: the Architecture chapter that follows has the same diagrams, full size
        text = re.sub(r"^## Architecture and database schema\n.*?(?=^## )", "", text, flags=re.M | re.S)
        # the collapsible pipeline diagram: the Architecture chapter has it too
        text = re.sub(r"^<details>.*?^</details>\n", "", text, flags=re.M | re.S)
    if src == "docs/API.md":  # its own contents list: the PDF has one
        text = re.sub(r"^## Contents\n.*?(?=^## )", "", text, flags=re.M | re.S)
    # wide left-to-right diagrams shrink to unreadable on a portrait page: draw them top-down
    text = text.replace("```mermaid\nflowchart LR", "```mermaid\nflowchart TB")
    md = markdown.Markdown(
        extensions=["tables", "fenced_code", "toc", "sane_lists", "attr_list"],
        extension_configs={"toc": {"slugify": lambda v, sep: f"{cid}-{slugify(v, sep)}",
                                   "toc_depth": "2-3"}})
    body = md.convert(text)
    body = re.sub(r'<pre><code class="language-mermaid">(.*?)</code></pre>',
                  r'<pre class="mermaid">\1</pre>', body, flags=re.S)
    body = re.sub(r'src="([^"]+\.(?:svg|png))"',
                  lambda m: f'src="{svg_data_uri(ROOT / posixpath.normpath(posixpath.join(posixpath.dirname(src), m.group(1))))}"',
                  body)
    body = fix_links(body, src, cid)
    return f'<section class="chapter" id="{cid}"><h1>{html.escape(title)}</h1>{body}</section>', md.toc_tokens


def build_html() -> str:
    parts, toc = [], []
    for src, cid, title in CHAPTERS:
        body, tokens = chapter(src, cid, title)
        parts.append(body)
        subs = "".join(f'<li><a href="#{t["id"]}">{t["name"]}</a></li>' for t in tokens if t["level"] == 2)
        toc.append(f'<li><a href="#{cid}">{html.escape(title)}</a><ol>{subs}</ol></li>')
    today = dt.date.today().strftime("%d %B %Y")
    cover = f"""<div class="cover">
      <h1>InvoiceLens</h1>
      <div class="sub">AI-powered document intelligence for invoices: documentation</div>
      <img src="{svg_data_uri(ROOT / 'docs/images/how-it-works.svg')}" alt="How InvoiceLens works">
      <div class="meta">Generated {today} from the Markdown files in the repository.<br>
      Overview, architecture and database schema, API reference, monitoring, testing,
      evaluation and AI use disclosure.</div></div>"""
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>InvoiceLens documentation</title>
      <style>{CSS}</style><script src="{MERMAID}"></script></head>
      <body>{cover}<nav class="toc"><h1>Contents</h1><ol>{"".join(toc)}</ol></nav>{"".join(parts)}</body></html>"""


def main() -> None:
    page_html = build_html()
    footer = ('<div style="font-size:7.5pt;color:#64748b;width:100%;padding:0 15mm;display:flex;'
              'justify-content:space-between;font-family:Arial,sans-serif"><span>InvoiceLens documentation</span>'
              '<span><span class="pageNumber"></span> / <span class="totalPages"></span></span></div>')
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content(page_html, wait_until="networkidle")
        n = page.evaluate("""async () => {
            mermaid.initialize({startOnLoad: false, theme: 'neutral', securityLevel: 'loose',
                                flowchart: {useMaxWidth: true, nodeSpacing: 22, rankSpacing: 28, padding: 6},
                                er: {useMaxWidth: true}});
            await mermaid.run({querySelector: 'pre.mermaid'});
            return document.querySelectorAll('pre.mermaid svg').length; }""")
        errors = page.evaluate("document.body.innerText.includes('Syntax error in text')")
        if errors:
            raise SystemExit("A Mermaid diagram failed to render")
        page.pdf(path=str(OUT), format="A4", print_background=True, outline=True, tagged=True,
                 display_header_footer=True, header_template="<span></span>", footer_template=footer,
                 margin={"top": "16mm", "bottom": "18mm", "left": "15mm", "right": "15mm"})
        browser.close()
    print(f"{OUT.relative_to(ROOT)}: {OUT.stat().st_size // 1024} KB, {n} diagrams rendered")
    if os.environ.get("KEEP_HTML"):
        (ROOT / "documentation" / "InvoiceLens-Documentation.html").write_text(page_html, encoding="utf-8")


if __name__ == "__main__":
    main()
