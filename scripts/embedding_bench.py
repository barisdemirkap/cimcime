"""Embedding benchmark: bge-m3 vs nomic-embed-text through local Ollama /api/embed (stdlib only).
One request at a time, localhost only. See docs/research/embedding-bench.md.

  uv run python scripts/embedding_bench.py --medici-fixtures PATH/fixtures.py [--out results.json]
"""
from __future__ import annotations

import argparse
import ast
import json
import math
import re
import statistics
import time
import urllib.request
from pathlib import Path

URL = "http://localhost:11434"
ROOT = Path(__file__).resolve().parent.parent
MODELS = [  # (label, model, query prefix, doc prefix)
    ("nomic (as cimcime uses it: no prefix)", "nomic-embed-text", "", ""),
    ("nomic (documented prefixes)", "nomic-embed-text", "search_query: ", "search_document: "),
    ("bge-m3", "bge-m3", "", ""),
]
KS = (1, 3, 5, 10)


def embed(model: str, texts: list[str]) -> tuple[list[list[float]], float]:
    req = urllib.request.Request(f"{URL}/api/embed", json.dumps({"model": model, "input": texts}).encode(),
                                 {"Content-Type": "application/json"})
    t = time.perf_counter()
    with urllib.request.urlopen(req, timeout=300) as r:
        out = json.loads(r.read())["embeddings"]
    return out, (time.perf_counter() - t) * 1000


def norm(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def medici_chunks(path: Path) -> list[str]:
    tree = ast.parse(path.read_text())
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "ChunkSpec" and node.args:
            out.append(ast.literal_eval(node.args[0]))
    return out


def load_cimcime():
    d = json.load(open(ROOT / "tests/fixtures/memory_eval/synthetic-v1.json"))
    docs = [(f"{x['table']}:{x['id']}", x["text"], x["scope"]) for x in d["docs"]]
    qs = [q for q in d["questions"] if q["gold"]]  # abstention has no gold: no recall to measure
    return docs, qs, sum(1 for q in d["questions"] if not q["gold"])


def load_medici(path: Path):
    chunks = medici_chunks(path)
    ids = [re.findall(r"CNRY-[A-Z0-9]+(?:-[A-Z0-9]+)+", c)[0] for c in chunks]
    qs = json.load(open(ROOT / "scripts/embedding_bench_data/medici_queries.json"))["queries"]
    return [(i, c, None) for i, c in zip(ids, chunks)], qs


def evaluate(docs, qs, model, qp, dp, scoped):
    """docs: (id, text, scope). qs: dicts with q/query, gold, optional scope, category/kind."""
    dv, dlat = [], []
    for i in range(0, len(docs), 16):
        v, ms = embed(model, [dp + t for _, t, _ in docs[i:i + 16]])
        dv += [norm(x) for x in v]
        dlat.append(ms / len(v))
    rows, qlat, per = [], [], []
    for q in qs:
        text = q.get("query") or q["q"]
        (v,), ms = embed(model, [qp + text])  # single query, sequential: per-embed latency
        qlat.append(ms)
        v = norm(v)
        scored = sorted(((dot(v, dv[j]), docs[j][0]) for j in range(len(docs))
                         if not scoped or docs[j][2] == q["scope"]), reverse=True)
        rank = next((r for r, (_, i) in enumerate(scored, 1) if i in q["gold"]), None)
        per.append({"q": text, "cat": q.get("category") or q.get("kind"), "rank": rank})
        rows.append(rank)
    res = {f"recall@{k}": sum(1 for r in rows if r and r <= k) / len(rows) for k in KS}
    res["MRR"] = sum(1 / r for r in rows if r) / len(rows)
    res["n_queries"] = len(rows)
    res["n_docs"] = len(docs)
    res["dim"] = len(dv[0])
    res["index_bytes_f32"] = len(dv) * len(dv[0]) * 4
    res["query_ms_median"] = statistics.median(qlat)
    res["query_ms_p95"] = sorted(qlat)[int(0.95 * (len(qlat) - 1))]
    res["doc_ms_per_chunk_median"] = statistics.median(dlat)
    cats = {}
    for p in per:
        cats.setdefault(p["cat"], []).append(p["rank"])
    res["by_category_recall@5"] = {c: sum(1 for r in rs if r and r <= 5) / len(rs) for c, rs in cats.items()}
    res["misses_at_5"] = [p["q"] for p in per if not p["rank"] or p["rank"] > 5]
    return res


def throughput(model, texts, n=400, batch=32):
    pool = [texts[i % len(texts)] + f" ({i})" for i in range(n)]
    embed(model, pool[:2])  # warm
    t = time.perf_counter()
    for i in range(0, n, batch):
        embed(model, pool[i:i + batch])
    s = time.perf_counter() - t
    return {"chunks": n, "batch": batch, "chunks_per_s": n / s}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--medici-fixtures", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    cdocs, cqs, n_abst = load_cimcime()
    mdocs, mqs = load_medici(a.medici_fixtures)
    out = {"cimcime_abstention_skipped": n_abst, "results": {}}
    for label, model, qp, dp in MODELS:
        embed(model, ["warm up"])  # load model; excluded from timings
        out["results"][label] = {
            "cimcime": evaluate(cdocs, cqs, model, qp, dp, scoped=True),
            "medici": evaluate(mdocs, mqs, model, qp, dp, scoped=False),
            "throughput": throughput(model, [t for _, t, _ in cdocs], 400),
        }
        print(label, json.dumps(out["results"][label], indent=1), flush=True)
    if a.out:
        a.out.write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
