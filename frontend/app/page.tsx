"use client";
import Link from "next/link";
import { useSession } from "@/components/Session";
import { fmtMs, Stats } from "@/lib/api";
import { useApi } from "@/lib/hooks";

const REPO = "https://github.com/AmzadHossainrafis/invoicelens";

const STEPS = [
  {
    title: "Upload",
    text: "Drop in many files at once. Each one is opened and checked before it is stored: corrupted, "
      + "password-protected and disguised files are refused with the reason.",
  },
  {
    title: "Read",
    text: "Digital PDFs give their text directly. Scans and photos are cleaned with OpenCV and read with OCR; "
      + "when OCR is unsure, Gemini reads the image. Spreadsheets are read cell by cell.",
  },
  {
    title: "Extract",
    text: "Gemini returns the invoice fields and line items as JSON. A value that is not on the document stays "
      + "empty: it is never guessed. Claude can take over if Gemini fails.",
  },
  {
    title: "Validate",
    text: "Plain code, not AI, checks every invoice: the arithmetic, missing fields, duplicates, and whether "
      + "each value really appears in the document.",
  },
  {
    title: "Review and search",
    text: "Anything doubtful goes to a person, who sees the original next to the fields and corrects them. "
      + "Everything is searchable by keyword or by meaning.",
  },
];

const FORMATS = [
  { type: "pdf", name: "PDF", text: "Digital and scanned, mixed in one file; several invoices per file; long files read page by page." },
  { type: "image", name: "JPG · PNG · TIFF", text: "Phone photos, screenshots and multi-page faxes, graded for quality." },
  { type: "xlsx", name: "XLSX · XLS", text: "Every sheet of a workbook. Columns are recognised from the headers." },
  { type: "csv", name: "CSV", text: "Delimiter and encoding detected; headers and number formats in other languages." },
];

const CHECKS = [
  ["Arithmetic", "Line items add up to the subtotal, and subtotal + tax equals the total."],
  ["Missing fields", "No invoice number, date, supplier or total: flagged, never filled in."],
  ["Grounding", "Every extracted value must appear in the document's text, so an invented value is caught."],
  ["Duplicates", "The same invoice uploaded twice, even as a different file type."],
  ["Cross-checks", "Invoices matched by number across documents: a PDF against a scan or an Excel ledger."],
  ["Image quality", "Poor photos are read but sent to review; unreadable ones are refused at upload."],
];

export default function HomePage() {
  const { me } = useSession();
  // signed out: no stats call (it would send the visitor to the sign-in page)
  const stats = useApi<Stats>(me ? "/stats" : null, { intervalMs: 10000, poll: () => true });
  const s = stats.data;

  return (
    <div className="home">
      <section className="hero">
        <div className="hero-text">
          <p className="eyebrow">Document intelligence for accounts payable</p>
          <h1>Invoices in any format, turned into checked, searchable data</h1>
          <p className="lead">
            InvoiceLens reads PDFs, scans, phone photos, Excel workbooks and CSV files, extracts every invoice
            with AI, checks each value with plain code, and sends only the doubtful ones to a person.
          </p>
          {me === null ? (
            <div className="btn-row">
              <Link href="/signup" className="btn btn-primary btn-lg">Create a free account</Link>
              <Link href="/login" className="btn btn-lg">Sign in</Link>
            </div>
          ) : (
            <div className="btn-row">
              <Link href="/documents" className="btn btn-primary btn-lg">Upload documents</Link>
              <Link href="/invoices?needs_review=true" className="btn btn-lg">Review queue</Link>
              <Link href="/search" className="btn btn-lg">Search</Link>
            </div>
          )}
        </div>
        {me && s && (
          <div className="hero-stats" aria-label="Your workspace">
            <div className="muted small">In {me.workspace?.name ?? "your workspace"}</div>
            <HeroStat value={s.documents} label="documents" />
            <HeroStat value={s.invoices} label="invoices extracted" />
            <HeroStat value={s.invoices_needing_review} label="waiting for review" href="/invoices?needs_review=true" />
            <HeroStat value={fmtMs(s.avg_processing_ms)} label="average per document" />
          </div>
        )}
      </section>

      <section>
        <h2 className="home-h2">How it works</h2>
        <ol className="steps">
          {STEPS.map((step, i) => (
            <li key={step.title} className="step">
              <span className="step-no" aria-hidden>{i + 1}</span>
              <h3>{step.title}</h3>
              <p>{step.text}</p>
            </li>
          ))}
        </ol>
        <p className="muted small">
          Uploads return at once. The work happens in background workers, and the status updates live.
          Your documents are private to your workspace.
        </p>
      </section>

      <div className="home-cols">
        <section>
          <h2 className="home-h2">What it reads</h2>
          <ul className="format-list">
            {FORMATS.map((f) => (
              <li key={f.name}>
                <span className={`ftype ftype-${f.type}`}>{f.type === "image" ? "img" : f.type}</span>
                <div><strong>{f.name}</strong><div className="muted">{f.text}</div></div>
              </li>
            ))}
          </ul>
        </section>

        <section>
          <h2 className="home-h2">What it checks</h2>
          <ul className="check-list">
            {CHECKS.map(([name, text]) => (
              <li key={name}><strong>{name}.</strong> <span className="muted">{text}</span></li>
            ))}
          </ul>
        </section>
      </div>

      <section>
        <h2 className="home-h2">What it extracts</h2>
        <div className="card field-chips">
          {["Invoice number", "Invoice date", "Supplier", "Customer", "Subtotal", "Tax", "Total", "Currency",
            "Line items"].map((f) => <span key={f} className="badge badge-neutral">{f}</span>)}
          <p className="muted small">
            Each field has a confidence score, shown next to the original page or spreadsheet rows.
            Corrections are re-validated and kept in the invoice&apos;s history.
          </p>
        </div>
      </section>

      <section>
        <h2 className="home-h2">Measured on labelled invoices</h2>
        <div className="measured">
          <Measure value="96–99%" label="field accuracy on 3 labelled test sets" />
          <Measure value="29 / 29" label="planted problems caught on every set" />
          <Measure value="~10 s" label="median time per document" />
          <Measure value="300" label="automated tests, run on every push" />
        </div>
        <p className="muted small">
          Scored by code rules and checked by an LLM judge. The weak spots are reported too: see
          the <a href={`${REPO}#evaluation-golden-datasets-code-rules-and-an-llm-judge`}>evaluation</a>.
        </p>
      </section>
    </div>
  );
}

function HeroStat({ value, label, href }: { value: number | string; label: string; href?: string }) {
  const body = <><span className="hero-stat-value">{value}</span> <span className="muted">{label}</span></>;
  return href ? <Link href={href} className="hero-stat hero-stat-link">{body}</Link> : <div className="hero-stat">{body}</div>;
}

function Measure({ value, label }: { value: string; label: string }) {
  return (
    <div className="stat">
      <div className="stat-value">{value}</div>
      <div className="stat-label">{label}</div>
    </div>
  );
}
