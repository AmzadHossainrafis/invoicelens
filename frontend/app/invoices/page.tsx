"use client";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { Empty, ErrorBox, ReviewBadge } from "@/components/ui";
import { fmtMoney, InvoiceBrief, qs } from "@/lib/api";
import { useApi } from "@/lib/hooks";

const ISSUE_CODES = [
  "TOTAL_MISMATCH", "LINE_ITEMS_SUBTOTAL_MISMATCH", "LINE_ITEM_MISMATCH", "MISSING_FIELD",
  "DUPLICATE_INVOICE", "CROSS_MISMATCH", "CROSS_VERIFIED", "NOT_FOUND_IN_SOURCE", "LOW_CONFIDENCE",
  "LOW_OCR_QUALITY", "INVALID_DATE", "FUTURE_DATE", "TAX_EXCEEDS_SUBTOTAL", "NEGATIVE_AMOUNT",
];
const KEYS = ["q", "needs_review", "issue_code", "currency", "date_from", "date_to", "min_total", "max_total", "sort"] as const;
type Filters = Record<(typeof KEYS)[number], string>;
const PAGE = 50;

export default function InvoicesPage() {
  return <Suspense fallback={<p className="muted">Loading…</p>}><InvoiceList /></Suspense>;
}

function InvoiceList() {
  const router = useRouter();
  const params = useSearchParams();
  // filters live in the URL so a filtered view can be bookmarked / shared
  const fromUrl = () => Object.fromEntries(KEYS.map((k) => [k, params.get(k) ?? (k === "sort" ? "-created" : "")])) as Filters;
  const [f, setF] = useState<Filters>(fromUrl);
  const [debounced, setDebounced] = useState(f);
  const [offset, setOffset] = useState(0);

  useEffect(() => {
    const t = setTimeout(() => setDebounced(f), 300);
    return () => clearTimeout(t);
  }, [f]);
  useEffect(() => {
    setOffset(0);
    router.replace(`/invoices${qs({ ...debounced, sort: debounced.sort === "-created" ? "" : debounced.sort })}`, { scroll: false });
  }, [debounced, router]);

  const { data, error, loading } = useApi<{ total: number; invoices: InvoiceBrief[] }>(
    `/invoices${qs({ ...debounced, limit: PAGE, offset })}`);
  const set = (k: keyof Filters) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setF({ ...f, [k]: e.target.value });
  const active = KEYS.some((k) => k !== "sort" && f[k]);

  return (
    <>
      <h1>Invoices</h1>
      <section className="card">
        <div className="filters">
          <input className="input grow" type="search" placeholder="Invoice number, supplier or customer…"
            value={f.q} onChange={set("q")} aria-label="Search invoices" />
          <select className="input" value={f.needs_review} onChange={set("needs_review")} aria-label="Review status">
            <option value="">Any status</option>
            <option value="true">Needs review</option>
            <option value="false">Valid / approved</option>
          </select>
          <select className="input" value={f.issue_code} onChange={set("issue_code")} aria-label="Issue type">
            <option value="">Any issue</option>
            {ISSUE_CODES.map((c) => <option key={c} value={c}>{c.replace(/_/g, " ").toLowerCase()}</option>)}
          </select>
          <input className="input w-sm" placeholder="Currency" value={f.currency} onChange={set("currency")} maxLength={3} aria-label="Currency" />
          <label className="inline">From <input className="input" type="date" value={f.date_from} onChange={set("date_from")} /></label>
          <label className="inline">To <input className="input" type="date" value={f.date_to} onChange={set("date_to")} /></label>
          <input className="input w-sm" inputMode="decimal" placeholder="Min total" value={f.min_total} onChange={set("min_total")} aria-label="Minimum total" />
          <input className="input w-sm" inputMode="decimal" placeholder="Max total" value={f.max_total} onChange={set("max_total")} aria-label="Maximum total" />
          <select className="input" value={f.sort} onChange={set("sort")} aria-label="Sort">
            <option value="-created">Newest first</option>
            <option value="-date">Invoice date ↓</option>
            <option value="date">Invoice date ↑</option>
            <option value="-total">Total ↓</option>
            <option value="total">Total ↑</option>
            <option value="supplier">Supplier A–Z</option>
          </select>
          {active && <button className="btn btn-sm" onClick={() => setF({ ...Object.fromEntries(KEYS.map((k) => [k, ""])), sort: f.sort } as Filters)}>Clear</button>}
        </div>

        <ErrorBox message={error} />
        <div className="muted small">{data ? `${data.total} invoice${data.total === 1 ? "" : "s"}` : loading ? "Loading…" : ""}</div>
        {data && data.invoices.length === 0 ? <Empty>No invoices match these filters.</Empty> : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr><th>Invoice</th><th>Date</th><th>Supplier</th><th>Customer</th><th className="num">Total</th><th>Status</th><th>Source file</th></tr>
              </thead>
              <tbody>
                {data?.invoices.map((i) => (
                  <tr key={i.id} className="clickable" onClick={() => router.push(`/invoices/${i.id}`)}>
                    <td><Link href={`/invoices/${i.id}`} onClick={(e) => e.stopPropagation()}>{i.invoice_number ?? <i className="muted">missing</i>}</Link></td>
                    <td>{i.invoice_date ?? "—"}</td>
                    <td>{i.supplier_name ?? "—"}</td>
                    <td>{i.customer_name ?? "—"}</td>
                    <td className="num">{fmtMoney(i.total, i.currency)}</td>
                    <td>
                      <ReviewBadge needsReview={i.needs_review} approved={i.approved} corrected={i.corrected} />
                      {!!i.issue_count && <span className="muted small"> {i.issue_count} issue{i.issue_count > 1 && "s"}</span>}
                    </td>
                    <td className="muted small">{i.filename}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {data && data.total > PAGE && (
          <div className="pager">
            <button className="btn btn-sm" disabled={offset === 0} onClick={() => setOffset(offset - PAGE)}>← Previous</button>
            <span className="muted small">{offset + 1}–{Math.min(offset + PAGE, data.total)} of {data.total}</span>
            <button className="btn btn-sm" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>Next →</button>
          </div>
        )}
      </section>
    </>
  );
}
