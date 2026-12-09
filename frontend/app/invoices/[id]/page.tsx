"use client";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import DocPreview from "@/components/DocPreview";
import { Confidence, ErrorBox, ReviewBadge, SeverityIcon } from "@/components/ui";
import { api, FIELD_LABELS, fmtMoney, fmtTime, InvoiceDetail, Issue } from "@/lib/api";
import { useApi } from "@/lib/hooks";

const TEXT_FIELDS = ["invoice_number", "invoice_date", "supplier_name", "customer_name", "currency"] as const;
const NUM_FIELDS = ["subtotal", "tax", "total"] as const;
type Field = (typeof TEXT_FIELDS)[number] | (typeof NUM_FIELDS)[number];
type ItemRow = { description: string; quantity: string; unit_price: string; amount: string };

const str = (v: unknown) => (v === null || v === undefined ? "" : String(v));
const toNum = (s: string): number | null => {
  const t = s.replace(/,/g, "").trim();
  if (!t) return null;
  const n = Number(t);
  return Number.isFinite(n) ? n : NaN;
};
// same rule as the backend: absolute rounding tolerance, a couple of cents per summed term
const close = (a: number, b: number, terms = 1) => Math.abs(a - b) <= 0.02 * Math.max(1, terms) + 1e-9;

function formFrom(inv: InvoiceDetail) {
  const fields = Object.fromEntries([...TEXT_FIELDS, ...NUM_FIELDS].map((f) => [f, str(inv[f])])) as Record<Field, string>;
  const items: ItemRow[] = inv.line_items.map((li) => ({
    description: str(li.description), quantity: str(li.quantity),
    unit_price: str(li.unit_price), amount: str(li.amount),
  }));
  return { fields, items };
}

