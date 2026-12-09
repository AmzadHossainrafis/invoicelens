"""Browser test of the web UI with Playwright (real Chromium).

  docker run --rm --network host -e E2E_EMAIL -e E2E_PASSWORD -v $PWD:/work -w /work \
      mcr.microsoft.com/playwright/python:v1.49.0-noble \
      sh -c "pip install -q playwright==1.49.0 && python frontend/e2e/ui_check.py UPLOAD_FILE OUT_DIR"

Expects the stack to be running with data in that account's workspace: run
backend/scripts/e2e_check.py first with the same E2E_EMAIL and E2E_PASSWORD.
"""
import os
import re
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

BASE = "http://localhost:3000"
EMAIL, PASSWORD = os.environ["E2E_EMAIL"], os.environ["E2E_PASSWORD"]
upload_file, out = Path(sys.argv[1]), Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
results, console_errors = [], []


def check(name, fn):
    try:
        fn()
        results.append((name, True, ""))
        print(f"✅ {name}", flush=True)
    except Exception as e:  # noqa: BLE001
        results.append((name, False, str(e).splitlines()[0][:200]))
        print(f"❌ {name} — {str(e).splitlines()[0][:200]}", flush=True)


with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.on("console", lambda m: m.type == "error" and console_errors.append(m.text))
    page.on("pageerror", lambda e: console_errors.append(str(e)))
    shot = lambda name: page.screenshot(path=str(out / f"{name}.png"), full_page=True)  # noqa: E731

    # ---- signed out, then sign in ----
    def signed_out():
        page.goto(BASE)
        expect(page.get_by_role("link", name="Create a free account")).to_be_visible()
        page.goto(f"{BASE}/documents")
        expect(page).to_have_url(re.compile(r"/login\?next=%2Fdocuments"))
    check("Signed out: home invites sign-up, app pages send to sign-in", signed_out)

    def sign_in():
        page.get_by_label("Email").fill(EMAIL)
        page.get_by_label("Password").fill(PASSWORD)
        page.get_by_role("button", name="Sign in").click()
        expect(page).to_have_url(re.compile(r"/documents$"))
        expect(page.get_by_role("button", name="Sign out")).to_be_visible()
    check("Sign in through the form, back to the page asked for", sign_in)

    # ---- home ----
    def home():
        page.goto(BASE)
        expect(page.get_by_role("heading", name="How it works")).to_be_visible()
        expect(page.locator(".step")).to_have_count(5)
        page.get_by_role("link", name="Upload documents").click()
        expect(page).to_have_url(re.compile(r"/documents$"))
        shot("0_home")
    check("Home page explains the product and links to Documents", home)

    # ---- documents dashboard ----
    def dashboard():
        page.goto(f"{BASE}/documents")
        expect(page.get_by_role("heading", name="Documents")).to_be_visible()
        expect(page.locator(".stat").first).to_be_visible()
        expect(page.locator("table tbody tr").first).to_be_visible()
        shot("1_dashboard")
    check("Dashboard shows stats and documents", dashboard)

    def upload():
        page.locator("input[type=file]").set_input_files(str(upload_file))
        expect(page.locator(".upload-results")).to_contain_text("Queued", timeout=30_000)
        row = page.locator("table tbody tr").first
        expect(row).to_contain_text(upload_file.name)
        expect(row.locator(".badge").first).not_to_contain_text(re.compile("Queued|Reading|Extracting"), timeout=120_000)
        shot("2_after_upload")
    check("Upload a file and watch it process live", upload)

    def status_filter():
        page.get_by_role("tab", name="Needs review").click()  # e2e_check always leaves some
        expect(page.locator("table tbody tr").first).to_contain_text("Needs review")
        page.get_by_role("tab", name="All").click()
    check("Filter documents by status", status_filter)

    # ---- document detail ----
    def document_detail():
        page.goto(f"{BASE}/documents")
        page.get_by_role("link", name=re.compile("acme_invoices.pdf")).first.click()
        expect(page.get_by_role("heading", name="acme_invoices.pdf")).to_be_visible()
        expect(page.get_by_text("Invoices found (2)")).to_be_visible()
        expect(page.get_by_text("Processing history")).to_be_visible()
        shot("3_document")
    check("Document page lists invoices and history", document_detail)

    # ---- invoice list ----
    def invoice_list():
        page.goto(f"{BASE}/invoices?needs_review=true")
        expect(page.locator("table tbody tr").first).to_be_visible()
        expect(page.locator("table tbody")).not_to_contain_text("Valid")
        page.get_by_label("Search invoices").fill("INV-2024-0102")
        page.wait_for_url(re.compile(r"q=INV-2024-0102"), timeout=5000)
        rows = page.locator("table tbody tr")
        expect(rows.first).to_contain_text("INV-2024-0102")
        # waits for the filtered list: the unfiltered one may also start with this invoice
        expect(rows.filter(has_not_text="INV-2024-0102")).to_have_count(0)
        shot("4_invoices")
    check("Invoice list filters (URL keeps filters)", invoice_list)

    # ---- review & correct ----
    def review():
        page.locator("table tbody tr").first.click()
        expect(page.get_by_role("heading", name="INV-2024-0102")).to_be_visible()
        expect(page.locator(".issues")).to_contain_text("CROSS_MISMATCH")
        img = page.locator(".page-images img").first
        expect(img).to_be_visible()
        page.wait_for_function("img => img.complete && img.naturalWidth > 0", arg=img.element_handle(), timeout=15_000)
        shot("5_review_before")
    check("Review screen shows issues and original PDF", review)

    def live_math():
        total = page.get_by_role("textbox", name="Total", exact=True)
        total.fill("999")
        expect(page.locator(".checks")).to_contain_text("✕ Subtotal + tax = total")
        total.fill("137.50")
        expect(page.locator(".checks")).to_contain_text("✓ Subtotal + tax = total")
    check("Live arithmetic check updates while typing", live_math)

    def bad_input():
        page.get_by_role("textbox", name="Invoice date", exact=True).fill("15/03/2024")
        page.get_by_role("button", name=re.compile("Save")).click()
        expect(page.locator(".alert-bad")).to_contain_text("YYYY-MM-DD")
        page.get_by_role("button", name="Discard").click()
    check("Invalid correction shows a clear error", bad_input)

    def approve():
        page.get_by_label("Note").fill("Ledger figure confirmed wrong by AP team")
        page.get_by_role("button", name="Approve anyway").click()
        expect(page.locator(".alert-ok")).to_contain_text("Approved")
        expect(page.locator(".page-head")).to_contain_text("Approved")
        expect(page.locator(".timeline")).to_contain_text("Ledger figure confirmed wrong")
        shot("6_review_approved")
        page.get_by_role("button", name="Revoke approval").click()
        expect(page.locator(".page-head")).to_contain_text("Needs review")
    check("Approve with note, then revoke", approve)

    def related():
        page.get_by_role("link", name=re.compile("open related invoice")).first.click()
        expect(page.locator(".sheet")).to_be_visible()
        expect(page.locator(".sheet tr.hit")).to_have_count(1)
        shot("7_related_ledger_row")
    check("Related invoice opens the ledger with the row highlighted", related)

    def correct_ledger():
        page.get_by_role("textbox", name="Total", exact=True).fill("137.50")
        page.get_by_role("button", name=re.compile("Save 1 change")).click()
        expect(page.locator(".alert-ok")).to_contain_text("Corrections saved")
        expect(page.locator(".issues")).to_contain_text("CROSS_VERIFIED")
        expect(page.locator(".timeline")).to_contain_text("Total")
        shot("8_corrected")
    check("Correcting the ledger resolves the cross-check", correct_ledger)

    # ---- search ----
    def search():
        page.goto(f"{BASE}/search")
        page.get_by_label("Search query").fill("office supplies")
        page.get_by_role("button", name="Search").click()
        expect(page.get_by_role("heading", name=re.compile("Invoices"))).to_be_visible(timeout=20_000)
        expect(page.locator(".results").first).to_contain_text(re.compile("BENGAL", re.I))
        shot("9_search_semantic")
        page.get_by_role("tab", name="Keyword").click()
        page.get_by_label("Search query").fill("welding")
        page.get_by_role("button", name="Search").click()
        expect(page.locator(".snippet mark").first).to_be_visible(timeout=10_000)
        shot("10_search_keyword")
    check("Semantic and keyword search", search)

    def not_found():
        page.goto(f"{BASE}/invoices/does-not-exist")
        expect(page.locator(".alert-bad")).to_contain_text("not found")
    check("Unknown invoice shows an error, not a crash", not_found)

    def mobile():
        page.set_viewport_size({"width": 420, "height": 900})
        page.goto(f"{BASE}/invoices")
        expect(page.locator("table tbody tr").first).to_be_visible()
        shot("11_mobile")
    check("Works on a narrow screen", mobile)

    browser.close()

# expected: 404 from the not-found test, 422 from the invalid-date test
real_errors = [e for e in console_errors if "404" not in e and "422" not in e]
check("No JavaScript errors in the browser console", lambda: (_ for _ in ()).throw(AssertionError(real_errors[:3])) if real_errors else None)
ok = sum(1 for _, passed, _ in results if passed)
print(f"\n{ok}/{len(results)} UI checks passed")
sys.exit(0 if ok == len(results) else 1)
