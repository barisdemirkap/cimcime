---
status: proposed
---

# REA (morluto/rea) is a research reference, and any hands-on use stays off the primary host

REA (`rea-agents` on npm, MIT) is a CLI and MCP server that lets agents reverse engineer applications
and binaries through Ghidra, IDA, Hopper, Frida, browser capture and similar tools. Queue item 133
(decision 649) asked whether it belongs in this system. The supply-chain review
(`rea-supply-chain-review.md`) found an install-time-clean package with SLSA provenance. It also
found that the tool runs with full host permissions, executes and instruments untrusted targets, has
one maintainer behind fast major releases, reports implausible popularity numbers, and by default
registers itself in `~/.claude.json` and `~/.claude/skills` for every Claude Code session.

## Decision

1. **Where it fits.** REA is source material for two places:
   - The **Integration & Enterprise Systems** category (legacy-systems and last-mile integration
     topics). Use it as a worked example of how agents recover behaviour from systems with no docs or
     source, such as old binaries, Electron apps and undocumented network protocols. That is a real
     FDE situation when a client's system of record has no API.
   - **Competitor and adjacent-product analysis.** Its agent-facing patterns are worth studying and
     citing, not copying: a setup plan that needs approval before writing, multi-client MCP
     registration with backups, a `doctor` readiness check, and evidence pages as tool output.
2. **No install on the primary host.** REA is not installed, and its MCP or skill is not registered,
   in the Mac mini's primary account or in the default Claude Code profile.
3. **Trials are isolated.** Any hands-on trial (step 2) runs in a disposable VM or a separate OS
   account (ADR-0015). It is pinned to an exact version, preceded by tarball inspection and
   `npm audit signatures`, installed with `--ignore-scripts --omit=optional` unless Frida is needed,
   registered only under a throwaway `CLAUDE_CONFIG_DIR`, and uses the stdio transport only (never
   the unauthenticated HTTP MCP).
4. **Targets need authorization.** It is used only on software we own or have written client
   authorization to analyse.
5. **Escalation.** Proposing REA as a permanent tool on the primary host counts as a significant
   decision and goes to a board review (ADR-0013) with a fresh supply-chain check of the version
   proposed.

## Consequences

- Our agents get the research value (patterns, vocabulary, legacy-integration examples) at zero
  install risk.
- The approval hook (ADR-0016) keeps its current tool surface. No new globally registered MCP
  server appears in every session.
- A real client need for binary-level reverse engineering costs a VM setup first. We accept that
  cost.
- Popularity metrics for this repo are not used as a trust signal.