export default function InvoiceReviewPage() {
  const { id } = useParams<{ id: string }>();
  const inv = useApi<InvoiceDetail>(`/invoices/${id}`);
  const [form, setForm] = useState<ReturnType<typeof formFrom> | null>(null);
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [flash, setFlash] = useState<string | null>(null);

  useEffect(() => { if (inv.data) setForm(formFrom(inv.data)); }, [inv.data]);

  const original = useMemo(() => (inv.data ? formFrom(inv.data) : null), [inv.data]);
  const changedFields = useMemo(() => {
    if (!form || !original) return [] as Field[];
    return ([...TEXT_FIELDS, ...NUM_FIELDS] as Field[]).filter((f) => form.fields[f].trim() !== original.fields[f].trim());
  }, [form, original]);
  const itemsChanged = !!form && !!original && JSON.stringify(form.items) !== JSON.stringify(original.items);
  const dirty = changedFields.length > 0 || itemsChanged;

  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  if (inv.error && !inv.data) return <ErrorBox message={inv.error} />;
  if (!inv.data || !form) return <p className="muted">Loading…</p>;
  const d = inv.data;

  const issuesFor = (field: string) =>
    d.issues.filter((i) => i.field === field && i.severity !== "info" && !i.related_invoice_id);
  const setField = (f: Field, v: string) => setForm({ ...form, fields: { ...form.fields, [f]: v } });
  const setItem = (i: number, k: keyof ItemRow, v: string) =>
    setForm({ ...form, items: form.items.map((it, j) => (j === i ? { ...it, [k]: v } : it)) });

  // live arithmetic check on the values currently in the form
  const sub = toNum(form.fields.subtotal), tax = toNum(form.fields.tax), total = toNum(form.fields.total);
  const amounts = form.items.map((it) => toNum(it.amount));
  const itemsSum = amounts.length && amounts.every((a) => a !== null && !Number.isNaN(a))
    ? (amounts as number[]).reduce((s, a) => s + a, 0) : null;
  const checks: { label: string; ok: boolean; detail: string }[] = [];
  if (itemsSum !== null && sub !== null && !Number.isNaN(sub))
    checks.push({ label: "Line items = subtotal", ok: close(itemsSum, sub, amounts.length), detail: `${fmtMoney(itemsSum)} vs ${fmtMoney(sub)}` });
  if ([sub, tax, total].every((v) => v !== null && !Number.isNaN(v)))
    checks.push({ label: "Subtotal + tax = total", ok: close(sub! + tax!, total!), detail: `${fmtMoney(sub! + tax!)} vs ${fmtMoney(total)}` });

  async function patch(body: Record<string, unknown>, success: string) {
    setSaving(true);
    setError(null);
    try {
      const out = await api<InvoiceDetail>(`/invoices/${id}`, {
        method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      await inv.reload();
      setNote("");
      setFlash(success + (out.needs_review ? " — some issues still need attention." : " — invoice is valid."));
      setTimeout(() => setFlash(null), 6000);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  function save() {
    const body: Record<string, unknown> = {};
    for (const f of changedFields) {
      const raw = form!.fields[f].trim();
      if ((NUM_FIELDS as readonly string[]).includes(f)) {
        const n = toNum(raw);
        if (Number.isNaN(n)) return setError(`${FIELD_LABELS[f]} must be a number`);
        body[f] = n;
      } else {
        body[f] = raw || null;
      }
    }
    if (itemsChanged) {
      const items = [];
      for (const [i, it] of form!.items.entries()) {
        const row = { description: it.description.trim() || null, quantity: toNum(it.quantity),
          unit_price: toNum(it.unit_price), amount: toNum(it.amount) };
        if ([row.quantity, row.unit_price, row.amount].some((v) => Number.isNaN(v)))
          return setError(`Line ${i + 1}: quantity, unit price and amount must be numbers`);
        items.push(row);
      }
      body.line_items = items;
    }
    if (note.trim()) body.note = note.trim();
    patch(body, "Corrections saved");
  }

  const errors = d.issues.filter((i) => i.severity === "error");
  const warnings = d.issues.filter((i) => i.severity === "warning");
  const infos = d.issues.filter((i) => i.severity === "info");

  return (
    <>
      <div className="crumbs">
        <Link href="/invoices">Invoices</Link> / <Link href={`/documents/${d.document_id}`}>{d.filename}</Link> / {d.invoice_number ?? "invoice"}
      </div>
      <div className="page-head">
        <h1>{d.invoice_number ?? <i className="muted">No invoice number</i>}</h1>
        <ReviewBadge needsReview={d.needs_review} approved={d.approved} corrected={d.corrected} />
        <span className="muted small">{d.source === "spreadsheet" ? "From spreadsheet" : d.source === "vision" ? "AI-read from image" : "AI-extracted"}</span>
      </div>

      <div className="review">
        <DocPreview documentId={d.document_id} filename={d.filename} fileType={d.file_type}
          pageStart={d.page_start} pageEnd={d.page_end} invoiceNumber={d.invoice_number} />

        {/* read-only for viewers, and for members on documents someone else uploaded */}
        <fieldset className="review-side plain" disabled={!d.can_edit}>
          {(errors.length > 0 || warnings.length > 0 || infos.length > 0) && (
            <section className="card">
              <h2>Validation</h2>
              <ul className="issues">
                {[...errors, ...warnings, ...infos].map((i, k) => <IssueRow key={k} issue={i} />)}
              </ul>
            </section>
          )}

          <section className="card">
            <h2>Extracted fields</h2>
            <div className="fields">
              {([...TEXT_FIELDS.slice(0, 4), ...NUM_FIELDS, "currency"] as Field[]).map((f) => {
                const fieldIssues = issuesFor(f);
                const changed = changedFields.includes(f);
                return (
                  <label key={f} className={`field${fieldIssues.some((i) => i.severity === "error") ? " has-error" : fieldIssues.length ? " has-warning" : ""}${changed ? " changed" : ""}`}>
                    <span className="field-label">
                      {FIELD_LABELS[f]}
                      <Confidence value={d.confidence?.[f]} />
                    </span>
                    <input className="input" value={form.fields[f]} onChange={(e) => setField(f, e.target.value)}
                      aria-label={FIELD_LABELS[f]}
                      placeholder={f === "invoice_date" ? "YYYY-MM-DD" : f === "currency" ? "USD" : "not found"}
                      inputMode={(NUM_FIELDS as readonly string[]).includes(f) ? "decimal" : undefined}
                      aria-invalid={fieldIssues.some((i) => i.severity === "error")} />
                    {fieldIssues.map((i, k) => (
                      <span key={k} className={`field-msg text-${i.severity === "error" ? "bad" : "warn"}`}>{i.message}</span>
                    ))}
                  </label>
                );
              })}
            </div>
          </section>

          <section className="card">
            <div className="toolbar">
              <h2>Line items ({form.items.length})</h2>
              <div className="spacer" />
              <button className="btn btn-sm" onClick={() => setForm({ ...form, items: [...form.items,
                { description: "", quantity: "", unit_price: "", amount: "" }] })}>+ Add line</button>
            </div>
            {form.items.length === 0 ? <p className="muted small">No line items.</p> : (
              <div className="table-wrap">
                <table className="table items">
                  <thead><tr><th>#</th><th>Description</th><th className="num">Qty</th><th className="num">Unit price</th><th className="num">Amount</th><th /></tr></thead>
                  <tbody>
                    {form.items.map((it, i) => {
                      const rowIssue = d.issues.find((x) => x.field === `line_items[${i + 1}]`);
                      return (
                        <tr key={i} className={rowIssue ? "row-error" : ""} title={rowIssue?.message}>
                          <td className="muted">{i + 1}</td>
                          <td><input className="input" value={it.description} aria-label={`Line ${i + 1} description`} onChange={(e) => setItem(i, "description", e.target.value)} /></td>
                          <td><input className="input num" value={it.quantity} aria-label={`Line ${i + 1} quantity`} onChange={(e) => setItem(i, "quantity", e.target.value)} /></td>
                          <td><input className="input num" value={it.unit_price} aria-label={`Line ${i + 1} unit price`} onChange={(e) => setItem(i, "unit_price", e.target.value)} /></td>
                          <td><input className="input num" value={it.amount} aria-label={`Line ${i + 1} amount`} onChange={(e) => setItem(i, "amount", e.target.value)} /></td>
                          <td><button className="btn-icon" aria-label={`Remove line ${i + 1}`}
                            onClick={() => setForm({ ...form, items: form.items.filter((_, j) => j !== i) })}>✕</button></td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
            {checks.length > 0 && (
              <ul className="checks">
                {checks.map((c) => (
                  <li key={c.label} className={c.ok ? "text-ok" : "text-bad"}>
                    {c.ok ? "✓" : "✕"} {c.label} <span className="muted">({c.detail})</span>
                  </li>
                ))}
              </ul>
            )}
          </section>

          {!d.can_edit ? (
            <div className="alert alert-warn">
              View only: the person who uploaded this document, or a workspace admin, can correct it.
            </div>
          ) : (
          <section className="card actions">
            <ErrorBox message={error} />
            {flash && <div className="alert alert-ok" role="status">{flash}</div>}
            <input className="input" placeholder="Note for the audit trail (optional)" value={note}
              onChange={(e) => setNote(e.target.value)} maxLength={1000} aria-label="Note" />
            <div className="btn-row">
              <button className="btn btn-primary" disabled={!dirty || saving} onClick={save}>
                {saving ? "Saving…" : dirty ? `Save ${changedFields.length + (itemsChanged ? 1 : 0)} change(s)` : "No changes"}
              </button>
              {dirty && <button className="btn" onClick={() => setForm(original)} disabled={saving}>Discard</button>}
              <div className="spacer" />
              {d.approved ? (
                <button className="btn" disabled={saving || dirty}
                  onClick={() => patch({ approved: false, ...(note.trim() && { note: note.trim() }) }, "Approval revoked")}>
                  Revoke approval
                </button>
              ) : d.needs_review ? (
                <button className="btn btn-warn" disabled={saving || dirty}
                  title="Accept this invoice even though validation issues remain"
                  onClick={() => patch({ approved: true, ...(note.trim() && { note: note.trim() }) }, "Approved")}>
                  Approve anyway
                </button>
              ) : null}
            </div>
          </section>
          )}

          {d.history.length > 0 && (
            <section className="card">
              <h2>Audit trail</h2>
              <ol className="timeline">
                {[...d.history].reverse().map((h, i) => (
                  <li key={i}>
                    <span className="muted small">{fmtTime(h.at)}</span>{" "}
                    {h.event === "approval" ? (
                      <b>{h.detail?.approved ? "Approved" : "Approval revoked"}</b>
                    ) : (
                      <>
                        <b>Corrected</b>{" "}
                        {Object.entries((h.detail?.changes ?? {}) as Record<string, [unknown, unknown]>).map(([f, [a, b]]) => (
                          <span key={f} className="change">
                            {FIELD_LABELS[f] ?? f}: <s>{str(a) || "empty"}</s> → <b>{str(b) || "empty"}</b>
                          </span>
                        ))}
                      </>
                    )}
                    {h.by && <span className="muted small"> by {h.by}</span>}
                    {typeof h.detail?.note === "string" && h.detail.note && <div className="muted small">“{h.detail.note}”</div>}
                  </li>
                ))}
              </ol>
            </section>
          )}
        </fieldset>
      </div>
    </>
  );
}

function IssueRow({ issue }: { issue: Issue }) {
  return (
    <li className={`issue issue-${issue.severity}`}>
      <SeverityIcon severity={issue.severity} />
      <div>
        <div>{issue.message}</div>
        <div className="muted small">
          {issue.code}
          {issue.related_invoice_id && <> · <Link href={`/invoices/${issue.related_invoice_id}`}>open related invoice →</Link></>}
        </div>
      </div>
    </li>
  );
}
