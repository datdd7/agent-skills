"""
Multi-Agent Panel Orchestrator
Roles are loaded dynamically from roles/*.md — not hardcoded into agent or template files.

Usage:
    python orchestrator.py --task <name> --mode <mode> --prompt "..." [OPTIONS]

Options:
    --hermes-role <name>   Role file for Hermes agent (default: tim-architect-qa)
    --codex-role  <name>   Role file for Codex agent  (default: julia-tester-expert)
    --files "f1 f2"        Files to include as context

Modes:
    arch      — Hermes only
    code      — Codex only
    review    — Both agents, independent
    cross     — Both + cross-share pass 2 + Hermes synthesis
    summarize — Distill context.md → context_summary.md (no agents)
    handoff   — Generate session handoff doc (no agents)

Role files: roles/<name>.md — define the agent persona injected before every prompt.
"""
import argparse
import asyncio
import sys
import textwrap
from datetime import datetime, timezone
from pathlib import Path

import httpx

HERMES_URL = "http://localhost:8003"
CODEX_URL  = "http://localhost:8004"
TIMEOUT    = 600.0
_DEFAULT_ROLES_DIR = Path(__file__).parent / "roles"

# Overridable at runtime via --roles-dir (set in main())
ROLES_DIR: Path = _DEFAULT_ROLES_DIR


# ── Helpers ──────────────────────────────────────────────────────────────────

def _session_dir(task: str) -> Path:
    return Path.cwd() / "_out" / "agent-sessions" / task


def _load_role(name: str) -> str:
    """Load role definition from roles/<name>.md. Returns empty string if not found."""
    p = ROLES_DIR / f"{name}.md"
    if not p.exists():
        available = [f.stem for f in sorted(ROLES_DIR.glob("*.md"))] if ROLES_DIR.exists() else []
        print(f"[!] Role file not found: {p}")
        if available:
            print(f"    Available roles: {', '.join(available)}")
        return ""
    return p.read_text(encoding="utf-8").strip()


def _build_prompt(role: str, template: str, ctx_prompt: str) -> str:
    """Assemble: [role] + [template] + [context+prompt]."""
    parts = [p for p in (role, template, ctx_prompt) if p]
    return "\n\n".join(parts)


def _load_files(file_list: list[str]) -> str:
    parts = []
    for f in file_list:
        p = Path(f)
        if not p.exists():
            parts.append(f"=== FILE: {f} === (NOT FOUND)\n")
            continue
        content = p.read_text(errors="replace")
        lines = content.splitlines()
        if len(lines) > 200:
            content = "\n".join(lines[:200]) + f"\n... [truncated, {len(lines) - 200} more lines]"
        parts.append(f"=== FILE: {f} ===\n{content}\n")
    return "\n".join(parts) if parts else ""


async def _call_agent(client: httpx.AsyncClient, base_url: str, agent_name: str, prompt: str) -> str:
    payload = {
        "agent_name": agent_name,
        "input": [{"role": "user", "parts": [{"content": prompt, "content_type": "text/plain"}]}],
    }
    resp = await client.post(f"{base_url}/runs", json=payload, timeout=TIMEOUT)
    resp.raise_for_status()
    data = resp.json()
    if data.get("status") == "failed":
        return f"[ERROR] {data.get('error', {}).get('message', 'unknown error')}"
    texts = [
        part["content"]
        for msg in data.get("output", [])
        for part in msg.get("parts", [])
        if part.get("content")
    ]
    return "\n".join(texts) if texts else "(empty response)"


async def _check_agent(client: httpx.AsyncClient, url: str, name: str) -> bool:
    try:
        r = await client.get(f"{url}/agents", timeout=5.0)
        return any(a["name"] == name for a in r.json().get("agents", []))
    except Exception:
        return False


def _sep(title: str = "", width: int = 78) -> None:
    pad = max(0, width - len(title) - 4) if title else 0
    if title:
        print(f"\n{'=' * 2} {title} {'=' * pad}\n")
    else:
        print("\n" + "=" * width + "\n")


