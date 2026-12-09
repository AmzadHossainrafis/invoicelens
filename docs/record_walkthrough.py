"""Record the walkthrough video automatically: a scripted browser uses the running app while
captions explain each step. Output: a WebM video (convert to MP4 with ffmpeg).

Start from an empty stack (docker compose down -v && docker compose up -d), then:

  docker run --rm --network host -u "$(id -u):$(id -g)" -e HOME=/tmp \\
    -e GF_PASS="$(grep '^GRAFANA_ADMIN_PASSWORD=' .env | cut -d= -f2-)" \\
    -v "$PWD:/repo:ro" -v "$PWD/walkthrough:/out" mcr.microsoft.com/playwright/python:v1.49.0-noble \\
    sh -c "pip install -q --user playwright==1.49.0 xlwt && python /repo/docs/record_walkthrough.py"

The files uploaded come from backend/eval/dataset, plus a small 2-sheet .xls workbook this
script writes (xlwt), since the dataset has no old-format Excel file.
"""
import base64
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

REPO = Path(os.environ.get("REPO", "/repo"))
OUT = Path(os.environ.get("OUT", "/out"))
APP, API, GRAFANA = "http://localhost:3000", "http://localhost:8000", "http://localhost:3001"
GITHUB = "https://github.com/AmzadHossainrafis/invoicelens"
W, H = 1280, 800
DATASET = REPO / "backend/eval/dataset"
FILES = ["batch_01.pdf", "digital_05.pdf", "photo_01.jpg", "photo_05_poor.jpg", "fax_batch.tiff",
         "ap_ledger_q1.xlsx", "digital_07.pdf", "scan_04.pdf", "scan_00.pdf", "digital_00.pdf",
         "resubmitted_photo.jpg", "eu_lines.csv", "corrupt_not_an_image.jpg", "corrupt_zip.xlsx",
         "corrupt_truncated.pdf", "image_01.png", "digital_09.pdf"]
XLS = Path("/tmp/office_supplies_2026.xls")
# two sheets, one invoice each: (sheet, invoice no, date, [(item, qty, unit price)])
XLS_INVOICES = [("January", "HOS-1041", "2026-01-14", [("Copy paper A4, box of 5 reams", 10, 24.50),
                                                         ("Toner cartridge, black", 3, 89.00)]),
                ("February", "HOS-1057", "2026-02-11", [("Ergonomic desk chair", 2, 149.00),
                                                          ("Dual monitor arm", 4, 39.75)])]


def write_xls(path: Path):
    """An Excel 97-2003 workbook: one sheet per month, one row per line item."""
    import xlwt
    wb = xlwt.Workbook()
    head = ["Invoice No", "Date", "Supplier", "Customer", "Description", "Qty", "Unit Price", "Amount",
            "Subtotal", "Tax", "Total", "Currency"]
    for sheet, number, date, lines in XLS_INVOICES:
        ws = wb.add_sheet(sheet)
        for c, h in enumerate(head):
            ws.write(0, c, h)
        sub = round(sum(q * u for _, q, u in lines), 2)
        tax = round(sub * 0.10, 2)
        for r, (item, qty, unit) in enumerate(lines, start=1):
            row = [number, date, "Harbor Office Supplies", "Lumen Design Studio", item, qty, unit,
                   round(qty * unit, 2), sub, tax, round(sub + tax, 2), "USD"]
            for c, v in enumerate(row):
                ws.write(r, c, v)
    wb.save(str(path))

# captions and a visible cursor, on every page the browser opens
OVERLAY = """
(() => {
  const css = `#wt-cap{position:fixed;left:50%;bottom:22px;transform:translateX(-50%);max-width:1100px;
    background:rgba(15,23,42,.92);color:#fff;font:500 21px/1.45 Arial,sans-serif;padding:14px 26px;
    border-radius:12px;z-index:2147483647;box-shadow:0 6px 24px rgba(0,0,0,.3);text-align:center}
    #wt-cap:empty{display:none} #wt-cap b{color:#93c5fd}
    #wt-cur{position:fixed;width:22px;height:22px;margin:-11px 0 0 -11px;border-radius:50%;
    background:rgba(239,68,68,.35);border:2px solid #ef4444;z-index:2147483647;pointer-events:none;
    transition:left .35s ease,top .35s ease;left:-50px;top:-50px}
    .wt-spot{outline:3px solid #ef4444 !important;outline-offset:3px;border-radius:6px}`;
  const ss = {get: k => { try { return sessionStorage.getItem(k); } catch (e) { return null; } },
              set: (k, v) => { try { sessionStorage.setItem(k, v); } catch (e) {} }};
  const add = () => {
    if (document.getElementById('wt-cap')) return;
    const s = document.createElement('style'); s.textContent = css; document.head.appendChild(s);
    const c = document.createElement('div'); c.id = 'wt-cap';
    c.innerHTML = ss.get('wt-cap') || ''; document.body.appendChild(c);
    const k = document.createElement('div'); k.id = 'wt-cur'; document.body.appendChild(k);
    const p = JSON.parse(ss.get('wt-pos') || 'null');
    if (p) { k.style.left = p[0] + 'px'; k.style.top = p[1] + 'px'; }
    document.addEventListener('mousemove', e => {
      k.style.left = e.clientX + 'px'; k.style.top = e.clientY + 'px';
      ss.set('wt-pos', JSON.stringify([e.clientX, e.clientY]));
    }, true);
  };
  if (document.body) add(); else document.addEventListener('DOMContentLoaded', add);
})();
"""

