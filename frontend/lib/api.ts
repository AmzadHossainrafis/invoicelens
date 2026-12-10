export type DocStatus =
  | "queued" | "processing" | "extracting_fields" | "completed" | "needs_review" | "not_invoice" | "failed";

export const BUSY: DocStatus[] = ["queued", "processing", "extracting_fields"];

export interface DocSummary {
  id: string;
  filename: string;
  file_type: string;
  status: DocStatus;
  error: string | null;
  /** what the invoice check took it for, e.g. "invoice" or "purchase_order" */
  document_type?: string | null;
  page_count: number | null;
  attempts: number;
  processing_ms: number | null;
  size_bytes: number;
  created_at: string;
  updated_at: string;
  uploaded_by?: string | null;
  invoice_count?: number;
}

export interface LineItem {
  description: string | null;
  quantity: number | null;
  unit_price: number | null;
  amount: number | null;
}

export interface Issue {
  code: string;
  field: string | null;
  severity: "error" | "warning" | "info";
  message: string;
  related_invoice_id: string | null;
}

export interface InvoiceBrief {
  id: string;
  document_id: string;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  total: number | null;
  currency: string | null;
  needs_review: boolean;
  approved: boolean;
  corrected: boolean;
  filename?: string;
  issue_count?: number;
}

export interface Invoice extends InvoiceBrief {
  page_start: number | null;
  page_end: number | null;
  subtotal: number | null;
  tax: number | null;
  confidence: Record<string, number> | null;
  source: "llm" | "spreadsheet" | "vision";
  line_items: LineItem[];
  issues: Issue[];
}

export interface HistoryEvent {
  event: string;
  detail: Record<string, unknown> | null;
  at: string;
  /** the person who did it; absent for the system's own steps */
  by?: string;
}

export interface InvoiceDetail extends Invoice {
  filename: string;
  file_type: string;
  can_edit: boolean;
  history: HistoryEvent[];
}

export interface Page {
  page_no: number;
  label: string | null;
  method: "text" | "ocr" | "table" | "error";
  ocr_confidence: number | null;
  /** Image-quality grade of a scanned page or photo (OpenCV guardrail). */
  quality?: { grade: "good" | "poor" | "unusable" | "blank"; problems: string[] } | null;
  text?: string;
  tables?: { columns: string[]; rows: Record<string, unknown>[] }[] | null;
}

export interface DocDetail extends DocSummary {
  can_edit: boolean;
  pages: Page[];
  invoices: Invoice[];
  events: HistoryEvent[];
}

export interface Stats {
  /** failed documents that reprocess-failed would re-run for this user (a member: their own) */
  failed_you_can_retry: number;
  documents: number;
  documents_by_status: Record<string, number>;
  invoices: number;
  invoices_needing_review: number;
  issues_by_code: Record<string, number>;
  avg_processing_ms: number | null;
}

export interface SearchHit {
  type: "invoice" | "page";
  document_id: string;
  filename: string;
  page_no: number | null;
  label?: string | null;
  score: number;
  snippet: string;
  invoice?: InvoiceBrief;
  other_matching_pages?: number;
}

export type Role = "owner" | "admin" | "member" | "viewer";

export interface Me {
  user: { id: string; email: string; name: string | null };
  workspace: { id: string; name: string } | null;
  role: Role;
  workspaces: { id: string; name: string; role: Role }[];
}

export interface Member {
  id: string;
  email: string;
  name: string | null;
  role: Role;
  joined_at: string;
}

export const canUpload = (role?: Role | null) => role === "owner" || role === "admin" || role === "member";
export const isAdmin = (role?: Role | null) => role === "owner" || role === "admin";

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

function errorMessage(body: unknown, status: number): string {
  const detail = (body as { detail?: unknown })?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail.map((d: { loc?: string[]; msg?: string }) =>
      `${(d.loc ?? []).slice(1).join(".")}: ${d.msg}`).join("; ");
  }
  return `Request failed (${status})`;
}

/** Not signed in (or the session ended): go to the sign-in page, then come back here. */
export function toLogin() {
  if (typeof window === "undefined" || window.location.pathname.startsWith("/login")) return;
  const back = window.location.pathname + window.location.search;
  window.location.assign(`/login?next=${encodeURIComponent(back)}`);
}

export async function api<T>(path: string, init?: RequestInit & { noRedirect?: boolean }): Promise<T> {
  const res = await fetch(`/api${path}`, { cache: "no-store", ...init });
  const body = res.headers.get("content-type")?.includes("json") ? await res.json() : null;
  if (res.status === 401 && !init?.noRedirect && !path.startsWith("/auth/")) toLogin();
  if (!res.ok) throw new ApiError(res.status, errorMessage(body, res.status));
  return body as T;
}

export function qs(params: Record<string, string | number | boolean | null | undefined>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") p.set(k, String(v));
  }
  const s = p.toString();
  return s ? `?${s}` : "";
}

/** Upload with progress (fetch can't report upload progress, XHR can). */
export function uploadFiles(
  files: File[],
  onProgress: (fraction: number) => void,
): Promise<{ documents: (DocSummary & { error?: string; duplicate_file_of?: string | null; warnings?: string[] })[] }> {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    files.forEach((f) => form.append("files", f, f.name));
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/documents");
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      let body: unknown = null;
      try { body = JSON.parse(xhr.responseText); } catch { /* not json */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(body as never);
      else {
        if (xhr.status === 401) toLogin();
        reject(new ApiError(xhr.status, errorMessage(body, xhr.status)));
      }
    };
    xhr.onerror = () => reject(new ApiError(0, "Network error during upload"));
    xhr.send(form);
  });
}

// ---------- formatting ----------

export const fmtMoney = (v: number | null | undefined, currency?: string | null) =>
  v === null || v === undefined
    ? "—"
    : `${v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}${currency ? ` ${currency}` : ""}`;

export const fmtBytes = (n: number) =>
  n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(0)} KB` : `${(n / 1048576).toFixed(1)} MB`;

export const fmtMs = (ms: number | null) =>
  ms === null ? "—" : ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;

export const fmtTime = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

export const FIELD_LABELS: Record<string, string> = {
  invoice_number: "Invoice number",
  invoice_date: "Invoice date",
  supplier_name: "Supplier",
  customer_name: "Customer",
  subtotal: "Subtotal",
  tax: "Tax",
  total: "Total",
  currency: "Currency",
};
