"""Retrieval + guardrail evaluation.

Measures, on eval/questions.jsonl (51 labelled in-scope questions, 15 out-of-scope):
  1. Retrieval quality per configuration (chunking x retrieval mode):
     section hit@1, hit@3, MRR, doc hit@1.
  2. Out-of-scope detection: how well the top-hit confidence separates
     answerable from unanswerable questions (AUROC), and the escalation
     precision/recall at the configured thresholds.

Usage:  python -m eval.retrieval_eval [--rerankers a,b] [--json out.json]
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import time
from pathlib import Path

from app.config import Settings
from app.rag.store import PolicyStore

HERE = Path(__file__).parent


def load_questions():
    return [json.loads(l) for l in (HERE / "questions.jsonl").read_text().splitlines() if l.strip()]


def auroc(pos: list[float], neg: list[float]) -> float:
    wins = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def retrieval_metrics(store: PolicyStore, qs, mode: str) -> dict:
    inscope = [q for q in qs if q["doc"]]
    h1 = h3 = d1 = 0
    rr = 0.0
    lat = []
    for q in inscope:
        t = time.perf_counter()
        res = store.search(q["q"], tier=q.get("tier"), top_k=5, mode=mode)
        lat.append((time.perf_counter() - t) * 1000)
        keys = [(h.doc_id, h.section) for h in res.hits]
        target = (q["doc"], q["section"])
        if keys and keys[0][0] == q["doc"]:
            d1 += 1
        if target in keys[:1]:
            h1 += 1
        if target in keys[:3]:
            h3 += 1
        if target in keys:
            rr += 1 / (keys.index(target) + 1)
    n = len(inscope)
    lat.sort()
    return {
        "section_hit@1": round(h1 / n, 3),
        "section_hit@3": round(h3 / n, 3),
        "mrr@5": round(rr / n, 3),
        "doc_hit@1": round(d1 / n, 3),
        "p50_ms": round(lat[len(lat) // 2], 1),
    }


def fit_platt(xs: list[float], ys: list[int], steps: int = 20000, lr: float = 0.05) -> tuple[float, float]:
    """Logistic regression y ~ sigmoid(a*x + b) by gradient descent (tiny data)."""
    a, b = 0.5, 0.0
    n = len(xs)
    for _ in range(steps):
        ga = gb = 0.0
        for x, y in zip(xs, ys):
            p = 1 / (1 + math.exp(-(a * x + b)))
            ga += (p - y) * x
            gb += p - y
        a -= lr * ga / n
        b -= lr * gb / n
    return a, b


def raw_logits(store: PolicyStore, qs) -> list[tuple[float, int]]:
    """Top-hit reranker logit per question (identity calibration => logit)."""
    ident = store.s.model_copy(update={"platt_a": 1.0, "platt_b": 0.0})
    old, store.s = store.s, ident
    out = []
    for q in qs:
        c = store.search(q["q"], tier=q.get("tier")).confidence
        c = min(max(c, 1e-12), 1 - 1e-12)
        out.append((math.log(c / (1 - c)), 1 if q["doc"] else 0))
    store.s = old
    return out


def confidence_metrics(store: PolicyStore, qs, settings: Settings) -> dict:
    data = raw_logits(store, qs)
    a, b = fit_platt([x for x, _ in data], [y for _, y in data])
    # leave-one-out: refit without each point, score it, so reported numbers are not in-sample
    loo = []
    for i, (x, y) in enumerate(data):
        rest = data[:i] + data[i + 1:]
        ai, bi = fit_platt([r[0] for r in rest], [r[1] for r in rest], steps=4000, lr=0.1)
        loo.append((1 / (1 + math.exp(-(ai * x + bi))), y))
    pos = [p for p, y in loo if y]
    neg = [p for p, y in loo if not y]
    out = {"platt_a": round(a, 4), "platt_b": round(b, 4), "auroc": round(auroc(pos, neg), 3)}
    # Sweep thresholds for "escalate when confidence < t".
    best = None
    for t in sorted(set(pos + neg)):
        tp = sum(n < t for n in neg)  # OOS correctly escalated
        fp = sum(p < t for p in pos)  # answerable but escalated
        fn = len(neg) - tp
        prec = tp / (tp + fp) if tp + fp else 0
        rec = tp / (tp + fn) if tp + fn else 0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0
        if best is None or f1 > best["f1"]:
            best = {"threshold": round(t, 4), "f1": round(f1, 3), "precision": round(prec, 3), "recall": round(rec, 3)}
    out["best_threshold"] = best
    for name, t in (("low", settings.confidence_low), ("high", settings.confidence_high)):
        out[f"band_{name}<{t}"] = {
            "oos_below": f"{sum(n < t for n in neg)}/{len(neg)}",
            "answerable_below": f"{sum(p < t for p in pos)}/{len(pos)}",
        }
    out["inscope_conf_min_median"] = [round(min(pos), 3), round(sorted(pos)[len(pos) // 2], 3)]
    out["oos_conf_max_median"] = [round(max(neg), 3), round(sorted(neg)[len(neg) // 2], 3)]
    return out


def main():
    logging.basicConfig(level=logging.WARNING)
    ap = argparse.ArgumentParser()
    ap.add_argument("--rerankers", default="")
    ap.add_argument("--json", default="")
    args = ap.parse_args()
    qs = load_questions()
    base = Settings()
    report: dict = {"n_inscope": sum(1 for q in qs if q["doc"]), "n_oos": sum(1 for q in qs if not q["doc"])}

    report["retrieval"] = {}
    for strategy in ("fixed", "heading"):
        store = PolicyStore(base, strategy=strategy, collection=f"eval_{strategy}")
        store.ensure_ready()
        for mode in ("dense", "hybrid", "hybrid_rerank"):
            key = f"{strategy}/{mode}"
            if strategy == "fixed":
                # fixed windows have no real sections; score at doc level only
                m = retrieval_metrics(store, qs, mode)
                m = {"doc_hit@1": m["doc_hit@1"], "p50_ms": m["p50_ms"], "chunks": len(store.chunks)}
            else:
                m = retrieval_metrics(store, qs, mode) | {"chunks": len(store.chunks)}
            report["retrieval"][key] = m
            print(key, m)

    report["confidence"] = {}
    rerankers = [base.rerank_model] + [r for r in args.rerankers.split(",") if r]
    for rr in rerankers:
        s = base.model_copy(update={"rerank_model": rr})
        store = PolicyStore(s, strategy="heading", collection="eval_conf")
        store.ensure_ready()
        m = confidence_metrics(store, qs, s)
        m |= {"retrieval": retrieval_metrics(store, qs, "hybrid_rerank")}
        report["confidence"][rr] = m
        print(rr, json.dumps(m, indent=1))

    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