problems = []


def main():
    gf_pass = os.environ.get("GF_PASS", "admin")
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": W, "height": H}, record_video_dir=str(OUT),
                                  locale="en-US",  # Grafana does not start without a locale
                                  record_video_size={"width": W, "height": H})
        ctx.add_init_script(OVERLAY)
        page = ctx.new_page()
        page.set_default_timeout(30_000)
        ctx.request.post(f"{GRAFANA}/login", data={"user": "admin", "password": gf_pass})  # no password on screen
        t0 = time.time()
        Walkthrough(page).run()
        video = page.video.path()
        ctx.close()
        browser.close()
    final = OUT / "invoicelens-walkthrough.webm"
    Path(video).replace(final)
    print(f"\n{final} ({(time.time() - t0) / 60:.1f} min)")
    if problems:
        print("Scenes with problems:", *problems, sep="\n  ")
        return 1
    return 0


class Walkthrough:
    def __init__(self, page):
        self.page = page

    # ---------- helpers ----------
    def say(self, html, secs=None):
        """Show a caption, then hold it long enough to read."""
        self.page.evaluate("""h => { try { sessionStorage.setItem('wt-cap', h); } catch (e) {}
            const c = document.getElementById('wt-cap'); if (c) c.innerHTML = h; }""", html)
        words = len(html.replace("<b>", "").replace("</b>", "").split())
        self.page.wait_for_timeout(int(1000 * (secs if secs is not None else max(3.5, words / 2.8))))

    def go(self, url, settle=1500):
        self.page.goto(url)
        try:
            self.page.wait_for_load_state("networkidle", timeout=10_000)
        except Exception:  # pages that poll forever (GitHub Actions) never go idle
            pass
        self.page.wait_for_timeout(settle)

    def spot(self, locator, secs=2.5, click=False):
        """Move the cursor to an element and outline it (then click it, if asked)."""
        loc = locator.first
        loc.scroll_into_view_if_needed()
        box = loc.bounding_box()
        if box:
            self.page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=12)
        loc.evaluate("e => e.classList.add('wt-spot')")
        self.page.wait_for_timeout(int(secs * 1000))
        loc.evaluate("e => e.classList.remove('wt-spot')")
        if click:
            loc.click()
            self.page.wait_for_load_state("networkidle")
            self.page.wait_for_timeout(1500)

    def scroll(self, y, wait=1.5):
        self.page.evaluate("y => window.scrollTo({top: y, behavior: 'smooth'})", y)
        self.page.wait_for_timeout(int(wait * 1000))

    def api(self, path):
        return self.page.request.get(f"{APP}/api{path}").json()

    def docs(self):
        return {d["filename"]: d for d in self.api("/documents?limit=200")["documents"]}

    def invoice_with(self, filename, code=None):
        d = self.docs().get(filename)
        if not d:
            return None
        invs = self.api(f"/documents/{d['id']}")["invoices"]
        for inv in invs:
            if code is None or any(i["code"] == code for i in inv["issues"]):
                return inv
        return invs[0] if invs else None

    def card(self, title, sub="", image=None, secs=6):
        img = ""
        if image:
            data = base64.b64encode((REPO / image).read_bytes()).decode()
            img = f'<img src="data:image/png;base64,{data}" style="max-height:600px;max-width:1180px;margin-top:18px">'
        # served from a localhost URL: about:blank has no sessionStorage, and init scripts run on goto
        url, doc = f"{APP}/__walkthrough_card", f"""<html><body style="margin:0;height:100vh;display:flex;flex-direction:column;
            align-items:center;justify-content:center;background:#f8fafc;font-family:Arial,sans-serif">
            <div style="font-size:44px;font-weight:700;color:#0f172a">{title}</div>
            <div style="font-size:22px;color:#475569;margin-top:10px">{sub}</div>{img}</body></html>"""
        self.page.evaluate("() => { try { sessionStorage.removeItem('wt-cap'); } catch (e) {} }")  # new card, no old caption
        self.page.route(url, lambda route: route.fulfill(body=doc, content_type="text/html"))
        self.page.goto(url)
        self.page.unroute(url)
        self.page.wait_for_timeout(int(secs * 1000))

    def scene(self, name, fn):
        print(f"- {name}", flush=True)
        try:
            fn()
        except Exception as e:  # keep recording: one failed scene must not lose the video
            problems.append(f"{name}: {str(e).splitlines()[0][:160]}")
            print(f"  ! {problems[-1]}", flush=True)

    # ---------- scenes ----------
    def run(self):
        self.scene("intro", self.intro)
        self.scene("sign up", self.signup)
        self.scene("upload", self.upload)
        self.scene("api docs", self.api_docs)
        self.scene("monitoring", self.monitoring)
        self.scene("results", self.results)
        self.scene("multi-invoice pdf", self.multi_invoice)
        self.scene("json output", self.json_output)
        self.scene("review and correct", self.review)
        self.scene("missing field", self.missing_field)
        self.scene("poor photo", self.poor_photo)
        self.scene("png", self.png)
        self.scene("duplicates and cross-checks", self.cross_checks)
        self.scene("csv", self.csv)
        self.scene("xls with 2 sheets", self.xls)
        self.scene("reprocess", self.reprocess)
        self.scene("search", self.search)
        self.scene("tests", self.tests)
        self.scene("evaluation", self.evaluation)
        self.scene("ai prompts", self.prompts)
        self.scene("end", self.end)

    def intro(self):
        self.card("InvoiceLens", "AI-powered document intelligence for invoices: a walkthrough", secs=1)
        self.say("InvoiceLens reads invoices in any format: <b>PDFs, scans, phone photos, TIFF, Excel and CSV</b>.", 5)
        self.say("It extracts the fields with <b>Gemini</b>, checks every value with plain code, cross-checks "
                 "documents against each other, and sends anything doubtful to a person.")
        self.card("Architecture", "", "docs/images/architecture.png", secs=0.5)
        self.say("Next.js web app → <b>FastAPI</b> → PostgreSQL with pgvector. Uploads are queued in <b>Redis</b> "
                 "and processed by <b>2 background workers</b>; Claude is the fallback if Gemini fails.", 8)
        self.say("Prometheus and Grafana monitor everything. The whole stack starts with one command: "
                 "<b>docker compose up</b>. This recording starts from an <b>empty database</b>.", 7)

    def signup(self):
        self.go(APP)
        self.say("Every user has an account. Signing up creates a <b>private workspace</b>: what you upload "
                 "there, only you can see.", 6)
        self.spot(self.page.get_by_role("link", name="Create a free account"), 1.5, click=True)
        self.page.get_by_label("Name").press_sequentially("Demo User", delay=60)
        self.page.get_by_label("Email").press_sequentially(f"demo-{int(time.time())}@example.test", delay=40)
        self.page.get_by_label("Password").press_sequentially("walkthrough-demo-password", delay=25)
        self.say("Passwords are hashed with argon2id; the session lives in a cookie page scripts can't read.", 5)
        self.spot(self.page.get_by_role("button", name="Create account"), 1, click=True)
        self.page.wait_for_url(f"{APP}/documents")
        self.page.wait_for_load_state("networkidle")

    def upload(self):
        self.go(f"{APP}/documents")
        self.say("The Documents page of a fresh install: <b>no documents yet</b>.", 4)
        self.spot(self.page.get_by_role("button", name="Upload documents"), 1.5)
        self.say(f"Uploading <b>{len(FILES) + 1} files at once</b>: PDFs, a multi-invoice PDF, scans, phone "
                 "photos, a PNG, a TIFF fax, Excel <b>.xlsx and .xls</b> workbooks, a German CSV, and 3 broken files.", 7)
        write_xls(XLS)
        self.page.locator("input[type=file]").set_input_files([str(DATASET / f) for f in FILES] + [str(XLS)])
        self.page.locator(".upload-results").wait_for()
        self.page.wait_for_timeout(1500)
        self.spot(self.page.locator(".upload-results"), 1)
        self.say("Every file is checked <b>before</b> it is stored. The 3 broken files are refused at once, "
                 "with the reason; the truncated PDF can be repaired, so it is accepted with a warning.", 8)
        self.scroll(380)
        self.say("Upload returns immediately. The workers process the files in the background: watch the "
                 "statuses change <b>queued → processing → completed / needs review</b>, with no reload.", 10)

    def api_docs(self):
        self.go(f"{API}/docs", 2500)
        self.say("Meanwhile, the <b>REST API</b>: upload, status, results, corrections, reprocessing, page "
                 "images and search, all documented with OpenAPI. Every call needs an API key.", 8)
        self.scroll(500, 2)
        self.scroll(0, 1)

    def monitoring(self):
        self.go(f"{GRAFANA}/d/invoicelens/invoicelens?orgId=1&refresh=10s&from=now-15m&to=now&kiosk", 5000)
        self.say("<b>Grafana</b>, live while the files are processed: API traffic, queue, workers, documents by "
                 "status, Gemini calls and tokens, and the VM's CPU and memory.", 8)
        self.scroll(900, 2.5)
        self.say("Email alerts are set up too: if Gemini fails, and whether the fallback model answered.", 5)

    def results(self):
        deadline = time.time() + 600
        while time.time() < deadline:
            busy = [d for d in self.docs().values() if d["status"] in ("queued", "processing", "extracting_fields")]
            if not busy:
                break
            time.sleep(5)
        self.go(f"{APP}/documents")
        self.say("All files processed. Most invoices are <b>completed</b>; the ones with problems are marked "
                 "<b>needs review</b>, and the counters at the top show where to look.", 7)
        self.scroll(300, 2)

    def multi_invoice(self):
        d = self.docs()["batch_01.pdf"]
        self.go(f"{APP}/documents/{d['id']}")
        self.say("<b>batch_01.pdf</b> holds <b>3 invoices</b> with a blank page between them. Each is found "
                 "with its own page range; the blank page is skipped, never sent to the AI.", 8)
        self.spot(self.page.locator("table a").nth(0), 1.5, click=True)
        self.say("The review screen: the <b>original page</b> next to the extracted fields and line items, "
                 "with a confidence score for every field.", 7)
        self.say("Gemini returns JSON at temperature 0, and every value must actually appear in the document "
                 "(<b>grounding</b>), so an invented value is caught.", 7)
        self.scroll(500, 2)
        self.say("The arithmetic is checked live: line items = subtotal, and subtotal + tax = total.", 5)

    def review(self):
        inv = self.invoice_with("digital_05.pdf", "TOTAL_MISMATCH")
        self.go(f"{APP}/invoices?needs_review=true")
        self.say("The <b>Invoices</b> page, filtered to <b>needs review</b>.", 4)
        self.go(f"{APP}/invoices/{inv['id']}")
        self.spot(self.page.locator("section").filter(has_text="Validation").first, 1)
        self.say("<b>digital_05.pdf</b>: the printed total does not equal subtotal + tax. Validation is plain "
                 "code, not AI, and it shows the exact arithmetic.", 8)
        right = round(float(inv["subtotal"]) + float(inv["tax"]), 2)
        box = self.page.get_by_label("Total", exact=True)
        self.spot(box, 1)
        box.fill("")
        box.press_sequentially(f"{right:.2f}", delay=120)
        self.page.wait_for_timeout(1200)
        self.say(f"A reviewer corrects the total to <b>{right:,.2f}</b>: the checks turn green while typing.", 5)
        note = self.page.get_by_label("Note")
        note.scroll_into_view_if_needed()
        note.press_sequentially("Corrected total after checking the original", delay=40)
        self.spot(self.page.get_by_role("button", name="Save"), 1, click=True)
        self.page.wait_for_timeout(2000)
        self.say("Saved, and re-validated. Every correction is kept in the <b>history</b>: old value, new value "
                 "and the note.", 6)
        self.page.keyboard.press("End")
        self.page.wait_for_timeout(2500)

    def poor_photo(self):
        inv = self.invoice_with("photo_05_poor.jpg")
        self.go(f"{APP}/invoices/{inv['id']}")
        self.say("A <b>very poor phone photo</b>. OCR could not read it reliably, so <b>Gemini vision</b> read "
                 "the image itself.", 6)
        self.spot(self.page.locator("section").filter(has_text="Validation").first, 1)
        self.say("There is no clean text to verify those values against, so the invoice is <b>always sent to "
                 "review</b>, with the image-quality problems listed.", 7)

    def cross_checks(self):
        dup = self.invoice_with("resubmitted_photo.jpg", "DUPLICATE_INVOICE")
        if dup:
            self.go(f"{APP}/invoices/{dup['id']}")
            self.say("<b>Duplicates</b>: this photo is the same invoice as <b>digital_00.pdf</b>, uploaded "
                     "again. It is flagged, with a link to the first one.", 7)
        mis = self.invoice_with("digital_07.pdf", "CROSS_MISMATCH")
        self.go(f"{APP}/invoices/{mis['id']}")
        self.say("<b>Cross-checks</b>: every invoice is matched by number across all documents. This PDF "
                 "disagrees with the <b>Excel ledger</b>; the message names the field and both values.", 8)
        link = self.page.get_by_role("link", name="open related invoice →")
        self.spot(link, 1.5, click=True)
        self.say("One click opens the ledger row, <b>highlighted in the sheet</b>.", 5)
        ok = self.invoice_with("scan_00.pdf", "CROSS_VERIFIED")
        if ok:
            self.go(f"{APP}/invoices/{ok['id']}")
            self.say("And when they agree: this <b>scan</b> and its ledger row match, so it is "
                     "<b>cross-verified</b>.", 6)

    def csv(self):
        inv = self.invoice_with("eu_lines.csv")
        self.go(f"{APP}/invoices/{inv['id']}")
        self.say("A <b>CSV with German headers</b> (Rechnung, Datum, Lieferant) and German numbers "
                 "(1.234,56). Gemini maps the columns from the headers alone; pandas reads every row.", 8)
        self.say("Rows with the same invoice number become one invoice with its line items. Every value comes "
                 "straight from a cell, so <b>nothing can be invented</b>.", 7)

    def json_output(self):
        inv = self.invoice_with("batch_01.pdf")
        self.go(f"{APP}/api/invoices/{inv['id']}", 800)
        # the browser shows the raw response on one line: indent it, nothing else changes
        self.page.evaluate("""() => { const pre = document.querySelector('pre');
            if (pre) { pre.textContent = JSON.stringify(JSON.parse(pre.textContent), null, 2);
                       pre.style.font = '15px/1.45 monospace'; pre.style.padding = '12px 20px'; } }""")
        self.page.wait_for_timeout(800)
        self.say("The same invoice straight from the API (<b>GET /invoices/{id}</b>): structured JSON with "
                 "every field, its confidence and where it came from.", 7)
        self.page.mouse.wheel(0, 650)
        self.page.wait_for_timeout(1500)
        self.say("Line items, and the validation issues. A value the document does not show is "
                 "<b>null</b>, never guessed.", 6)

    def missing_field(self):
        inv = self.invoice_with("digital_09.pdf", "MISSING_FIELD")
        self.go(f"{APP}/invoices/{inv['id']}")
        self.spot(self.page.locator("section").filter(has_text="Validation").first, 1)
        self.say("<b>digital_09.pdf</b> has <b>no date</b> printed. The date is left empty instead of guessed, "
                 "and <b>MISSING_FIELD</b> sends the invoice to review.", 8)
        box = self.page.get_by_label("Invoice date", exact=True)
        if box.count():
            self.spot(box, 2)

    def png(self):
        inv = self.invoice_with("image_01.png")
        self.go(f"{APP}/invoices/{inv['id']}")
        how = "a <b>PNG</b> invoice: OpenCV cleans the image, then OCR reads it (Gemini vision if OCR is unsure)."
        if inv["source"] == "vision" and not inv["needs_review"]:
            self.say("And a <b>PNG</b> invoice. OCR was not confident enough, so <b>Gemini vision</b> read the image; "
                     "every check passed, so it is <b>completed</b>, with that noted.", 8)
        elif inv["needs_review"]:
            self.say(f"And {how} Something did not check out, so it waits for a reviewer; the reason is listed.", 8)
        else:
            self.say(f"And {how} Every check passed, so it is <b>completed</b> with no review.", 8)

    def xls(self):
        d = self.docs().get(XLS.name)
        self.go(f"{APP}/documents/{d['id']}")
        self.say("An old-format <b>Excel 97–2003 (.xls)</b> workbook with <b>2 sheets</b>, January and February. "
                 "Each sheet is read as a page, so each month's invoice is found.", 8)
        self.scroll(300, 1.5)
        inv = self.invoice_with(XLS.name)
        if inv:
            self.go(f"{APP}/invoices/{inv['id']}")
            self.say("The rows of one invoice become its line items; the values come straight from the cells.", 6)

    def reprocess(self):
        d = self.docs()["corrupt_truncated.pdf"]
        self.go(f"{APP}/documents/{d['id']}")
        self.say("<b>Reprocessing</b>: any document can be run again, for example after a fix. This is the "
                 "repaired, truncated PDF.", 6)
        self.spot(self.page.get_by_role("button", name="Reprocess"), 1.5, click=True)
        self.say("Back in the queue: the status updates live, and the run is added to the processing history.", 5)
        deadline = time.time() + 120
        while time.time() < deadline and self.docs()["corrupt_truncated.pdf"]["status"] in (
                "queued", "processing", "extracting_fields"):
            self.page.wait_for_timeout(2000)
        self.page.wait_for_timeout(2000)
        self.page.keyboard.press("End")
        self.page.wait_for_timeout(1500)
        self.say("If a job <b>fails</b> (for example an AI outage), it is retried automatically twice; after that "
                 "the Documents page shows <b>Retry failed</b>, which calls POST /documents/reprocess-failed.", 9)

    def tests(self):
        self.go(f"{GITHUB}/actions", 3000)
        self.say("<b>Automated tests</b>: every push runs CI on GitHub Actions: it builds the images, runs the "
                 "pytest suite, starts the stack and checks every API endpoint live.", 8)
        self.go(f"{GITHUB}/blob/master/docs/TESTING.md", 3000)
        self.say("<b>270 pytest tests</b> cover document processing, OCR, spreadsheet parsing, AI extraction "
                 "(with the model mocked), validation, the API and failure scenarios.", 8)
        self.page.mouse.wheel(0, 900)
        self.page.wait_for_timeout(2000)
        self.say("Plus checks against the running stack: every API endpoint, live end-to-end runs, edge cases "
                 "and a browser test. The results are in docs/TESTING.md.", 8)

    def prompts(self):
        self.go(f"{GITHUB}/blob/master/docs/AI_DISCLOSURE.md#prompts-used-by-the-system", 3000)
        self.say("<b>AI disclosure</b>: the exact prompts the system sends to Gemini, and how they changed "
                 "after evaluation.", 7)
        self.page.mouse.move(W * 0.6, H / 2, steps=8)  # over the file text, not the file tree
        self.page.mouse.wheel(0, 700)
        self.page.wait_for_timeout(2500)
        self.say("The same document discloses how an AI assistant (Claude Code) was used to build the project.", 6)

    def search(self):
        self.go(f"{APP}/search")
        q = self.page.get_by_label("Search query")
        self.page.get_by_role("tab", name="Keyword").click()
        number = self.invoice_with("digital_07.pdf")["invoice_number"]
        q.press_sequentially(number, delay=80)
        q.press("Enter")
        self.page.wait_for_timeout(2500)
        self.say(f"<b>Search</b> by keyword: the invoice number <b>{number}</b> finds the PDF and the matching "
                 "Excel ledger row (Postgres full-text and partial matches).", 7)
        self.page.get_by_role("tab", name="Meaning").click()
        q.fill("")
        q.press_sequentially("lighting and wiring", delay=60)
        q.press("Enter")
        self.page.wait_for_timeout(3500)
        self.say("By <b>meaning</b>: \"lighting and wiring\" finds the electrical supplier's LED panels and "
                 "cables, although neither word is in them (Gemini embeddings in pgvector).", 8)
        self.page.get_by_role("tab", name="Smart").click()
        self.page.wait_for_timeout(3000)
        self.say("<b>Smart</b> search combines both rankings.", 4)

    def evaluation(self):
        self.go(f"{GITHUB}#evaluation-golden-datasets-code-rules-and-an-llm-judge", 3500)
        self.say("Measured, not claimed: <b>3 golden datasets</b> of labelled invoices, scored by code rules and "
                 "by an <b>LLM judge</b> (Gemini), which agreed on every field.", 8)
        self.page.mouse.wheel(0, 700)
        self.page.wait_for_timeout(2500)
        self.say("<b>96–99% field accuracy</b>, every planted problem caught, and the weak spots documented, "
                 "not hidden. 270 automated tests run in CI on every push.", 8)

    def end(self):
        self.card("InvoiceLens", "github.com/AmzadHossainrafis/invoicelens", secs=1)
        self.say("Thanks for watching.", 4)


if __name__ == "__main__":
    sys.exit(main())
