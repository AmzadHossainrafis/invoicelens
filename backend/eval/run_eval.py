"""Run the labeled dataset through the live system and measure it.

  docker compose exec api python eval/run_eval.py     # writes eval/results/{results.json,report.md}

Each run signs up a throwaway account, so it runs in a new, empty workspace: duplicate and
cross-document checks only ever compare within it, whatever else the database holds.
EVAL_RESCORE=1 needs E2E_EMAIL and E2E_PASSWORD: the account of the run being re-scored.

Everything is measured, nothing is estimated:
- field accuracy per field (correct / wrong / missed / hallucinated), line items
- invoice detection precision & recall
- validation: planted errors caught, false review flags on clean invoices,
  duplicates and PDF<->Excel cross-verification
- processing time per document and page, success and failure rates
"""
import json
import os
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from signin import sign_in  # noqa: E402

API = os.environ.get("E2E_API", "http://localhost:8000")
KEY = {"X-API-Key": os.environ.get("API_KEY", "change-me")}
HERE = Path(__file__).parent
# EVAL_DATASET / EVAL_OUT: evaluate another generated set (e.g. the held-out one)
DATASET = Path(os.environ.get("EVAL_DATASET", HERE / "dataset"))
OUT = Path(os.environ.get("EVAL_OUT", HERE / "results"))
FIELDS = ["invoice_number", "invoice_date", "supplier_name", "customer_name",
          "subtotal", "tax", "total", "currency"]
AMOUNTS = {"subtotal", "tax", "total"}
STOP = {"ltd", "limited", "inc", "llc", "co", "gmbh", "plc", "the"}


# ---------------------------------------------------------------- comparison

def norm_id(s):
    return re.sub(r"[^0-9a-z]", "", str(s).lower()) if s is not None else None


def norm_name(s):
    if s is None:
        return None
    words = [w for w in re.findall(r"[a-z0-9]+", s.lower().replace("&", " and ")) if w not in STOP]
    return " ".join(words)


def same(field, gt, pred) -> bool:
    if field in AMOUNTS:
        return abs(float(gt) - float(pred)) <= 0.011
    if field == "invoice_number":
        return norm_id(gt) == norm_id(pred)
    if field in ("supplier_name", "customer_name"):
        return norm_name(gt) == norm_name(pred)
    return str(gt).strip().upper() == str(pred).strip().upper()


def outcome(field, gt, pred) -> str:
    if gt is None and pred is None:
        return "correct_null"
    if gt is None:
        return "hallucinated"
    if pred is None:
        return "missed"
    return "correct" if same(field, gt, pred) else "wrong"


def match_invoices(gts, preds):
    """Pair ground-truth and predicted invoices: by invoice number, then by start page."""
    pairs, left = [], list(preds)
    for g in gts:
        hit = next((p for p in left if norm_id(p["invoice_number"]) == norm_id(g["invoice_number"])), None)
        hit = hit or next((p for p in left if p["page_start"] == g["page"]), None)
        if hit:
            left.remove(hit)
        pairs.append((g, hit))
    return pairs, left


def items_match(gt_items, pred_items):
    """(all line items exactly right, line-level amount recall)."""
    if not gt_items:
        return None, None
    pred_amounts = Counter(round(float(i["amount"]), 2) for i in pred_items if i.get("amount") is not None)
    found = 0
    for it in gt_items:
        a = round(float(it["amount"]), 2)
        if pred_amounts[a] > 0:
            pred_amounts[a] -= 1
            found += 1
    exact = len(gt_items) == len(pred_items) and found == len(gt_items) and all(
        any(abs(float(g["quantity"]) - float(p.get("quantity") or -1)) < 1e-6 and
            abs(float(g["unit_price"]) - float(p.get("unit_price") or -1)) < 0.011 for p in pred_items)
        for g in gt_items)
    return exact, found / len(gt_items)


# ---------------------------------------------------------------- run

