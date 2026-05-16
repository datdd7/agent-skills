---
name: axel-multi-agent-cowork
description: >
  3-dev review panel for ai_dev_hub project.
  PO (user) + Dev (Axel/Claude Code) + Dev (Hermes, architect role) + Dev (Codex, implementer role).
  Use for architecture review, code review, prompt review, or design validation.
user-invocable: true
argument-hint: "[mode] [task-name] [files...]"
---

# axel-multi-agent-cowork — ai_dev_hub Project Panel

## Panel Setup

| Agent | Role | Persona loaded from |
| --- | --- | --- |
| **You (PO)** | Product Owner — provides requirements, accepts/rejects output | Human in the loop |
| **Claude Code (Axel)** | Dev implementing + orchestrating | This conversation |
| **Hermes** (port 8003) | Dev reviewing architecture & design | `roles/dev-architect.md` |
| **Codex** (port 8004) | Dev reviewing implementation & code quality | `roles/dev-implementer.md` |

**Project context:** ai_dev_hub — the Axel AI agent development platform (skills, workflows, MCP, multi-agent panel).

---

## Paths

```
SKILL_DIR:     {project-root}/.claude/skills/axel-multi-agent-cowork/
ROLES_DIR:     {project-root}/.claude/skills/axel-multi-agent-cowork/roles/
SESSION_STATE: {project-root}/_out/agent-sessions/<task-name>/
```

---

## On Activation

Parse `$ARGUMENTS`: `[mode] [task-name] [file1 file2 ...]`

- `mode` — `arch` | `code` | `review` | `cross` | `summarize` | `handoff` (default: `review`)
- `task-name` — session slug, e.g. `panel-skill-design` (default: `default`)
- `file1 file2 ...` — optional files to include as context

**Step 1 — Cold-start check** (existing task):

```bash
cat {project-root}/_out/agent-sessions/<task-name>/handoff.md   # if exists
```

**Step 2 — Hermes session check** (skip for `summarize`/`handoff` modes):

```bash
cat {project-root}/_out/agent-sessions/<task-name>/hermes_session_id
```

If missing → init Hermes with dev-architect role:

```bash
bash {project-root}/.claude/skills/axel-multi-agent-cowork/init_hermes.sh <task-name> \
  --role dev-architect \
  --roles-dir {project-root}/.claude/skills/axel-multi-agent-cowork/roles
```

**Step 3 — Run panel:**

```bash
bash {project-root}/.claude/skills/axel-multi-agent-cowork/run_panel.sh \
  --task <task-name> \
  --mode <mode> \
  --prompt "<review topic>" \
  --hermes-role dev-architect \
  --codex-role  dev-implementer \
  --roles-dir   {project-root}/.claude/skills/axel-multi-agent-cowork/roles \
  [--files "<file1> <file2>"]
```

**Step 4 — Read results and synthesize for the PO:**

```bash
cat {project-root}/_out/agent-sessions/<task-name>/hermes_last.md
cat {project-root}/_out/agent-sessions/<task-name>/codex_last.md
```

Summarize findings for the PO: conflicts between reviewers, [CRITICAL]/[MAJOR] items, recommended actions.

---

## Modes

| Mode | What runs | When to use |
| --- | --- | --- |
| `arch` | Hermes (dev-architect) only | Early design — skill/workflow structure, L0-L4, prompt design |
| `code` | Codex (dev-implementer) only | After implementation — Python/bash/YAML quality |
| `review` | Both independent | Standard review — get both perspectives |
| `cross` | Both + cross-share + synthesis | Complex decisions — agents challenge each other |
| `summarize` | None | context.md getting long (≥120 lines) |
| `handoff` | None | Ending a session, generate next-session doc |

---

## Custom Roles for This Project

Roles live in `.claude/skills/axel-multi-agent-cowork/roles/`.
Add any `.md` file → available immediately via `--hermes-role`/`--codex-role`.

| Role file | Persona |
| --- | --- |
| `dev-architect.md` | AI systems architect — L0-L4, skill design, prompt architecture |
| `dev-implementer.md` | Senior implementer — Python/bash/YAML code quality |

---

## Example Invocations

### Review a new skill design (arch only)
```bash
bash {project-root}/.claude/skills/axel-multi-agent-cowork/run_panel.sh \
  --task panel-skill-design \
  --mode arch \
  --hermes-role dev-architect \
  --codex-role  dev-implementer \
  --roles-dir   {project-root}/.claude/skills/axel-multi-agent-cowork/roles \
  --prompt "Review the multi-agent-cowork skill design: role system, template separation, session persistence" \
  --files "{project-root}/.claude/skills/axel-multi-agent-cowork/SKILL.md"
```

### Code review before commit (code only)
```bash
bash {project-root}/.claude/skills/axel-multi-agent-cowork/run_panel.sh \
  --task panel-skill-design \
  --mode code \
  --hermes-role dev-architect \
  --codex-role  dev-implementer \
  --roles-dir   {project-root}/.claude/skills/axel-multi-agent-cowork/roles \
  --prompt "Review orchestrator.py: role loading, prompt assembly, async mode functions" \
  --files "{project-root}/.claude/skills/axel-multi-agent-cowork/orchestrator.py"
```

### Full cross-review before PR
```bash
bash {project-root}/.claude/skills/axel-multi-agent-cowork/run_panel.sh \
  --task panel-skill-design \
  --mode cross \
  --hermes-role dev-architect \
  --codex-role  dev-implementer \
  --roles-dir   {project-root}/.claude/skills/axel-multi-agent-cowork/roles \
  --prompt "Cross-review: role-based panel system — design integrity + implementation quality" \
  --files "{project-root}/.claude/skills/axel-multi-agent-cowork/orchestrator.py \
           {project-root}/.claude/skills/axel-multi-agent-cowork/run_panel.sh"
```

---

## Integrating PO Feedback

After reading hermes_last.md and codex_last.md:

1. Present [CRITICAL] and [MAJOR] items to PO concisely
2. PO decides: fix / defer / accept as trade-off
3. Fix accepted items, then re-run `--mode review` to confirm
4. Run `--mode handoff` before ending session

To get second opinion on a specific concern:
```bash
bash {project-root}/.claude/skills/axel-multi-agent-cowork/run_panel.sh \
  --task panel-skill-design \
  --mode arch \
  --hermes-role dev-architect \
  --roles-dir   {project-root}/.claude/skills/axel-multi-agent-cowork/roles \
  --prompt "Codex flagged: [paste concern]. Do you agree? What's the architectural fix?"
```

---

## Session Handoff

```bash
# End session
bash {project-root}/.claude/skills/axel-multi-agent-cowork/run_panel.sh \
  --task <task-name> --mode handoff

# Next session: read handoff first
cat {project-root}/_out/agent-sessions/<task-name>/handoff.md
```
