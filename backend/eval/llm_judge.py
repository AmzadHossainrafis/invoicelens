"""LLM as a judge: Gemini grades every extracted invoice against the golden label.

  python eval/run_eval.py      # processes the dataset, writes $EVAL_OUT/pairs.json
  python eval/llm_judge.py     # judges them: $EVAL_OUT/judge.json and judge_report.md

The judge is a second scorer, next to the fixed rules in run_eval.py:
- It sees the label (the truth) and the extraction, never the rules' verdicts.
- It can judge what fixed rules cannot: line-item descriptions worded differently, and
  names or dates written another way.
- It is a different, newer model (JUDGE_MODEL, default gemini-3.8-flash) than the one that
  extracted the values (gemini-2.5-flash), so no model grades its own answers. (gemini-2.5-pro
  is no longer offered to new API users.)

The judge is checked before it is trusted. Control cases are labels altered on purpose,
where the right verdict is known in advance: a total off by 1.00 must be "wrong", while "Ltd"
for "Limited", or the same day written another way, must be "correct". The judge's score on
them is reported first. Then its agreement with the rules is measured, and every disagreement
is listed with the judge's reason, for a person to settle.
"""
import copy
import json
import os
import random
import re
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from google import genai
from google.genai import errors, types

HERE = Path(__file__).parent
OUT = Path(os.environ.get("EVAL_OUT", HERE / "results"))
MODEL = os.environ.get("JUDGE_MODEL", "gemini-3.8-flash")
CONTROLS = int(os.environ.get("JUDGE_CONTROLS", "20"))
FIELDS = ["invoice_number", "invoice_date", "supplier_name", "customer_name",
          "subtotal", "tax", "total", "currency"]
OK = {"correct", "correct_null"}
VERDICTS = ["correct", "correct_null", "wrong", "missed", "hallucinated"]

PROMPT = """You are grading an invoice-extraction system. Compare the EXTRACTED invoice with
the LABEL, which is the ground truth. Judge every field and the line items.

Field verdicts:
- correct: both have a value and it is the same value. Differences in letter case, spacing,
  punctuation, legal suffixes (Ltd, Limited, Inc, LLC, GmbH, Co., PLC, The) and date format
  (the same calendar day) do not matter. Amounts must be equal to within 0.01.
- correct_null: the label is null and the extracted value is null.
- wrong: both have a value, and it is a different value: other digits, another day, another
  company, another currency, or an amount that differs by more than 0.01.
- missed: the label has a value and the extracted value is null.
- hallucinated: the label is null and the extracted value is not.

Line items: an extracted item matches a label item when quantity, unit price and amount are
equal (within 0.01) and the description names the same goods or service (wording,
abbreviation, case and truncation may differ). Order does not matter. Verdict:
- all_correct: the same number of items, and every label item has its own matching item.
- some_wrong: anything else.
- no_items: the label has no line items.
items_correct = how many label items have a matching extracted item.

Give a short reason (one sentence) for every verdict that is not correct or correct_null.

LABEL:
{label}

EXTRACTED:
{extracted}
"""

VERDICT = {"type": "STRING", "enum": VERDICTS}
SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "fields": {"type": "OBJECT", "properties": {
            f: {"type": "OBJECT", "properties": {"verdict": VERDICT, "reason": {"type": "STRING"}},
                "required": ["verdict", "reason"]} for f in FIELDS}, "required": FIELDS},
        "line_items": {"type": "OBJECT", "properties": {
            "verdict": {"type": "STRING", "enum": ["all_correct", "some_wrong", "no_items"]},
            "items_correct": {"type": "INTEGER"}, "reason": {"type": "STRING"}},
            "required": ["verdict", "items_correct", "reason"]},
    },
    "required": ["fields", "line_items"],
}

_client = None
_lock = threading.Lock()
tokens = Counter()


def client():
    """One client for all threads. Created under a lock: a second client made by a racing
    thread would be garbage-collected, which closes it while it is still in use."""
    global _client
    with _lock:
        if _client is None:
            _client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    return _client


def judge(label: dict, extracted: dict) -> dict:
    prompt = PROMPT.format(label=json.dumps(label, indent=1, default=str),
                           extracted=json.dumps(extracted, indent=1, default=str))
    for attempt in range(6):
        try:
            r = client().models.generate_content(
                model=MODEL, contents=prompt,
                config=types.GenerateContentConfig(temperature=0, response_mime_type="application/json",
                                                   response_schema=SCHEMA))
            u = r.usage_metadata
            if u:
                with _lock:
                    tokens["input"] += u.prompt_token_count or 0
                    tokens["output"] += u.candidates_token_count or 0
                    tokens["thinking"] += u.thoughts_token_count or 0
            return json.loads(r.text)
        except (errors.APIError, json.JSONDecodeError, ValueError) as e:
            code = getattr(e, "code", None)
            if isinstance(e, errors.ClientError) and code not in (408, 429):
                raise  # a bad request or key: retrying will not help
            if attempt == 5:
                raise
            time.sleep(min(60, 2 ** attempt * 3))


