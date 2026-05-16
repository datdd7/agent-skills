#!/usr/bin/env bash
# init_hermes.sh — One-time Hermes session initialization for a panel task.
#
# Usage: bash init_hermes.sh <task-name> [--role <name>] [--brief "custom brief text"]
#
#   --role <name>     Load persona brief from roles/<name>.md (default: tim-architect-qa)
#   --brief "..."     Override brief entirely with literal text
#
# Creates a persistent Hermes session non-interactively (no TTY needed).
# Session ID saved to: _out/agent-sessions/<task-name>/hermes_session_id
set -euo pipefail

SKILL_DIR="$(cd "$(dirname "$0")" && pwd)"
TASK="${1:-default}"
ROLE="tim-architect-qa"
BRIEF=""
ROLES_DIR="$SKILL_DIR/roles"

# Parse optional flags
shift || true
while [[ $# -gt 0 ]]; do
    case "$1" in
        --role)      ROLE="$2";      shift 2 ;;
        --brief)     BRIEF="$2";     shift 2 ;;
        --roles-dir) ROLES_DIR="$2"; shift 2 ;;
        *) echo "[!] Unknown argument: $1"; exit 1 ;;
    esac
done

SESSION_DIR="$(pwd)/_out/agent-sessions/$TASK"
SESSION_FILE="$SESSION_DIR/hermes_session_id"

mkdir -p "$SESSION_DIR"

if [[ -f "$SESSION_FILE" ]] && [[ -s "$SESSION_FILE" ]]; then
    EXISTING_ID="$(cat "$SESSION_FILE")"
    echo "[=] Hermes session already exists for task '$TASK':"
    echo "    Session ID: $EXISTING_ID"
    read -r -p "    Reinitialize? (y/N): " CONFIRM
    if [[ "${CONFIRM,,}" != "y" ]]; then
        echo "    Keeping existing session."
        exit 0
    fi
fi

# Load brief: --brief flag > role file > error
if [[ -z "$BRIEF" ]]; then
    ROLE_FILE="$ROLES_DIR/${ROLE}.md"
    if [[ ! -f "$ROLE_FILE" ]]; then
        echo "[!] Role file not found: $ROLE_FILE"
        echo "    Available roles in $ROLES_DIR:"
        ls "$ROLES_DIR/" 2>/dev/null | sed 's/\.md$//' | sed 's/^/      /' || echo "      (directory not found)"
        exit 1
    fi
    BRIEF="$(cat "$ROLE_FILE")"
    echo "[+] Loaded role: $ROLE ($ROLE_FILE)"
fi

echo "================================================================"
echo "  Hermes Session Init — task: $TASK  role: $ROLE"
echo "================================================================"
echo ""
echo "  Creating Hermes session (non-interactive)..."
echo ""

# -Q: quiet mode (outputs final response + session info line: "session_id: <ID>")
# --pass-session-id: injects session ID into system prompt — also emits it as first output line
RAW_OUTPUT="$(hermes chat -Q --pass-session-id -q "$BRIEF" 2>&1)"

echo "$RAW_OUTPUT"
echo ""

# Extract session ID from "session_id: <ID>" first line
SESSION_ID="$(echo "$RAW_OUTPUT" | awk '/^session_id:/ { print $2; exit }')"

# Fallback: get most recent session from list
if [[ -z "$SESSION_ID" ]]; then
    echo "[~] session_id not in output — falling back to sessions list..."
    SESSION_ID="$(hermes sessions list --limit 1 2>/dev/null \
        | awk 'NR>2 && NF>0 { print $NF; exit }')"
fi

if [[ -z "$SESSION_ID" ]]; then
    echo ""
    echo "[!] Could not capture session ID. Run manually:"
    echo "    hermes sessions list"
    echo "    echo <ID> > $SESSION_FILE"
    exit 1
fi

# Save session ID and the role used
echo "$SESSION_ID" > "$SESSION_FILE"
echo "$ROLE" > "$SESSION_DIR/hermes_role"
echo "[+] Session ID saved: $SESSION_ID"
echo "    File: $SESSION_FILE"
echo "    Role: $ROLE"
echo ""
echo "================================================================"
echo "  Ready. Run the panel with:"
echo "  bash run_panel.sh --task $TASK --mode review --prompt \"your topic\""
echo "================================================================"
