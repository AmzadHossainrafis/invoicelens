"use client";
import { useState } from "react";
import type { DocDetail } from "@/lib/api";
import { useApi } from "@/lib/hooks";

export default function DocPreview({ documentId, filename, fileType, pageStart, pageEnd, invoiceNumber }: {
  documentId: string; filename: string; fileType: string;
  pageStart: number | null; pageEnd: number | null; invoiceNumber: string | null;
}) {
  const [tab, setTab] = useState<"original" | "text">("original");
  const fileUrl = `/api/documents/${documentId}/file`;
  const isSheet = ["xlsx", "xls", "csv"].includes(fileType);
  const canRender = fileType === "pdf" || fileType === "image";

  return (
    <div className="preview card">
      <div className="toolbar">
        <div className="segmented" role="tablist" aria-label="Preview mode">
          <button role="tab" aria-selected={tab === "original"} className={tab === "original" ? "active" : ""}
            onClick={() => setTab("original")}>{isSheet ? "Sheet" : "Original"}</button>
          <button role="tab" aria-selected={tab === "text"} className={tab === "text" ? "active" : ""}
            onClick={() => setTab("text")}>Extracted text</button>
        </div>
        <span className="muted small">
          {isSheet ? `Sheet ${pageStart}` : pageStart === pageEnd ? `Page ${pageStart}` : `Pages ${pageStart}–${pageEnd}`}
        </span>
        <div className="spacer" />
        <a href={fileUrl} target="_blank" rel="noopener" className="small">Open in new tab ↗</a>
      </div>

      {tab === "text" || (!canRender && !isSheet) ? (
        <>
          {!canRender && !isSheet && tab === "original" && (
            <div className="alert alert-warn small">Browsers can&apos;t display this format; showing the extracted text.</div>
          )}
          <ExtractedText documentId={documentId} from={pageStart ?? 1} to={pageEnd ?? pageStart ?? 1} />
        </>
      ) : isSheet ? (
        <SheetView documentId={documentId} sheet={pageStart ?? 1} highlight={invoiceNumber} />
      ) : (
        <PageImages documentId={documentId} filename={filename}
          from={pageStart ?? 1} to={pageEnd ?? pageStart ?? 1} />
      )}
    </div>
  );
}

/** Pages rendered to PNG by the backend: works in every browser, for PDF and TIFF alike. */
function PageImages({ documentId, filename, from, to }: { documentId: string; filename: string; from: number; to: number }) {
  const pages = Array.from({ length: Math.min(to - from + 1, 10) }, (_, i) => from + i);
  return (
    <div className="page-images">
      {pages.map((n) => (
        <figure key={n}>
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img className="preview-img" loading="lazy" alt={`${filename}, page ${n}`}
            src={`/api/documents/${documentId}/pages/${n}/image?width=1100`} />
          {pages.length > 1 && <figcaption className="muted small">Page {n}</figcaption>}
        </figure>
      ))}
    </div>
  );
}

function ExtractedText({ documentId, from, to }: { documentId: string; from: number; to: number }) {
  const { data, error } = useApi<DocDetail>(`/documents/${documentId}?include_text=true`);
  if (error) return <div className="alert alert-bad">{error}</div>;
  if (!data) return <p className="muted">Loading…</p>;
  const pages = data.pages.filter((p) => p.page_no >= from && p.page_no <= to);
  return (
    <div className="extracted">
      {pages.map((p) => (
        <div key={p.page_no}>
          <div className="muted small">
            Page {p.page_no} · {p.method === "ocr" ? `OCR (confidence ${Math.round((p.ocr_confidence ?? 0) * 100)}%)` : p.method}
          </div>
          <pre>{p.text || "(no text)"}</pre>
        </div>
      ))}
    </div>
  );
}

// Excel dates arrive as ISO timestamps at midnight ("2024-06-23T00:00:00.000"): show the date only
const MIDNIGHT = /^(\d{4}-\d{2}-\d{2})T00:00:00(\.000)?Z?$/;
function cellText(v: unknown): string {
  if (v === null || v === undefined) return "";
  const s = String(v);
  return MIDNIGHT.exec(s)?.[1] ?? s;
}

function SheetView({ documentId, sheet, highlight }: { documentId: string; sheet: number; highlight: string | null }) {
  const { data, error } = useApi<DocDetail>(`/documents/${documentId}?include_text=true`);
  if (error) return <div className="alert alert-bad">{error}</div>;
  if (!data) return <p className="muted">Loading…</p>;
  const page = data.pages.find((p) => p.page_no === sheet);
  const table = page?.tables?.[0];
  if (!table) return <p className="muted">No table data.</p>;
  const rows = table.rows.slice(0, 500);
  const isHit = (r: Record<string, unknown>) =>
    highlight !== null && Object.values(r).some((v) => String(v ?? "").trim() === highlight);
  return (
    <div className="sheet-wrap">
      <div className="muted small">
        {page?.label ? <>Sheet “{page.label}” · </> : null}{table.rows.length} rows{table.rows.length > 500 && " (first 500 shown)"}
      </div>
      <table className="table sheet">
        <thead><tr>{table.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className={isHit(r) ? "hit" : ""}>
              {table.columns.map((c) => <td key={c}>{cellText(r[c])}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
