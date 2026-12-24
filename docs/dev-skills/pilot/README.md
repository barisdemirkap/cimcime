# Developer-skills pilot

Measures whether the skills in `.claude/skills/{web-endpoint-hardening,failure-paths,ops-scripts}`
change what a `worker`-like session produces. Design and rollout: `docs/agents/dev-skills.md`.

- `criteria.md` - question, method, criteria and decision rule, committed before the runs.
- `tasks/<task>/{fixture/, prompt.md, check.py}` - what the session gets, and the hidden check.
- `run_pilot.py`, `grade.py` - runner and blind grader. Run them only by hand, in a directory
  outside any checkout; they start `claude -p` sessions and spend tokens. CI does not run them.
- `results.md` - raw counts and the decision per skill.

The checks need a Python with `fastapi`, `httpx`, `python-multipart`, `pytest` and `pyyaml`.
