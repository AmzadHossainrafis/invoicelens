import type { DocStatus, Issue } from "@/lib/api";

const STATUS: Record<DocStatus, { label: string; tone: string }> = {
  queued: { label: "Queued", tone: "neutral" },
  processing: { label: "Reading", tone: "busy" },
  extracting_fields: { label: "Extracting", tone: "busy" },
  completed: { label: "Completed", tone: "ok" },
  needs_review: { label: "Needs review", tone: "warn" },
  not_invoice: { label: "Not an invoice", tone: "neutral" },
  failed: { label: "Failed", tone: "bad" },
};

export function StatusBadge({ status }: { status: DocStatus }) {
  const s = STATUS[status] ?? { label: status, tone: "neutral" };
  return (
    <span className={`badge badge-${s.tone}`}>
      {s.tone === "busy" && <span className="spinner" aria-hidden />}
      {s.label}
    </span>
  );
}

export function ReviewBadge({ needsReview, approved, corrected }: {
  needsReview: boolean; approved: boolean; corrected?: boolean;
}) {
  return (
    <span className="badge-row">
      {needsReview ? <span className="badge badge-warn">Needs review</span>
        : approved ? <span className="badge badge-ok">Approved</span>
          : <span className="badge badge-ok">Valid</span>}
      {corrected && <span className="badge badge-neutral">Corrected</span>}
    </span>
  );
}

export function SeverityIcon({ severity }: { severity: Issue["severity"] }) {
  const map = { error: ["✕", "Error"], warning: ["!", "Warning"], info: ["✓", "Info"] } as const;
  const [glyph, label] = map[severity];
  return <span className={`sev sev-${severity}`} role="img" aria-label={label}>{glyph}</span>;
}

/** Confidence 0..1 as a small meter; colour bands at 70% / 90%. */
export function Confidence({ value }: { value: number | undefined }) {
  if (value === undefined) return null;
  const tone = value >= 0.9 ? "ok" : value >= 0.7 ? "warn" : "bad";
  return (
    <span className={`conf conf-${tone}`} title={`AI confidence ${Math.round(value * 100)}%`}>
      <span className="conf-bar"><span style={{ width: `${Math.round(value * 100)}%` }} /></span>
      {Math.round(value * 100)}%
    </span>
  );
}

/** Renders «highlighted» snippets from Postgres without using innerHTML. */
export function Snippet({ text }: { text: string }) {
  const parts = text.split(/(«[^»]*»)/g);
  return (
    <span className="snippet">
      {parts.map((p, i) =>
        p.startsWith("«") ? <mark key={i}>{p.slice(1, -1)}</mark> : <span key={i}>{p}</span>)}
    </span>
  );
}

export function ErrorBox({ message }: { message: string | null }) {
  if (!message) return null;
  return <div className="alert alert-bad" role="alert">{message}</div>;
}

export function Empty({ children }: { children: React.ReactNode }) {
  return <div className="empty">{children}</div>;
}
