#!/usr/bin/env bash
# run_panel.sh — Start Hermes + Codex ACP agents (idempotent), then run the orchestrator.
#
# Usage:
#   bash run_panel.sh --task <name> --mode <mode> --prompt "..." [OPTIONS]
#
# Options:
#   --files "f1 f2"           Files to include as context
#   --hermes-role <name>      Hermes agent persona (default: reads hermes_role file, else tim-architect-qa)
#   --codex-role <name>       Codex agent persona  (default: julia-tester-expert)
#
# Modes: arch | code | review | cross | summarize | handoff
#
# Available roles: see roles/ directory (name = filename without .md)
set -euo pipefail

SKILL_DIR="$(cd "$(dirname "$0")" && pwd)"
ACP_PKG="$HOME/working/acp/python/"
UV="$HOME/.local/bin/uv"
UV_RUN="$UV run --python 3.11 --with $ACP_PKG"

TASK="default"
MODE="review"
PROMPT=""
FILES=""
HERMES_ROLE=""
CODEX_ROLE=""
ROLES_DIR=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --task)         TASK="$2";         shift 2 ;;
        --mode)         MODE="$2";         shift 2 ;;
        --prompt)       PROMPT="$2";       shift 2 ;;
        --files)        FILES="$2";        shift 2 ;;
        --hermes-role)  HERMES_ROLE="$2";  shift 2 ;;
        --codex-role)   CODEX_ROLE="$2";   shift 2 ;;
        --roles-dir)    ROLES_DIR="$2";    shift 2 ;;
        *) echo "[!] Unknown argument: $1"; exit 1 ;;
    esac
done

if [[ -z "$PROMPT" ]] && [[ "$MODE" != "summarize" ]] && [[ "$MODE" != "handoff" ]]; then
    echo "[!] --prompt is required (except for --mode summarize or --mode handoff)"
    exit 1
fi

# Session directory — relative to CWD (the repo being reviewed)
SESSION_DIR="$(pwd)/_out/agent-sessions/$TASK"
mkdir -p "$SESSION_DIR"

export HERMES_SESSION_FILE="$SESSION_DIR/hermes_session_id"
export CODEX_SESSION_FILE="$SESSION_DIR/codex_session_id"

# Resolve hermes role: flag > saved hermes_role file > first role in dir > default
if [[ -z "$HERMES_ROLE" ]]; then
    ROLE_FILE="$SESSION_DIR/hermes_role"
    if [[ -f "$ROLE_FILE" ]] && [[ -s "$ROLE_FILE" ]]; then
        HERMES_ROLE="$(cat "$ROLE_FILE")"
    else
        HERMES_ROLE="tim-architect-qa"
    fi
fi

# Resolve codex role default if not set
if [[ -z "$CODEX_ROLE" ]]; then
    CODEX_ROLE="julia-tester-expert"
fi

HERMES_STARTED=0
CODEX_STARTED=0

# ── No-agent modes: summarize + handoff ─────────────────────────────────────
if [[ "$MODE" == "summarize" ]] || [[ "$MODE" == "handoff" ]]; then
    $UV_RUN --with httpx python "$SKILL_DIR/orchestrator.py" \
        --task "$TASK" --mode "$MODE"
    exit $?
fi

# ── Start Hermes agent (port 8003) ──────────────────────────────────────────
if curl -s --max-time 1 "http://localhost:8003/agents" >/dev/null 2>&1; then
    echo "[=] Hermes agent already running on port 8003"
else
    echo "[+] Starting Hermes agent (port 8003)..."
    HERMES_SESSION_FILE="$HERMES_SESSION_FILE" \
        $UV_RUN python "$SKILL_DIR/agents/hermes_agent.py" &
    echo $! > /tmp/hermes_panel_agent.pid
    HERMES_STARTED=1
fi

# ── Start Codex agent (port 8004) ───────────────────────────────────────────
if curl -s --max-time 1 "http://localhost:8004/agents" >/dev/null 2>&1; then
    echo "[=] Codex agent already running on port 8004"
else
    echo "[+] Starting Codex agent (port 8004)..."
    CODEX_SESSION_FILE="$CODEX_SESSION_FILE" \
        $UV_RUN python "$SKILL_DIR/agents/codex_agent.py" &
    echo $! > /tmp/codex_panel_agent.pid
    CODEX_STARTED=1
fi

cleanup() {
    echo ""
    echo "[+] Stopping agents started by this run..."
    if [[ $HERMES_STARTED -eq 1 ]]; then
        kill "$(cat /tmp/hermes_panel_agent.pid 2>/dev/null)" 2>/dev/null || true
    fi
    if [[ $CODEX_STARTED -eq 1 ]]; then
        kill "$(cat /tmp/codex_panel_agent.pid 2>/dev/null)" 2>/dev/null || true
    fi
}
trap cleanup EXIT INT TERM

# Wait for newly started agents to be ready (retry loop, max 20s)
if [[ $HERMES_STARTED -eq 1 ]] || [[ $CODEX_STARTED -eq 1 ]]; then
    echo "[+] Waiting for agents to start..."
    for i in {1..20}; do
        HERMES_OK=1; CODEX_OK=1
        [[ $HERMES_STARTED -eq 1 ]] && ! curl -s --max-time 1 "http://localhost:8003/agents" >/dev/null 2>&1 && HERMES_OK=0
        [[ $CODEX_STARTED -eq 1 ]]  && ! curl -s --max-time 1 "http://localhost:8004/agents" >/dev/null 2>&1 && CODEX_OK=0
        if [[ $HERMES_OK -eq 1 ]] && [[ $CODEX_OK -eq 1 ]]; then
            echo "[+] Agents ready (${i}s)"
            break
        fi
        sleep 1
    done
fi

# ── Run orchestrator ─────────────────────────────────────────────────────────
ROLES_DIR_ARG=()
if [[ -n "$ROLES_DIR" ]]; then
    ROLES_DIR_ARG=(--roles-dir "$ROLES_DIR")
fi

FILES_ARG=()
if [[ -n "$FILES" ]]; then
    FILES_ARG=(--files "$FILES")
fi

$UV_RUN --with httpx python "$SKILL_DIR/orchestrator.py" \
    --task          "$TASK" \
    --mode          "$MODE" \
    --prompt        "$PROMPT" \
    --hermes-role   "$HERMES_ROLE" \
    --codex-role    "$CODEX_ROLE" \
    "${ROLES_DIR_ARG[@]}" \
    "${FILES_ARG[@]}"