def upload_all(c, docs):
    t0 = time.time()
    ids, rejected = {}, {}
    for d in docs:
        path = DATASET / d["file"]
        r = c.post(f"{API}/documents", files=[("files", (d["file"], path.read_bytes()))], headers=KEY)
        r.raise_for_status()
        res = r.json()["documents"][0]
        if "id" in res:
            ids[d["file"]] = res["id"]
        else:
            rejected[d["file"]] = res.get("error")
    return ids, rejected, t0


def wait_all(c, ids, timeout=3600):
    end = time.time() + timeout
    while time.time() < end:
        docs = c.get(f"{API}/documents", params={"limit": 200}, headers=KEY).json()["documents"]
        busy = [d for d in docs if d["id"] in ids.values() and d["status"] in ("queued", "processing", "extracting_fields")]
        print(f"  {len(ids) - len(busy)}/{len(ids)} done", end="\r", flush=True)
        if not busy:
            print()
            return
        time.sleep(3)
    raise TimeoutError("evaluation did not finish")


def main():
    labels = json.loads((DATASET / "labels.json").read_text())["documents"]
    if os.environ.get("EVAL_RESCORE") and not (os.environ.get("E2E_EMAIL") and os.environ.get("E2E_PASSWORD")):
        raise SystemExit("EVAL_RESCORE needs E2E_EMAIL and E2E_PASSWORD: the account whose workspace holds "
                         "the run to re-score (a new account would have no documents, and the report would "
                         "be overwritten with zeros)")
    c = httpx.Client(timeout=120)
    KEY.update(sign_in(c, API, KEY))
    if os.environ.get("EVAL_RESCORE"):
        # re-score the documents already processed in the DB (e.g. after a metric change),
        # without calling Gemini again; timing and upload rejections come from the last run
        prev = json.loads((OUT / "results.json").read_text())
        docs = c.get(f"{API}/documents", params={"limit": 200}, headers=KEY).json()["documents"]
        ids = {d["filename"]: d["id"] for d in docs}
        rejected = {x["file"]: x["error"] for x in prev["per_document"] if x["status"] == "rejected_at_upload"}
        wall = prev["timing"]["wall_clock_s"]
        print(f"Re-scoring {len(ids)} processed documents")
    else:
        existing = c.get(f"{API}/stats", headers=KEY).json()["documents"]
        if existing:
            print(f"WARNING: this workspace already holds {existing} documents; duplicate/cross-check "
                  f"results may be affected. Use a new account (leave E2E_EMAIL unset) for clean numbers.")
        print(f"Uploading {len(labels)} documents...")
        ids, rejected, t0 = upload_all(c, labels)
        wait_all(c, ids)
        wall = time.time() - t0
    full = {f: c.get(f"{API}/documents/{i}", headers=KEY).json() for f, i in ids.items()}

    field_out = {f: Counter() for f in FIELDS}
    field_by_cat = defaultdict(lambda: Counter())
    item_exact, item_recall = [], []
    detection = Counter()
    planted, false_flags, review_rows = Counter(), [], []
    cross = Counter()
    sources = Counter()
    errors = []  # every wrong field, for error analysis
    per_doc = []
    pairs_out = []  # every label with what the system extracted, for the LLM judge (llm_judge.py)

    for d in labels:
        f, cat = d["file"], d["category"]
        res = full.get(f)
        status = res["status"] if res else "rejected_at_upload"
        per_doc.append({"file": f, "category": cat, "expect": d["expect"], "status": status,
                        "ms": res and res["processing_ms"], "pages": res and res["page_count"],
                        "invoices_found": len(res["invoices"]) if res else 0,
                        "error": (res or {}).get("error") or rejected.get(f)})
        if d["expect"] != "invoices":
            continue
        preds = res["invoices"] if res else []
        pairs, extra = match_invoices(d["invoices"], preds)
        detection["gt"] += len(d["invoices"])
        detection["found"] += sum(1 for _, p in pairs if p)
        detection["extra"] += len(extra)
        for g, p in pairs:
            pairs_out.append({
                "file": f, "category": cat,
                "label": {k: g.get(k) for k in [*FIELDS, "line_items"]},
                "extracted": None if p is None else {
                    **{k: p.get(k) for k in FIELDS},
                    "line_items": [{k: i.get(k) for k in ("description", "quantity", "unit_price", "amount")}
                                   for i in p["line_items"]]},
                "rules": None if p is None else {fld: outcome(fld, g.get(fld), p.get(fld)) for fld in FIELDS},
                "rules_items_exact": None if p is None else items_match(g["line_items"], p["line_items"])[0]})
            if p is None:
                errors.append({"file": f, "category": cat, "field": "(invoice)", "gt": g["invoice_number"], "pred": "not found"})
                for fld in FIELDS:
                    o = "missed" if g.get(fld) is not None else "correct_null"
                    field_out[fld][o] += 1
                    field_by_cat[cat]["bad" if o == "missed" else "ok"] += 1
                continue
            had_error = False
            for fld in FIELDS:
                o = outcome(fld, g.get(fld), p.get(fld))
                had_error |= o not in ("correct", "correct_null")
                field_out[fld][o] += 1
                field_by_cat[cat]["ok" if o in ("correct", "correct_null") else "bad"] += 1
                if o not in ("correct", "correct_null"):
                    errors.append({"file": f, "category": cat, "field": fld, "outcome": o,
                                   "gt": g.get(fld), "pred": p.get(fld)})
            ex, rec = items_match(g["line_items"], p["line_items"])
            had_error |= ex is False  # a misread line item is an extraction error too
            if ex is not None:
                item_exact.append(ex)
                item_recall.append(rec)
            got = {i["code"] for i in p["issues"]}
            for code in g["expected_issues"]:
                key = "cross" if code.startswith("CROSS") else code
                if key == "cross":
                    cross[f"{code}_expected"] += 1
                    cross[f"{code}_found"] += code in got
                else:
                    planted[f"{code}_expected"] += 1
                    planted[f"{code}_found"] += code in got
            sources[p.get("source", "llm")] += 1
            review_rows.append({"expected": g["expect_review"], "got": p["needs_review"], "extraction_error": had_error})
            if not g["expect_review"] and p["needs_review"] and not had_error:
                false_flags.append({"file": f, "invoice": g["invoice_number"],
                                    "issues": [f"{i['code']}: {i['message']}" for i in p["issues"] if i["severity"] == "error"]})

    # ---- aggregate
    valid = [x for x in per_doc if x["expect"] != "reject"]
    succeeded = [x for x in valid if x["status"] in ("completed", "needs_review")]
    failed = [x for x in valid if x["status"] not in ("completed", "needs_review")]
    corrupted = [x for x in per_doc if x["expect"] == "reject"]
    non_inv = [x for x in per_doc if x["expect"] == "no_invoices"]
    times = [x["ms"] for x in succeeded if x["ms"]]
    pages = sum(x["pages"] or 0 for x in succeeded)
    by_cat_time = defaultdict(list)
    for x in succeeded:
        if x["ms"]:
            by_cat_time[x["category"]].append(x["ms"] / 1000)

    def acc(cnt):
        n = sum(cnt.values())
        return (cnt["correct"] + cnt["correct_null"]) / n if n else None

    total_fields = Counter()
    for cnt in field_out.values():
        total_fields.update(cnt)
    # "should be flagged" = a planted problem OR the extraction got something wrong
    should = [r["expected"] or r["extraction_error"] for r in review_rows]
    tp = sum(1 for r, s_ in zip(review_rows, should) if s_ and r["got"])
    fp = sum(1 for r, s_ in zip(review_rows, should) if not s_ and r["got"])
    fn = sum(1 for r, s_ in zip(review_rows, should) if s_ and not r["got"])
    tn = sum(1 for r, s_ in zip(review_rows, should) if not s_ and not r["got"])
    ext_err = [r for r in review_rows if r["extraction_error"]]
    damaged = []
    for x in corrupted:
        res = full.get(x["file"])
        if res and res["status"] == "needs_review":
            damaged.append(all(any(i["code"] == "SOURCE_FILE_DAMAGED" for i in inv["issues"]) for inv in res["invoices"])
                           and bool(res["invoices"]))

    results = {
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "dataset": {"documents": len(labels), "labeled_invoices": detection["gt"],
                    "categories": dict(Counter(d["category"] for d in labels))},
        "documents": {"valid": len(valid), "succeeded": len(succeeded), "failed": len(failed),
                      "success_rate": len(succeeded) / len(valid), "failure_rate": len(failed) / len(valid),
                      "failed_files": [{"file": x["file"], "error": x["error"]} for x in failed],
                      "corrupted_correctly_rejected": sum(1 for x in corrupted if x["status"] in ("failed", "rejected_at_upload")),
                      "corrupted_recovered_and_flagged": sum(damaged),
                      "corrupted_total": len(corrupted),
                      "non_invoice_correct": sum(1 for x in non_inv if x["invoices_found"] == 0),
                      "non_invoice_total": len(non_inv)},
        "detection": {"recall": detection["found"] / detection["gt"],
                      "precision": detection["found"] / max(1, detection["found"] + detection["extra"]),
                      "extra_invoices": detection["extra"]},
        "fields": {f: {"accuracy": acc(cnt), **cnt} for f, cnt in field_out.items()},
        "fields_overall": {"accuracy": acc(total_fields), **total_fields,
                           "hallucination_rate_on_absent_fields":
                               total_fields["hallucinated"] / max(1, total_fields["hallucinated"] + total_fields["correct_null"])},
        "field_accuracy_by_category": {k: v["ok"] / max(1, v["ok"] + v["bad"]) for k, v in sorted(field_by_cat.items())},
        "line_items": {"invoices_with_items": len(item_exact),
                       "all_items_exact": sum(item_exact) / max(1, len(item_exact)),
                       "line_amount_recall": statistics.mean(item_recall) if item_recall else None},
        "validation": {
            "planted": {k.removesuffix("_expected"): {"expected": v, "found": planted[k.replace("_expected", "_found")]}
                        for k, v in planted.items() if k.endswith("_expected")},
            "cross": {k.removesuffix("_expected"): {"expected": v, "found": cross[k.replace("_expected", "_found")]}
                      for k, v in cross.items() if k.endswith("_expected")},
            "needs_review": {"tp": tp, "fp": fp, "fn": fn, "tn": tn,
                             "recall": tp / max(1, tp + fn), "false_flag_rate": fp / max(1, fp + tn)},
            "extraction_errors_caught": {"invoices_with_extraction_errors": len(ext_err),
                                         "flagged_for_review": sum(1 for r in ext_err if r["got"])},
            "extraction_source": dict(sources),
            "false_flags": false_flags},
        "timing": {"wall_clock_s": round(wall, 1), "workers": 2,
                   "per_document_s": {"mean": statistics.mean(times) / 1000, "median": statistics.median(times) / 1000,
                                      "p95": sorted(times)[int(0.95 * (len(times) - 1))] / 1000, "max": max(times) / 1000},
                   "pages_processed": pages, "per_page_s": sum(times) / 1000 / max(1, pages),
                   "throughput_docs_per_min": len(succeeded) / (wall / 60),
                   "by_category_mean_s": {k: round(statistics.mean(v), 1) for k, v in sorted(by_cat_time.items())}},
        "per_document": per_doc,
        "errors": errors,
    }
    OUT.mkdir(exist_ok=True)
    (OUT / "results.json").write_text(json.dumps(results, indent=1, default=str))
    (OUT / "pairs.json").write_text(json.dumps(pairs_out, indent=1, default=str))
    (OUT / "report.md").write_text(render(results))
    print(render(results))