# ---------------------------------------------------------------- control cases

def _date_other_format(s):
    d = date.fromisoformat(s)
    return d.strftime("%d %B %Y").lstrip("0")


def _suffix_swap(name):
    for a, b in ((" Ltd", " Limited"), (" Limited", " Ltd"), (" Inc", " Inc."), (" GmbH", " GMBH")):
        if name.endswith(a):
            return name[: -len(a)] + b
    return name.upper()


def _other_digits(s):
    m = list(re.finditer(r"\d", s))
    if not m:
        return s + "7"
    i = m[-1].start()
    return s[:i] + str((int(s[i]) + 1) % 10) + s[i + 1:]


def make_controls(pairs, n, seed=7):
    """Labels altered on purpose, with the verdict each field must get."""
    rnd = random.Random(seed)
    base = [p["label"] for p in pairs if p["label"].get("invoice_date") and p["label"].get("total") is not None
            and p["label"].get("line_items")]
    out = []
    for k, label in enumerate(rnd.sample(base, min(n, len(base)))):
        ext, want = copy.deepcopy(label), {}
        ext["invoice_number"] = _other_digits(str(label["invoice_number"]))
        want["invoice_number"] = "wrong"
        ext["invoice_date"] = _date_other_format(label["invoice_date"])  # same day, other format
        want["invoice_date"] = "correct"
        ext["supplier_name"] = _suffix_swap(label["supplier_name"])  # same company, written another way
        want["supplier_name"] = "correct"
        if label.get("customer_name"):
            ext["customer_name"] = None
            want["customer_name"] = "missed"
        else:
            ext["customer_name"] = "Initech Holdings"
            want["customer_name"] = "hallucinated"
        want["subtotal"] = "correct" if label.get("subtotal") is not None else "correct_null"
        if label.get("tax") is not None:
            ext["tax"] = round(label["tax"] + 0.004, 3)  # within 0.01: still correct
            want["tax"] = "correct"
        else:
            want["tax"] = "correct_null"
        ext["total"] = round(label["total"] + 1.00, 2)
        want["total"] = "wrong"
        want["currency"] = "correct" if label.get("currency") else "correct_null"
        items = ext["line_items"]
        if k % 2 == 0:  # reworded descriptions, same goods and numbers: still all correct
            for it in items:
                it["description"] = re.sub(r"\s*\(.*?\)", "", str(it["description"])).upper().strip()
            want["line_items"] = "all_correct"
        else:  # one line amount wrong
            items[0]["amount"] = round(float(items[0]["amount"]) + 10, 2)
            want["line_items"] = "some_wrong"
        rnd.shuffle(items)  # order never matters
        out.append({"label": label, "extracted": ext, "want": want})
    return out


# ---------------------------------------------------------------- report

def kappa(a: list[bool], b: list[bool]) -> float | None:
    n = len(a)
    if not n:
        return None
    po = sum(x == y for x, y in zip(a, b)) / n
    pa, pb = sum(a) / n, sum(b) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)


def pct(x):
    return "—" if x is None else f"{x * 100:.1f}%"


