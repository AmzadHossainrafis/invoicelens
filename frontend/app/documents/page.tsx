"use client";
import Link from "next/link";
import { useState } from "react";
import { useSession } from "@/components/Session";
import UploadZone from "@/components/UploadZone";
import { Empty, ErrorBox, StatusBadge } from "@/components/ui";
import { api, BUSY, canUpload, DocSummary, fmtBytes, fmtMs, fmtTime, qs, Stats } from "@/lib/api";
import { useApi } from "@/lib/hooks";

const FILTERS = [
  { value: "", label: "All" },
  { value: "needs_review", label: "Needs review" },
  { value: "completed", label: "Completed" },
  { value: "not_invoice", label: "Not an invoice" },
  { value: "failed", label: "Failed" },
];

export default function DocumentsPage() {
  const [status, setStatus] = useState("");
  const [q, setQ] = useState("");
  const docs = useApi<{ total: number; documents: DocSummary[] }>(
    `/documents${qs({ status, q, limit: 100 })}`,
    // live progress: refresh every 3 s (paused while the tab is hidden)
    { intervalMs: 3000, poll: () => true },
  );
  const stats = useApi<Stats>("/stats", { intervalMs: 5000, poll: () => true });
  const [retrying, setRetrying] = useState(false);
  const { me } = useSession();
  const uploader = canUpload(me?.role);

  const busy = docs.data?.documents.filter((d) => BUSY.includes(d.status)).length ?? 0;
  const failed = stats.data?.documents_by_status.failed ?? 0;
  const retryable = stats.data?.failed_you_can_retry ?? 0;

  async function retryFailed() {
    setRetrying(true);
    try {
      await api("/documents/reprocess-failed", { method: "POST" });
      docs.reload();
      stats.reload();
    } finally {
      setRetrying(false);
    }
  }

  return (
    <>
      <h1>Documents</h1>

      {stats.data && (
        <div className="stats">
          <Stat label="Documents" value={stats.data.documents} />
          <Stat label="Invoices extracted" value={stats.data.invoices} />
          <Stat label="Need review" value={stats.data.invoices_needing_review} tone="warn" href="/invoices?needs_review=true" />
          <Stat label="Failed" value={failed} tone={failed ? "bad" : undefined} />
          <Stat label="Avg. processing" value={fmtMs(stats.data.avg_processing_ms)} />
        </div>
      )}

      {uploader ? (
        <UploadZone onUploaded={() => { docs.reload(); stats.reload(); }} />
      ) : me && (
        <div className="alert alert-warn">You are a viewer in this workspace: you can look at everything, but not upload.</div>
      )}

      <section className="card">
        <div className="toolbar">
          <div className="segmented" role="tablist" aria-label="Filter by status">
            {FILTERS.map((f) => (
              <button key={f.value} role="tab" aria-selected={status === f.value}
                className={status === f.value ? "active" : ""} onClick={() => setStatus(f.value)}>
                {f.label}
              </button>
            ))}
          </div>
          <input className="input" type="search" placeholder="Filter by file name…" value={q}
            onChange={(e) => setQ(e.target.value)} aria-label="Filter by file name" />
          <div className="spacer" />
          {busy > 0 && <span className="muted"><span className="spinner" aria-hidden /> {busy} processing</span>}
          {retryable > 0 && uploader && (
            <button className="btn" onClick={retryFailed} disabled={retrying}>
              {retrying ? "Retrying…" : `Retry ${retryable} failed`}
            </button>
          )}
        </div>

        <ErrorBox message={docs.error} />
        {docs.data && docs.data.documents.length === 0 ? (
          <Empty>No documents yet. Upload some invoices above.</Empty>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>File</th><th>Status</th><th className="num">Pages</th><th className="num">Invoices</th>
                  <th className="num">Time</th><th>Uploaded</th>
                </tr>
              </thead>
              <tbody>
                {docs.data?.documents.map((d) => (
                  <tr key={d.id}>
                    <td>
                      <Link href={`/documents/${d.id}`} className="file-link">
                        <span className={`ftype ftype-${d.file_type}`}>{d.file_type}</span>{d.filename}
                      </Link>
                      <div className="muted small">{fmtBytes(d.size_bytes)}</div>
                      {d.error && <div className={`small ${d.status === "not_invoice" ? "text-warn" : "text-bad"}`}>{d.error}</div>}
                    </td>
                    <td><StatusBadge status={d.status} /></td>
                    <td className="num">{d.page_count ?? "—"}</td>
                    <td className="num">{d.invoice_count ?? 0}</td>
                    <td className="num">{fmtMs(d.processing_ms)}</td>
                    <td className="muted small">{fmtTime(d.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}

function Stat({ label, value, tone, href }: { label: string; value: number | string; tone?: string; href?: string }) {
  const body = (
    <>
      <div className={`stat-value${tone ? ` text-${tone}` : ""}`}>{value}</div>
      <div className="stat-label">{label}</div>
    </>
  );
  return href ? <Link href={href} className="stat stat-link">{body}</Link> : <div className="stat">{body}</div>;
}
