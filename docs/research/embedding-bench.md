# Embedding benchmark: bge-m3 vs nomic-embed-text

Local only (Ollama on this Mac), English only, no spend, nothing sent anywhere. Script:
`scripts/embedding_bench.py`; raw output: `scripts/embedding_bench_data/results.json`.

## Method

- Models via Ollama `/api/embed`: `nomic-embed-text` (274 MB, already present, 768 dims) and `bge-m3`
  (pulled from the official Ollama library for this run, 1.2 GB on disk, 1024 dims). Three variants: nomic as
  Cimcime uses it today (`src/cimcime/memory.py` sends raw text, no prefix), nomic with its documented
  `search_query:` / `search_document:` prefixes, and bge-m3 (no prefixes needed).
- Brute-force cosine over L2-normalised vectors; one request at a time. Latency is wall time of one
  HTTP call after a warm-up call (model load excluded). Index size is `n * dim * 4` bytes (float32, the
  format Cimcime stores in SQLite); it is arithmetic, not a measured file.
- Dataset 1, Cimcime: `tests/fixtures/memory_eval/synthetic-v1.json`: 84 docs, 41 questions; the 9 abstention
  questions have no gold and are skipped, leaving 32. Each doc is embedded whole (no chunking, no neighbour
  expansion), results are filtered to the question's scope. Gold = the fixture's `gold` ids. This is the
  vector side only: it is NOT the memory-eval harness (no BM25, no hybrid fusion, no thresholds, no CIs).
- Dataset 2, Medici: READ-ONLY copy of `src/medici/fixtures.py` via `git show HEAD:` from
  `~/Projects/medici-poc-int` (commit 520f1aa; nothing written there). It has no labelled query set, so I
  wrote 18 queries myself: 6 are the `QS` list from its retrieval tests (keyword style), 12 are paraphrases
  with little word overlap. Corpus = the 19 fixture chunks. Gold = the chunk(s) carrying the relevant canary.
- Throughput: 400 chunks (cimcime texts with a counter suffix), batch 32; speed only.

## Results

| Dataset | Variant | recall@1 | recall@3 | recall@5 | recall@10 | MRR |
|---|---|---|---|---|---|---|
| Cimcime (32 q, 84 docs) | nomic, no prefix | 0.719 | 1.0 | 1.0 | 1.0 | 0.859 |
| Cimcime | nomic, prefixes | 0.750 | 1.0 | 1.0 | 1.0 | 0.870 |
| Cimcime | bge-m3 | 0.688 | 1.0 | 1.0 | 1.0 | 0.839 |
| Medici (18 q, 19 chunks) | all three | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 |

| | nomic | bge-m3 |
|---|---|---|
| dimensions | 768 | 1024 |
| index, 84 docs (f32) | 258,048 B | 344,064 B |
| index per 1,000 chunks (f32) | 3.07 MB | 4.10 MB |
| single-query latency, median / p95 | 20 / 23 ms | 43 / 47 ms |
| doc embed per chunk (batch 16), median | 18 ms | 44 ms |
| throughput, batch 32 | about 51 chunks/s | about 23 chunks/s |
| on-disk model | 274 MB | 1.2 GB |

(Latencies are from one run on a shared machine; the prefix variant of nomic was within 10% of the no-prefix one.)

## What the numbers say

- On both datasets the models are indistinguishable on recall@3 and above (all 1.0). The only differences are
  recall@1/MRR on Cimcime: 23, 24 and 22 of 32 queries ranked first (nomic raw, nomic prefixed, bge-m3). That
  is a one-query gap; it is noise, not evidence.
- bge-m3 costs about 2x latency, 2x slower indexing, 1.33x vector storage, and 4x disk.

## Caveats

- Datasets are tiny and synthetic; the Medici corpus is 19 chunks, so recall@5 and @10 are trivially 1.0 (a quarter
  or more of the corpus). Both benchmarks are saturated: they cannot separate the models. No confidence
  intervals were computed.
- The Medici queries were written by me, which is a bias: paraphrases that I find natural.
- Multilingual (Turkish/English) was NOT measured: the owner rule is English only and the fixtures contain no Turkish.
  bge-m3 is marketed as multilingual and nomic-embed-text as English-centric; I did not verify either claim here.
  If Turkish memory or documents become a requirement, this is the deciding axis and needs its own test set
  (via the turkish-translator path, not ad hoc).
- Whole-doc embedding, no chunking, no hybrid fusion; Cimcime's real path (FTS5 + vectors, neighbours) may
  shift the picture. bge-m3 context is much longer than nomic's default in Ollama; long-chunk behaviour was not tested (fixture
  texts are at most 116 chars).
- Scale beyond a few hundred chunks was not tested for recall.

## Recommendation

Keep `nomic-embed-text` for Cimcime and Medici now. Nothing measured here justifies bge-m3's 2x latency and 4x
disk. Cheap follow-up: add the `search_query:` / `search_document:` prefixes for nomic (documented usage; here
+0.03 recall@1, within noise) once the real memory-eval gold set exists to confirm. Revisit bge-m3 only when
(a) Turkish or mixed-language content must be retrieved, or (b) the owner's real gold set (see
`docs/memory-eval.md`) shows a gap that this synthetic set is too easy to reveal. Run that comparison with
`eval-memory --embedder ollama` after parametrising `EMBED_MODEL`.