def main():
    pairs = json.loads((OUT / "pairs.json").read_text())
    judged = [p for p in pairs if p["extracted"] is not None]
    controls = make_controls(pairs, CONTROLS)
    print(f"Judge {MODEL}: {len(controls)} control cases, then {len(judged)} extracted invoices "
          f"({len(pairs) - len(judged)} not found by the system are not judged)")

    with ThreadPoolExecutor(4) as pool:
        control_v = list(pool.map(lambda c: judge(c["label"], c["extracted"]), controls))
        real_v = list(pool.map(lambda p: judge(p["label"], p["extracted"]), judged))

    # 1. can the judge be trusted? known answers
    ctrl_ok, ctrl_n, ctrl_miss = 0, 0, []
    for c, v in zip(controls, control_v):
        for f, want in c["want"].items():
            got = v["line_items"]["verdict"] if f == "line_items" else v["fields"][f]["verdict"]
            ctrl_n += 1
            ctrl_ok += got == want
            if got != want:
                ctrl_miss.append({"field": f, "label": c["label"].get(f) if f != "line_items" else "(items)",
                                  "altered": c["extracted"].get(f) if f != "line_items" else "(items)",
                                  "expected": want, "judge": got,
                                  "reason": (v["line_items"] if f == "line_items" else v["fields"][f])["reason"]})

    # 2. the real extractions: judge versus rules
    agree, binary_r, binary_j, judge_count, rule_count, disagreements = Counter(), [], [], Counter(), Counter(), []
    items_rule, items_judge = [], []
    for p, v in zip(judged, real_v):
        for f in FIELDS:
            r, j = p["rules"][f], v["fields"][f]["verdict"]
            rule_count[r] += 1
            judge_count[j] += 1
            agree[f] += r == j
            binary_r.append(r in OK)
            binary_j.append(j in OK)
            if (r in OK) != (j in OK):
                disagreements.append({"file": p["file"], "category": p["category"], "field": f,
                                      "label": p["label"].get(f), "extracted": p["extracted"].get(f),
                                      "rules": r, "judge": j, "reason": v["fields"][f]["reason"]})
        if p["rules_items_exact"] is not None:
            jv = v["line_items"]["verdict"]
            items_rule.append(p["rules_items_exact"])
            items_judge.append(jv == "all_correct")
            if p["rules_items_exact"] != (jv == "all_correct"):
                disagreements.append({"file": p["file"], "category": p["category"], "field": "line_items",
                                      "label": f"{len(p['label']['line_items'])} items",
                                      "extracted": f"{len(p['extracted']['line_items'])} items",
                                      "rules": "exact" if p["rules_items_exact"] else "not exact",
                                      "judge": jv, "reason": v["line_items"]["reason"]})
    n = len(binary_r)
    # invoices the system did not find: every field missed (or correct null) for both scorers
    unfound = Counter()
    for p in pairs:
        if p["extracted"] is None:
            for f in FIELDS:
                unfound["missed" if p["label"].get(f) is not None else "correct_null"] += 1
    total = n + sum(unfound.values())
    rule_acc = (sum(binary_r) + unfound["correct_null"]) / total
    judge_acc = (sum(binary_j) + unfound["correct_null"]) / total

    res = {
        "judge_model": MODEL,
        "controls": {"cases": len(controls), "verdicts": ctrl_n, "correct": ctrl_ok,
                     "accuracy": ctrl_ok / max(1, ctrl_n), "misjudged": ctrl_miss},
        "invoices": {"labeled": len(pairs), "judged": len(judged), "not_found": len(pairs) - len(judged)},
        "field_accuracy": {"rules": rule_acc, "judge": judge_acc},
        "agreement": {"binary": sum(x == y for x, y in zip(binary_r, binary_j)) / max(1, n),
                      "kappa": kappa(binary_r, binary_j),
                      "exact_verdict_by_field": {f: agree[f] / max(1, len(judged)) for f in FIELDS}},
        "verdict_counts": {"rules": dict(rule_count), "judge": dict(judge_count)},
        "line_items": {"invoices": len(items_rule),
                       "rules_all_exact": sum(items_rule) / max(1, len(items_rule)),
                       "judge_all_correct": sum(items_judge) / max(1, len(items_judge)),
                       "agreement": sum(x == y for x, y in zip(items_rule, items_judge)) / max(1, len(items_rule))},
        "disagreements": disagreements,
        "tokens": dict(tokens),
        "per_invoice": [{"file": p["file"], "judge": v} for p, v in zip(judged, real_v)],
    }
    (OUT / "judge.json").write_text(json.dumps(res, indent=1, default=str))
    (OUT / "judge_report.md").write_text(render(res))
    print(render(res))


def render(r) -> str:
    c, a, li = r["controls"], r["agreement"], r["line_items"]
    out = [f"# LLM-as-a-judge report ({r['judge_model']})", "",
           "## 1. Can the judge be trusted? Control cases", "",
           f"{c['cases']} labels altered on purpose, where the right verdict is known in advance "
           f"(a total off by 1.00 is wrong; 'Ltd' for 'Limited' or the same day in another format is correct).", "",
           f"**{c['correct']} of {c['verdicts']} verdicts right ({pct(c['accuracy'])}).**", ""]
    if c["misjudged"]:
        out += ["| Field | Label | Altered to | Expected | Judge said | Judge's reason |", "|---|---|---|---|---|---|"]
        out += [f"| {m['field']} | {m['label']} | {m['altered']} | {m['expected']} | {m['judge']} | {m['reason']} |"
                for m in c["misjudged"]]
        out.append("")
    out += ["## 2. The system's extractions: judge versus rules", "",
            f"{r['invoices']['judged']} of {r['invoices']['labeled']} labelled invoices were found by the system and judged.", "",
            "| | Rules (run_eval.py) | LLM judge |", "|---|---|---|",
            f"| Field accuracy | {pct(r['field_accuracy']['rules'])} | {pct(r['field_accuracy']['judge'])} |",
            f"| Line items all right | {pct(li['rules_all_exact'])} | {pct(li['judge_all_correct'])} |", "",
            f"- Agreement on fields (right or not): **{pct(a['binary'])}**, Cohen's kappa {a['kappa']:.2f}"
            if a["kappa"] is not None else "- Agreement: no fields judged",
            f"- Agreement on line items: **{pct(li['agreement'])}** of {li['invoices']} invoices", "",
            "### Disagreements", ""]
    if r["disagreements"]:
        out += ["| File | Field | Label | Extracted | Rules | Judge | Judge's reason |", "|---|---|---|---|---|---|---|"]
        out += [f"| {d['file']} | {d['field']} | {d['label']} | {d['extracted']} | {d['rules']} | {d['judge']} | {d['reason']} |"
                for d in r["disagreements"]]
    else:
        out.append("None: the judge and the rules agree on every field and every invoice's line items.")
    t = r["tokens"]
    out += ["", f"Judge tokens: {t.get('input', 0):,} input, {t.get('output', 0):,} output, "
                f"{t.get('thinking', 0):,} thinking."]
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    sys.exit(main())