def pct(x):
    return "—" if x is None else f"{x * 100:.1f}%"


def render(r) -> str:
    d, f, v, t = r["documents"], r["fields"], r["validation"], r["timing"]
    L = [f"# InvoiceLens evaluation results\n", f"Run: {r['run_at']} · dataset: {r['dataset']['documents']} documents, "
         f"{r['dataset']['labeled_invoices']} labeled invoices\n",
         "## Headline\n", "| Metric | Value |", "|---|---|",
         f"| Field accuracy (all fields, all invoices) | **{pct(r['fields_overall']['accuracy'])}** |",
         f"| Invoice detection recall / precision | {pct(r['detection']['recall'])} / {pct(r['detection']['precision'])} |",
         f"| Document success rate (valid files) | {pct(d['success_rate'])} ({d['succeeded']}/{d['valid']}) |",
         f"| Document failure rate | {pct(d['failure_rate'])} |",
         f"| Hallucination rate (value returned where document has none) | {pct(r['fields_overall']['hallucination_rate_on_absent_fields'])} |",
         f"| Needs-review recall (planted problems + extraction errors flagged) | {pct(v['needs_review']['recall'])} |",
         f"| Extraction errors caught by validation | {v['extraction_errors_caught']['flagged_for_review']}/{v['extraction_errors_caught']['invoices_with_extraction_errors']} invoices |",
         f"| False alarms (flagged, nothing actually wrong) | {pct(v['needs_review']['false_flag_rate'])} ({v['needs_review']['fp']}) |",
         f"| Median processing time per document | {t['per_document_s']['median']:.1f} s |",
         f"| Corrupted files: rejected / recovered + flagged | {d['corrupted_correctly_rejected']} / {d['corrupted_recovered_and_flagged']} (of {d['corrupted_total']}) |",
         f"| Non-invoice documents correctly ignored | {d['non_invoice_correct']}/{d['non_invoice_total']} |",
         "\n## Field accuracy\n", "| Field | Accuracy | Correct | Correct null | Wrong | Missed | Hallucinated |",
         "|---|---|---|---|---|---|---|"]
    for k, c in f.items():
        L.append(f"| {k} | {pct(c['accuracy'])} | {c.get('correct', 0)} | {c.get('correct_null', 0)} | "
                 f"{c.get('wrong', 0)} | {c.get('missed', 0)} | {c.get('hallucinated', 0)} |")
    li = r["line_items"]
    L += [f"\nLine items: all items exactly right on **{pct(li['all_items_exact'])}** of {li['invoices_with_items']} "
          f"invoices; line amount recall {pct(li['line_amount_recall'])}.\n",
          "## Field accuracy by document type\n", "| Category | Accuracy |", "|---|---|"]
    L += [f"| {k} | {pct(a)} |" for k, a in r["field_accuracy_by_category"].items()]
    L += ["\n## Validation\n", "| Check | Expected | Caught |", "|---|---|---|"]
    L += [f"| {k} | {x['expected']} | {x['found']} |" for k, x in {**v["planted"], **v["cross"]}.items()]
    nr = v["needs_review"]
    L += [f"\nNeeds-review confusion (positive = planted problem or extraction error): "
          f"TP {nr['tp']} · FP {nr['fp']} · FN {nr['fn']} · TN {nr['tn']}\n",
          f"Extraction path: {v['extraction_source']}\n"]
    if v["false_flags"]:
        L += ["False alarms (flagged although nothing was wrong):\n"] + [f"- `{x['file']}` {x['invoice']}: {'; '.join(x['issues'])}" for x in v["false_flags"]]
    L += ["\n## Processing time\n", f"Wall clock {t['wall_clock_s']} s for the whole set with {t['workers']} workers "
          f"({t['throughput_docs_per_min']:.1f} documents/min). Per document: mean {t['per_document_s']['mean']:.1f} s, "
          f"median {t['per_document_s']['median']:.1f} s, p95 {t['per_document_s']['p95']:.1f} s, max {t['per_document_s']['max']:.1f} s; "
          f"{t['per_page_s']:.2f} s per page over {t['pages_processed']} pages.\n",
          "| Category | Mean s/document |", "|---|---|"]
    L += [f"| {k} | {s} |" for k, s in t["by_category_mean_s"].items()]
    if d["failed_files"]:
        L += ["\n## Failed documents\n"] + [f"- `{x['file']}`: {x['error']}" for x in d["failed_files"]]
    L += ["\n## Every field error\n", "| File | Field | Outcome | Expected | Got |", "|---|---|---|---|---|"]
    L += [f"| {e['file']} | {e['field']} | {e.get('outcome', '')} | {e['gt']} | {e['pred']} |" for e in r["errors"]]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    main()
