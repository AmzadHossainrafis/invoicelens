"use client";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { Empty, ErrorBox, ReviewBadge, StatusBadge } from "@/components/ui";
import { api, BUSY, DocDetail, fmtBytes, fmtMoney, fmtMs, fmtTime } from "@/lib/api";
import { useApi } from "@/lib/hooks";

export default function DocumentPage() {
  const { id } = useParams<{ id: string }>();
  const doc = useApi<DocDetail>(`/documents/${id}`, {
    intervalMs: 2000,
    poll: (d) => BUSY.includes(d.status),
  });
  const [actionError, setActionError] = useState<string | null>(null);

  async function reprocess() {
    setActionError(null);
    try {
      await api(`/documents/${id}/reprocess`, { method: "POST" });
      doc.restart();
    } catch (e) {
      setActionError((e as Error).message);
    }
  }

  if (doc.error && !doc.data) return <ErrorBox message={doc.error} />;
  const d = doc.data;
  if (!d) return <p className="muted">Loading…</p>;
  const busy = BUSY.includes(d.status);
  const ocrPages = d.pages.filter((p) => p.method === "ocr");
  const errorPages = d.pages.filter((p) => p.method === "error");
  const poorPages = d.pages.filter((p) => p.quality && (p.quality.grade === "poor" || p.quality.grade === "unusable"));

  return (
    <>
      <div className="crumbs"><Link href="/documents">Documents</Link> / {d.filename}</div>
      <div className="page-head">
        <h1>{d.filename}</h1>
        <StatusBadge status={d.status} />
        <div className="spacer" />
        <a className="btn" href={`/api/documents/${d.id}/file`} target="_blank" rel="noopener">Open original</a>
        {!busy && d.can_edit && <button className="btn" onClick={reprocess}>Reprocess</button>}
      </div>
      <ErrorBox message={actionError} />
      {d.error && <div className={`alert ${d.status === "failed" ? "alert-bad" : "alert-warn"}`}>{d.error}</div>}

      <div className="facts">
        <Fact label="Type" value={d.file_type.toUpperCase()} />
        <Fact label="Size" value={fmtBytes(d.size_bytes)} />
        <Fact label={d.file_type.match(/xls|csv/) ? "Sheets" : "Pages"} value={d.page_count ?? "—"} />
        <Fact label="OCR pages" value={ocrPages.length ? `${ocrPages.length} (avg conf. ${Math.round(
          (ocrPages.reduce((s, p) => s + (p.ocr_confidence ?? 0), 0) / ocrPages.length) * 100)}%)` : "0"} />
        <Fact label="Processing time" value={fmtMs(d.processing_ms)} />
        <Fact label="Attempts" value={d.attempts} />
      </div>

      {errorPages.length > 0 && (
        <div className="alert alert-warn">
          {errorPages.length} page(s) could not be read: {errorPages.map((p) => p.page_no).join(", ")}
        </div>
      )}

      {poorPages.length > 0 && (
        <div className="alert alert-warn">
          Image quality: {poorPages.map((p) => `page ${p.page_no} ${p.quality!.grade === "unusable"
            ? "looks unreadable" : "is poor"} (${p.quality!.problems.join("; ")})`).join(". ")}.
          {" "}Invoices on these pages need review.
        </div>
      )}

      <section className="card">
        <h2>Invoices found ({d.invoices.length})</h2>
        {busy ? (
          <p className="muted"><span className="spinner" aria-hidden /> Processing… this page updates automatically.</p>
        ) : d.invoices.length === 0 ? (
          <Empty>{d.status === "not_invoice"
            ? "Nothing was extracted: only invoices and receipts are processed."
            : "No invoices were found in this document."}</Empty>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr><th>Invoice</th><th>Date</th><th>Supplier</th><th>Customer</th>
                  <th className="num">Total</th><th>{d.file_type.match(/xls|csv/) ? "Sheet" : "Pages"}</th><th>Status</th><th>Issues</th></tr>
              </thead>
              <tbody>
                {d.invoices.map((i) => {
                  const errs = i.issues.filter((x) => x.severity === "error").length;
                  const warns = i.issues.filter((x) => x.severity === "warning").length;
                  return (
                    <tr key={i.id}>
                      <td><Link href={`/invoices/${i.id}`}>{i.invoice_number ?? <i className="muted">missing</i>}</Link></td>
                      <td>{i.invoice_date ?? "—"}</td>
                      <td>{i.supplier_name ?? "—"}</td>
                      <td>{i.customer_name ?? "—"}</td>
                      <td className="num">{fmtMoney(i.total, i.currency)}</td>
                      <td>{i.page_start === i.page_end ? i.page_start : `${i.page_start}–${i.page_end}`}</td>
                      <td><ReviewBadge needsReview={i.needs_review} approved={i.approved} corrected={i.corrected} /></td>
                      <td className="small">
                        {errs > 0 && <span className="text-bad">{errs} error{errs > 1 && "s"} </span>}
                        {warns > 0 && <span className="text-warn">{warns} warning{warns > 1 && "s"}</span>}
                        {!errs && !warns && <span className="muted">—</span>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card">
        <h2>Processing history</h2>
        <ol className="timeline">
          {d.events.map((e, i) => (
            <li key={i}>
              <span className="muted small">{fmtTime(e.at)}</span>{" "}
              <b>{e.event === "status_change" ? String(e.detail?.status ?? "") : e.event.replace(/_/g, " ")}</b>
              {e.by && <span className="muted small"> by {e.by}</span>}
              {e.detail && <EventDetail detail={e.detail} />}
            </li>
          ))}
        </ol>
      </section>
    </>
  );
}

function EventDetail({ detail }: { detail: Record<string, unknown> }) {
  const skip = new Set(["status"]);
  const parts = Object.entries(detail)
    .filter(([k, v]) => !skip.has(k) && v !== null && v !== undefined && typeof v !== "object")
    .map(([k, v]) => `${k.replace(/_/g, " ")}: ${k === "ms" ? fmtMs(Number(v)) : String(v)}`);
  return parts.length ? <span className="muted small"> — {parts.join(" · ")}</span> : null;
}

function Fact({ label, value }: { label: string; value: React.ReactNode }) {
  return <div className="fact"><div className="fact-label">{label}</div><div className="fact-value">{value}</div></div>;
}
