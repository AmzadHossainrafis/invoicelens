"use client";
import Link from "next/link";
import { useState } from "react";
import { Empty, ErrorBox, ReviewBadge, Snippet } from "@/components/ui";
import { api, fmtMoney, qs, SearchHit } from "@/lib/api";

const MODES = [
  { value: "hybrid", label: "Smart", hint: "Combines exact keywords with meaning" },
  { value: "keyword", label: "Keyword", hint: "Exact words, invoice numbers, names" },
  { value: "semantic", label: "Meaning", hint: "Finds related concepts, e.g. “office supplies” finds paper" },
] as const;
const EXAMPLES = ["office supplies", "steel fasteners", "INV-2024", "invoices from Acme"];

export default function SearchPage() {
  const [q, setQ] = useState("");
  const [mode, setMode] = useState<(typeof MODES)[number]["value"]>("hybrid");
  const [res, setRes] = useState<{ results: SearchHit[]; warning: string | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [showAll, setShowAll] = useState(false);

  async function run(query = q, m = mode) {
    if (!query.trim()) return;
    setBusy(true);
    setError(null);
    setShowAll(false);
    try {
      setRes(await api(`/search${qs({ q: query.trim(), mode: m, limit: 30 })}`));
    } catch (e) {
      setError((e as Error).message);
      setRes(null);
    } finally {
      setBusy(false);
    }
  }

  // semantic search always returns nearest neighbours; show the best few first
  const allInvoices = res?.results.filter((h) => h.type === "invoice") ?? [];
  const invoices = showAll ? allInvoices : allInvoices.slice(0, 8);
  const pages = res?.results.filter((h) => h.type === "page") ?? [];

  return (
    <>
      <h1>Search</h1>
      <section className="card">
        <form className="searchbar" onSubmit={(e) => { e.preventDefault(); run(); }} role="search">
          <input className="input grow big" type="search" autoFocus value={q} onChange={(e) => setQ(e.target.value)}
            placeholder="Search everything processed — try “office supplies” or an invoice number" aria-label="Search query" />
          <button className="btn btn-primary" disabled={busy || !q.trim()}>{busy ? "Searching…" : "Search"}</button>
        </form>
        <div className="toolbar">
          <div className="segmented" role="tablist" aria-label="Search mode">
            {MODES.map((m) => (
              <button key={m.value} role="tab" aria-selected={mode === m.value} title={m.hint}
                className={mode === m.value ? "active" : ""}
                onClick={() => { setMode(m.value); if (res) run(q, m.value); }}>{m.label}</button>
            ))}
          </div>
          <span className="muted small">{MODES.find((m) => m.value === mode)?.hint}</span>
        </div>
        {!res && !error && (
          <div className="examples muted small">
            Try: {EXAMPLES.map((e) => (
              <button key={e} className="chip" onClick={() => { setQ(e); run(e); }}>{e}</button>
            ))}
          </div>
        )}
      </section>

      <ErrorBox message={error} />
      {res?.warning && <div className="alert alert-warn">{res.warning}</div>}

      {res && res.results.length === 0 && <Empty>No results for “{q}”.</Empty>}

      {invoices.length > 0 && (
        <section className="card">
          <h2>Invoices</h2>
          <ul className="results">
            {invoices.map((h, i) => {
              const inv = h.invoice!;
              return (
                <li key={i}>
                  <Link href={`/invoices/${inv.id}`} className="result">
                    <div className="result-main">
                      <b>{inv.invoice_number ?? "No number"}</b> · {inv.supplier_name ?? "unknown supplier"}
                      <span className="muted"> → {inv.customer_name ?? "unknown"}</span>
                      <div className="muted small">{inv.invoice_date ?? "no date"} · {h.filename}</div>
                    </div>
                    <div className="result-side">
                      <div className="num">{fmtMoney(inv.total, inv.currency)}</div>
                      <ReviewBadge needsReview={inv.needs_review} approved={inv.approved} />
                    </div>
                  </Link>
                </li>
              );
            })}
          </ul>
          {allInvoices.length > invoices.length && (
            <button className="btn btn-sm show-more" onClick={() => setShowAll(true)}>
              Show {allInvoices.length - invoices.length} more (less relevant)
            </button>
          )}
        </section>
      )}

      {pages.length > 0 && (
        <section className="card">
          <h2>Matching pages</h2>
          <ul className="results">
            {pages.map((h, i) => (
              <li key={i}>
                <Link href={`/documents/${h.document_id}`} className="result">
                  <div className="result-main">
                    <b>{h.filename}</b>
                    <span className="muted small"> · page {h.page_no}
                      {!!h.other_matching_pages && ` · +${h.other_matching_pages} more page${h.other_matching_pages > 1 ? "s" : ""} from this file`}
                    </span>
                    <div className="small"><Snippet text={h.snippet} /></div>
                  </div>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}
