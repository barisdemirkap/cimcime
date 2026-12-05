# forward-deployed-engineer

## Agent skills

### Issue tracker

Issues live as GitHub Issues on this repo (`gh` CLI). See `docs/agents/issue-tracker.md`.

### Triage labels

Default canonical vocabulary: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context layout: `GLOSSARY.md` + `docs/adr/` at the repo root. See `docs/agents/domain.md`.

## First-time setup

If `cimcime` is not installed, or `cimcime doctor` fails, offer to walk the user through setup step
by step: `docs/WINDOWS-SETUP.md` on Windows; on macOS/Linux the README's Quick start (`install.sh`,
then `gh auth login`, `cimcime init`, `cimcime doctor`). Explain each tool in plain words and ask
before every install or account change. Never use Administrator/sudo, never change system policy,
and never widen permissions (see `docs/PERMISSIONS.md`; `scripts/apply-permissions.sh` is the owner's
always-on profile, not for normal users).
