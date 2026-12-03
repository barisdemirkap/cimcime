# Memory comparison: Lore, Mastra Observational Memory, Cimcime, Medici needs

Date: 2026-12-03. Scope: two public repos read via the web only (no clone, no code run). The friend's JARQA system
was not seen; nothing here describes it. Every claim below comes from the cited page unless marked **[unverified]**.
Sources: `https://github.com/BYK/loreai` (README), `.../blob/main/AGENTS.md`;
`https://github.com/mastra-ai/mastra` (README, LICENSE.md); `https://mastra.ai/docs/memory/observational-memory`.
Fetches were summarised by a small model, so figures and file names are second-hand; no source file was read directly.

## What each does

**Lore (BYK/loreai).** Local-first memory for coding agents, run as an HTTP proxy between the harness and the
LLM provider. README says "experimental". Three tiers (AGENTS.md): (1) `temporal.ts` stores every message in
SQLite with FTS5; (2) `distillation.ts` turns idle or urgent segments (<=16K tokens) into gen-0 observations, then
`metaDistill()` merges them into gen-1 once more than 20 exist; gen-0 is archived, still searchable, kept out of the
prompt; (3) long-term knowledge (`ltm.ts`) with categories decision/pattern/preference/architecture/gotcha,
confidence 0-1, max 1200 chars, written by an LLM curator plus regex extraction, exportable to a git-friendly
`.lore.md`. `gradient.ts` picks one of four context layers per request using real token counts and model price.
Retrieval is a `recall` tool: BM25 + RRF, session-affinity boost, local Nomic embeddings. Scoping is a `project_id`
plus a `cross_project` flag. Eval suite under `packages/core/eval/`. Not described: encryption at rest, secret
redaction, access rules. Team sync is "coming soon".

**Mastra Observational Memory (OM).** Part of a TypeScript agent framework. Observer: when unobserved messages
pass ~30k tokens, a background model writes dated, prioritised observations (5-40x smaller). Reflector: when the log
passes ~40k tokens it rewrites the whole log, compressing old entries harder. Context = recent messages +
observations + reflections, as an append-only stable prefix, so provider prompt cache hits are reported at 97-99%
(vendor claim). Buffering ahead of the threshold, a blocking fallback, and one retry on context overflow. Storage is
a pluggable adapter (LibSQL, Postgres, ...). Scope is per thread by default; resource scope is deprecated because it
leaks work between threads. Optional `recall` tool links observations back to raw messages; optional vector search.
Lore's README credits Mastra's observer/reflector and says timestamped text logs beat structured JSON.

**Cimcime** (`docs/memory.md`, `src/cimcime/memory.py`, `docs/memory-eval.md`). Deterministic checkpoint-and-rotate:
verbatim zlib transcript archive plus a rule-built handoff at Stop (every ~50k tokens) and PreCompact; a <=3k-token
brief at SessionStart, every line citing its row. Search is FTS5 BM25 plus optional Ollama embeddings fused by RRF.
Sensitive scope (`camondo`) is excluded unless asked by name, stored text is wrapped as untrusted, 365-day
retention, WAL for concurrent hooks. Retrieval changes are gated by a pre-registered eval (`eval-memory`, CIs,
SHA-pinned fixture). No model writes summaries yet; PostCompact's `compact_summary` is a free model-written summary
not yet stored.

## Comparison

| Aspect | Lore | Mastra OM | Cimcime | Medici need |
|---|---|---|---|---|
| Summaries | LLM, two generations, archive kept | LLM observer + reflector | rules only | cited, reproducible |
| Cache awareness | cost-aware layer choice | stable prefix, idle activation | brief at session start | cost per tenant |
| Retrieval | BM25+vec RRF, recall tool | recall tool, optional vec | BM25+vec RRF | filter before ranking |
| Isolation | project_id + flag | thread (resource scope discouraged) | scope string, fail-closed | tenant RLS + policy |
| Provenance | links to raw rows | links to messages | cites row ids | mandatory |
| Eval | open eval suite | not seen **[unverified]** | pre-registered gates | leak suite, CI gate |
| Trust of stored text | not described | not described | untrusted wrapper | untrusted |