def _append_context(session_dir: Path, section: str, content: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    entry = f"\n## {section} — {ts}\n\n{content}\n"
    with (session_dir / "context.md").open("a", encoding="utf-8") as f:
        f.write(entry)


def _write_atomic(path: Path, content: str) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


def _load_template(name: str) -> str:
    p = Path(__file__).parent / "templates" / name
    return p.read_text() if p.exists() else ""


CONTEXT_SUMMARY_LINES = 60   # max lines injected into agent prompts
CONTEXT_SUMMARIZE_THRESHOLD = 120  # auto-trigger summarize when context.md exceeds this


def _inject_context(session_dir: Path, prompt: str) -> str:
    """Prepend shared context into prompt.

    Priority:
      1. context_summary.md — distilled by 'summarize' mode (bounded, always preferred)
      2. context.md last CONTEXT_SUMMARY_LINES lines — raw truncation fallback

    If neither exists, prompt is returned unchanged.
    """
    # Prefer distilled summary if available
    summary_file = session_dir / "context_summary.md"
    if summary_file.exists():
        content = summary_file.read_text(errors="replace").strip()
        if content:
            return (
                "=== SHARED PANEL CONTEXT (distilled decisions) ===\n"
                f"{content}\n"
                "=== END SHARED CONTEXT ===\n\n"
                f"{prompt}"
            )

    # Fallback: raw truncation of context.md
    ctx_file = session_dir / "context.md"
    if not ctx_file.exists():
        return prompt
    content = ctx_file.read_text(errors="replace").strip()
    if not content:
        return prompt
    lines = content.splitlines()
    if len(lines) > CONTEXT_SUMMARY_LINES:
        content = "... [earlier context truncated — run --mode summarize to distill] ...\n" + \
                  "\n".join(lines[-CONTEXT_SUMMARY_LINES:])
    return (
        "=== SHARED PANEL CONTEXT (recent decisions) ===\n"
        f"{content}\n"
        "=== END SHARED CONTEXT ===\n\n"
        f"{prompt}"
    )


def _needs_summarize(session_dir: Path) -> bool:
    """Return True if context.md is long enough to warrant summarization."""
    ctx_file = session_dir / "context.md"
    if not ctx_file.exists():
        return False
    return len(ctx_file.read_text(errors="replace").splitlines()) >= CONTEXT_SUMMARIZE_THRESHOLD


async def mode_summarize(session_dir: Path) -> None:
    """Distill context.md → context_summary.md using claude CLI.

    Produces a bounded summary that _inject_context() will prefer over raw context.md.
    Previous summary is preserved as context_summary.bak.md.
    """
    ctx_file = session_dir / "context.md"
    if not ctx_file.exists() or not ctx_file.read_text().strip():
        print("[!] context.md is empty — nothing to summarize.")
        return

    raw = ctx_file.read_text(errors="replace")
    summarize_prompt = (
        "You are summarizing accumulated decisions from a multi-agent review panel: "
        "Tim (Software Architect + QA, 20yr) and Julia (Tester Expert, 20yr), "
        "both proficient in ASPICE, AGILE, SCRUM, and V-Model.\n\n"
        "Rules:\n"
        "- Extract and preserve ALL [CRITICAL] and [MAJOR] issues — do not drop any\n"
        "- Compress [MINOR] issues into bullet groups by topic\n"
        "- Preserve final decisions and agreed-upon directions\n"
        "- Remove redundancy: if Tim and Julia said the same thing, write it once\n"
        "- Output format: markdown, max 50 lines\n"
        "- Do NOT add commentary — only distilled facts and decisions\n\n"
        f"=== FULL CONTEXT TO SUMMARIZE ===\n{raw}\n=== END ==="
    )

    _sep("Summarizing context.md → context_summary.md")
    print(f"Input:  {len(raw.splitlines())} lines")

    # Backup previous summary
    summary_file = session_dir / "context_summary.md"
    if summary_file.exists():
        summary_file.rename(session_dir / "context_summary.bak.md")

    proc = await asyncio.create_subprocess_exec(
        "claude", "-p", summarize_prompt, "--dangerously-skip-permissions",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120.0)

    if proc.returncode != 0:
        err = stderr.decode(errors="replace").strip()
        print(f"[!] claude summarize failed: {err}")
        # Restore backup
        bak = session_dir / "context_summary.bak.md"
        if bak.exists():
            bak.rename(summary_file)
        return

    summary = stdout.decode(errors="replace").strip()
    _write_atomic(summary_file, summary)

    output_lines = len(summary.splitlines())
    print(f"Output: {output_lines} lines  (saved to context_summary.md)")
    print(f"Ratio:  {len(raw.splitlines())} → {output_lines} lines "
          f"({100 * output_lines // max(1, len(raw.splitlines()))}% of original)\n")
    print(summary)


async def mode_handoff(session_dir: Path) -> None:
    """Generate a structured session handoff document for the next session.

    Unlike mode_summarize() (which produces a compact injectable summary),
    this produces a human-readable handoff doc that Claude Code can read at the
    START of the next session to cold-start with full context.

    Inspired by mattpocock/handoff skill approach:
    - References artifacts by path (no content duplication)
    - Structured sections: task, artifacts, decisions, open issues, next-session recs
    - Saved to session_dir/handoff.md
    """
    ctx_file = session_dir / "context.md"
    hermes_file = session_dir / "hermes_last.md"
    codex_file  = session_dir / "codex_last.md"

    if not ctx_file.exists() or not ctx_file.read_text().strip():
        print("[!] context.md is empty — nothing to generate handoff from.")
        return

    raw_ctx = ctx_file.read_text(errors="replace")

    # Collect auxiliary snippets — tails only (avoid blowing context)
    def _tail(p: Path, n: int = 60) -> str:
        if not p.exists():
            return "(not available)"
        lines = p.read_text(errors="replace").splitlines()
        return "\n".join(lines[-n:]) if len(lines) > n else p.read_text(errors="replace")

    hermes_snippet = _tail(hermes_file)
    codex_snippet  = _tail(codex_file)

    task_name = session_dir.name
    now_str   = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    handoff_prompt = (
        "You are generating a structured HANDOFF document for a 3-persona review panel session.\n"
        "Panel: Axel (Dev, Claude Code), Tim (Software Architect+QA, Hermes), Julia (Tester Expert, Codex).\n"
        "The handoff will be read by Axel (Claude Code) at the START of the NEXT session to resume work without re-reading raw logs.\n\n"
        "IMPORTANT RULES:\n"
        "- NEVER copy file content verbatim — reference files by path only\n"
        "- Decisions and issues must be concrete, not vague ('fix null check in queue.c:42', not 'improve error handling')\n"
        "- Next Session section must be actionable ordered steps, not wishful thinking\n"
        "- Total output must be readable in <2 minutes. Aim for 60–90 lines max.\n\n"
        f"SESSION: {task_name}\n"
        f"GENERATED: {now_str}\n"
        f"CONTEXT FILE: {ctx_file}\n"
        f"HERMES LAST OUTPUT FILE: {hermes_file}\n"
        f"CODEX LAST OUTPUT FILE: {codex_file}\n\n"
        "=== ACCUMULATED CONTEXT (context.md) ===\n"
        f"{raw_ctx}\n"
        "=== END CONTEXT ===\n\n"
        "=== LAST HERMES OUTPUT (tail) ===\n"
        f"{hermes_snippet}\n"
        "=== END HERMES ===\n\n"
        "=== LAST CODEX OUTPUT (tail) ===\n"
        f"{codex_snippet}\n"
        "=== END CODEX ===\n\n"
        "Now produce a handoff document in this EXACT format:\n\n"
        "```markdown\n"
        f"# Panel Session Handoff — {task_name} — {now_str}\n\n"
        "## What Was Being Reviewed\n"
        "[1–3 sentences: what design/code/problem was under review and why]\n\n"
        "## Key Artifacts\n"
        "| Path | Purpose |\n"
        "| --- | --- |\n"
        "| path/to/file | one-line description |\n\n"
        "## Decisions Made\n"
        "- [DECISION] ...\n\n"
        "## Open Issues (unresolved)\n"
        "- [CRITICAL] description — (Tim|Julia|Both)\n"
        "- [MAJOR] description — (Tim|Julia|Both)\n\n"
        "## Panel Verdicts\n"
        "- **Tim (Architect+QA)**: [one sentence summary of design/QA position]\n"
        "- **Julia (Tester Expert)**: [one sentence summary of test/verification position]\n\n"
        "## Next Session — Ordered Steps\n"
        "1. [concrete action with file/function reference if applicable]\n"
        "2. ...\n\n"
        "## Session Files\n"
        f"- Context log: `{ctx_file}`\n"
        f"- Last Tim (arch+QA) review: `{hermes_file}`\n"
        f"- Last Julia (test expert) review: `{codex_file}`\n"
        f"- Context summary: `{session_dir / 'context_summary.md'}`\n"
        "```\n\n"
        "Fill in each section using ONLY information from the context above. "
        "Do not invent issues or decisions not present in the logs."
    )

    _sep(f"Generating handoff doc → {session_dir / 'handoff.md'}")

    proc = await asyncio.create_subprocess_exec(
        "claude", "-p", handoff_prompt, "--dangerously-skip-permissions",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120.0)

    if proc.returncode != 0:
        err = stderr.decode(errors="replace").strip()
        print(f"[!] claude handoff generation failed: {err}")
        return

    raw_output = stdout.decode(errors="replace").strip()

    # Strip outer ```markdown fence if claude wrapped the output
    if raw_output.startswith("```"):
        lines = raw_output.splitlines()
        inner = []
        in_fence = False
        for line in lines:
            if line.startswith("```") and not in_fence:
                in_fence = True
                continue
            if line.startswith("```") and in_fence:
                in_fence = False
                continue
            if in_fence:
                inner.append(line)
        raw_output = "\n".join(inner).strip() if inner else raw_output

    handoff_file = session_dir / "handoff.md"
    _write_atomic(handoff_file, raw_output)

    output_lines = len(raw_output.splitlines())
    print(f"Saved:  {handoff_file}  ({output_lines} lines)\n")
    print(raw_output)


# ── Panel modes ───────────────────────────────────────────────────────────────

async def mode_arch(
    client: httpx.AsyncClient,
    session_dir: Path,
    prompt: str,
    hermes_role: str,
    codex_role: str,  # noqa: ARG001 — unused in arch mode, accepted for uniform signature
) -> None:
    if not await _check_agent(client, HERMES_URL, "hermes"):
        print("[!] Hermes (port 8003) not reachable. Is run_panel.sh running?")
        sys.exit(1)
    role = _load_role(hermes_role)
    tmpl = _load_template("arch_review.md")
    full = _build_prompt(role, tmpl, _inject_context(session_dir, prompt))
    _sep(f"Hermes [{hermes_role}] — Architecture Review")
    out = await _call_agent(client, HERMES_URL, "hermes", full)
    print(out)
    _write_atomic(session_dir / "hermes_last.md", out)
    _append_context(session_dir, f"Hermes [{hermes_role}] arch review", out)


async def mode_code(
    client: httpx.AsyncClient,
    session_dir: Path,
    prompt: str,
    hermes_role: str,  # noqa: ARG001
    codex_role: str,
) -> None:
    if not await _check_agent(client, CODEX_URL, "codex"):
        print("[!] Codex (port 8004) not reachable. Is run_panel.sh running?")
        sys.exit(1)
    role = _load_role(codex_role)
    tmpl = _load_template("code_review.md")
    full = _build_prompt(role, tmpl, _inject_context(session_dir, prompt))
    _sep(f"Codex [{codex_role}] — Code Review")
    out = await _call_agent(client, CODEX_URL, "codex", full)
    print(out)
    _write_atomic(session_dir / "codex_last.md", out)
    _append_context(session_dir, f"Codex [{codex_role}] code review", out)


async def mode_review(
    client: httpx.AsyncClient,
    session_dir: Path,
    prompt: str,
    hermes_role: str,
    codex_role: str,
) -> None:
    hermes_ok = await _check_agent(client, HERMES_URL, "hermes")
    codex_ok  = await _check_agent(client, CODEX_URL,  "codex")
    missing = [n for ok, n in [(hermes_ok, "Hermes:8003"), (codex_ok, "Codex:8004")] if not ok]
    if missing:
        print(f"[!] Agents not reachable: {', '.join(missing)}. Run run_panel.sh first.")
        sys.exit(1)

    h_role = _load_role(hermes_role)
    c_role = _load_role(codex_role)
    arch_t = _load_template("arch_review.md")
    code_t = _load_template("code_review.md")
    ctx_prompt = _inject_context(session_dir, prompt)

    _sep(f"Hermes [{hermes_role}] — Architecture Review")
    h_out = await _call_agent(client, HERMES_URL, "hermes",
                              _build_prompt(h_role, arch_t, ctx_prompt))
    print(h_out)
    _write_atomic(session_dir / "hermes_last.md", h_out)
    _append_context(session_dir, f"Hermes [{hermes_role}] review", h_out)

    _sep(f"Codex [{codex_role}] — Code Review")
    c_out = await _call_agent(client, CODEX_URL, "codex",
                              _build_prompt(c_role, code_t, ctx_prompt))
    print(c_out)
    _write_atomic(session_dir / "codex_last.md", c_out)
    _append_context(session_dir, f"Codex [{codex_role}] review", c_out)


async def mode_cross(
    client: httpx.AsyncClient,
    session_dir: Path,
    prompt: str,
    hermes_role: str,
    codex_role: str,
) -> None:
    hermes_ok = await _check_agent(client, HERMES_URL, "hermes")
    codex_ok  = await _check_agent(client, CODEX_URL,  "codex")
    missing = [n for ok, n in [(hermes_ok, "Hermes:8003"), (codex_ok, "Codex:8004")] if not ok]
    if missing:
        print(f"[!] Agents not reachable: {', '.join(missing)}. Run run_panel.sh first.")
        sys.exit(1)

    h_role = _load_role(hermes_role)
    c_role = _load_role(codex_role)
    arch_t = _load_template("arch_review.md")
    code_t = _load_template("code_review.md")
    ctx_prompt = _inject_context(session_dir, prompt)

    # Pass 1 — independent reviews
    _sep(f"Pass 1 — Hermes [{hermes_role}]")
    h_out = await _call_agent(client, HERMES_URL, "hermes",
                              _build_prompt(h_role, arch_t, ctx_prompt))
    print(h_out)
    _write_atomic(session_dir / "hermes_last.md", h_out)
    _append_context(session_dir, f"Hermes [{hermes_role}] Pass 1", h_out)

    _sep(f"Pass 1 — Codex [{codex_role}]")
    c_out = await _call_agent(client, CODEX_URL, "codex",
                              _build_prompt(c_role, code_t, ctx_prompt))
    print(c_out)
    _write_atomic(session_dir / "codex_last.md", c_out)
    _append_context(session_dir, f"Codex [{codex_role}] Pass 1", c_out)

    # Pass 2 — cross-share
    _sep(f"Pass 2 — Hermes [{hermes_role}] responds to Codex")
    h2 = await _call_agent(client, HERMES_URL, "hermes",
        f"The other reviewer ({codex_role}) reviewed the same topic and said:\n\n{c_out}\n\n"
        f"Do you agree or disagree? Add implications they missed. Max 200 words."
    )
    print(h2)
    _append_context(session_dir, f"Hermes [{hermes_role}] Pass 2 (cross)", h2)

    _sep(f"Pass 2 — Codex [{codex_role}] responds to Hermes")
    c2 = await _call_agent(client, CODEX_URL, "codex",
        f"The other reviewer ({hermes_role}) reviewed the same topic and said:\n\n{h_out}\n\n"
        f"Do you agree or disagree? Add concerns they missed. Max 200 words."
    )
    print(c2)
    _append_context(session_dir, f"Codex [{codex_role}] Pass 2 (cross)", c2)

    # Synthesis — Hermes as final arbiter
    _sep(f"Synthesis — Hermes [{hermes_role}]")
    synthesis = await _call_agent(client, HERMES_URL, "hermes",
        f"Synthesize this panel review. Roles: Hermes={hermes_role}, Codex={codex_role}.\n"
        f"Produce:\n"
        f"1. **Agreed** — where both reviewers aligned\n"
        f"2. **Disagreed** — where perspectives differed + your final recommendation\n"
        f"3. **Decisions** — top 3 actionable conclusions\n\n"
        f"HERMES Pass 1:\n{h_out}\n\n"
        f"CODEX Pass 1:\n{c_out}\n\n"
        f"HERMES Pass 2:\n{h2}\n\n"
        f"CODEX Pass 2:\n{c2}\n\n"
        f"Max 250 words."
    )
    print(synthesis)
    _append_context(session_dir, f"Synthesis (Hermes={hermes_role})", synthesis)


# ── Entry point ───────────────────────────────────────────────────────────────

async def run_panel(
    task: str,
    mode: str,
    prompt: str,
    files: list[str],
    hermes_role: str = "tim-architect-qa",
    codex_role: str = "julia-tester-expert",
) -> None:
    session_dir = _session_dir(task)
    session_dir.mkdir(parents=True, exist_ok=True)

    # No-agent modes — run and return immediately
    if mode == "summarize":
        await mode_summarize(session_dir)
        return
    if mode == "handoff":
        await mode_handoff(session_dir)
        return

    file_ctx = _load_files(files)
    full_prompt = f"{prompt}\n\n{file_ctx}" if file_ctx else prompt

    _sep(f"PANEL  mode={mode}  task={task}  hermes={hermes_role}  codex={codex_role}")
    print(f"Prompt: {textwrap.shorten(prompt, 120)}")
    if files:
        print(f"Files:  {', '.join(files)}")

    # Auto-summarize if context is getting long (and no summary exists yet)
    summary_file = session_dir / "context_summary.md"
    if _needs_summarize(session_dir) and not summary_file.exists():
        print(f"[~] context.md exceeds {CONTEXT_SUMMARIZE_THRESHOLD} lines — auto-summarizing...")
        await mode_summarize(session_dir)
        print()

    async with httpx.AsyncClient() as client:
        if mode == "arch":
            await mode_arch(client, session_dir, full_prompt, hermes_role, codex_role)
        elif mode == "code":
            await mode_code(client, session_dir, full_prompt, hermes_role, codex_role)
        elif mode == "review":
            await mode_review(client, session_dir, full_prompt, hermes_role, codex_role)
        elif mode == "cross":
            await mode_cross(client, session_dir, full_prompt, hermes_role, codex_role)
        else:
            print(f"[!] Unknown mode: {mode}. Use: arch | code | review | cross | summarize | handoff")
            sys.exit(1)

    _sep("COMPLETE")
    print(f"Session : {session_dir}")
    print(f"Context : {session_dir / 'context.md'}")
    if summary_file.exists():
        print(f"Summary : {summary_file}")
    handoff_file = session_dir / "handoff.md"
    if handoff_file.exists():
        print(f"Handoff : {handoff_file}")


def main() -> None:
    global ROLES_DIR  # noqa: PLW0603

    # Pre-parse --roles-dir before building help text (roles list depends on it)
    _pre = argparse.ArgumentParser(add_help=False)
    _pre.add_argument("--roles-dir", default=None)
    _known, _ = _pre.parse_known_args()
    if _known.roles_dir:
        ROLES_DIR = Path(_known.roles_dir)

    available_roles = (
        ", ".join(f.stem for f in sorted(ROLES_DIR.glob("*.md")))
        if ROLES_DIR.exists() else "roles/ not found"
    )
    default_hermes = next(iter(ROLES_DIR.glob("*.md")), Path("tim-architect-qa.md")).stem if ROLES_DIR.exists() else "tim-architect-qa"
    default_codex  = list(ROLES_DIR.glob("*.md"))[1].stem if ROLES_DIR.exists() and len(list(ROLES_DIR.glob("*.md"))) > 1 else "julia-tester-expert"

    p = argparse.ArgumentParser(
        description=f"Multi-Agent Review Panel. Available roles: {available_roles}"
    )
    p.add_argument("--task",         default="default",     help="Task/session name")
    p.add_argument("--mode",         default="review",      choices=["arch", "code", "review", "cross", "summarize", "handoff"])
    p.add_argument("--prompt",       default="",            help="Review topic")
    p.add_argument("--files",        default="",            help="Space-separated file paths to review")
    p.add_argument("--hermes-role",  default=default_hermes, help=f"Hermes agent role. Choices: {available_roles}")
    p.add_argument("--codex-role",   default=default_codex,  help=f"Codex agent role. Choices: {available_roles}")
    p.add_argument("--roles-dir",    default=None,          help="Directory containing role .md files (default: roles/ next to this script)")
    args = p.parse_args()

    if args.roles_dir:
        ROLES_DIR = Path(args.roles_dir)

    if not args.prompt and args.mode not in ("summarize", "handoff"):
        p.error(f"--prompt is required for --mode {args.mode}")
    files = [f for f in args.files.split() if f] if args.files else []
    asyncio.run(run_panel(
        args.task, args.mode, args.prompt, files,
        hermes_role=args.hermes_role,
        codex_role=args.codex_role,
    ))


if __name__ == "__main__":
    main()