## Adopt / avoid for Cimcime

Adopt: (1) generational compaction with archived originals (Lore gen-0/gen-1): keeps recall while shrinking the
brief, and fits our verbatim archive; (2) store `PostCompact.compact_summary` (already planned, zero cost);
(3) Lore's idea that distilled text is dated plain text, not JSON; (4) idle-time or threshold-triggered background
summarisation, not per-turn; (5) a confidence field and a dedup guard on long-term pins.
Avoid: a proxy in the request path (Lore) since our hooks fail open and cannot break a session; LLM curators writing
long-term knowledge with no eval gate (our ADR-0017 discipline is stronger than anything seen in either repo);
resource-wide shared memory (Mastra itself deprecated it); sending raw owner text to a hosted summariser without the
scope check (camondo must never reach one).

## Adopt / avoid for Medici

Medici needs tenant isolation, filter-before-retrieval and auditability (`~/Projects/medici/docs/PLAN.md`: RLS on
`tenant_id`, Cerbos plan to SQL `WHERE` in the same statement as the vector search, "no retrieve top-k then drop
forbidden", every retrieval traced with doc ids and policy decision ids). Neither repo meets this: both are
single-user, local SQLite, scoped by project or thread tags enforced in application code, with no policy engine and
no documented leak testing **[unverified for source code]**. Mastra's pluggable Postgres storage could host tables
but its tenant model is not documented on the pages read. Medici should treat both as pattern sources only:
- Adopt: observation/reflection as a compaction pattern for tenant conversation history, but run per tenant and per
  principal, and store the derived summary with the labels of the most restrictive source it covers (a summary of
  `restricted` rows is `restricted`; labels may only be raised, per PLAN.md).
- Adopt: observation-to-raw-message links (needed for citations and audit).
- Avoid: any cross-thread or cross-project recall by default; any summary shared across principals; caches keyed
  without tenant and policy version.
- Avoid: gist-level "knowledge" entries curated by an LLM from mixed-sensitivity data (laundering path around
  filter-before-retrieval).

## Licences

Lore: FSL-1.1-Apache-2.0 (fair source: use allowed, competing commercial use barred for two years, then Apache 2.0;
exact terms **[unverified]**, read the LICENSE file before any reuse). Do not copy its code into Medici, which is
to be sold; reimplement ideas only. Mastra: Apache-2.0 for the core; anything under `ee/` is source-available under
the Mastra Enterprise License and needs a licence for production. Whether OM itself sits under `ee/`
**[unverified]**. Ideas are not copyrightable, but check before taking code, prompts (`prompt.ts` in Lore) included.

## Follow-ups (priority order, estimates in agent-hours)

1. Store `PostCompact.compact_summary` as a summary row (agent-trust, scoped, indexed) with a test and an
   eval-fixture case; no new model call. 1.5 h.
2. Read the actual source (`temporal.ts`, `distillation.ts`, observer prompts, Mastra OM package) in a sandboxed
   reading session to verify this document's second-hand claims, then amend it. 2 h.
3. Cimcime slice: gen-1 rolling summaries over archived handoffs, gated by `eval-memory` on the owner gold set
   (scope check before any hosted model; local Ollama first). 5 h (blocked on the owner gold set).
4. Medici: add a "derived-memory label inheritance" requirement and a leak-test case (summary of restricted rows
   must not surface to a lower principal) to PLAN.md section on leak suite. 1 h.
5. Medici verification pass add-on: measure filtered hybrid (BM25 + vector RRF) recall in the same Postgres
   statement, since both repos fuse keyword and vector and Medici's PoC currently measures vector only.
   2 h, inside the planned [V] pass.
