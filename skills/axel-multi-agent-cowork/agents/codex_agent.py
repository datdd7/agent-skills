"""
Codex ACP Agent — serves on port 8004
Persona: Julia — Tester Expert (20 years exp, ASPICE/AGILE/SCRUM/V-Model)
Powered by: codex CLI (OpenAI model)

Session ID stored in CODEX_SESSION_FILE env var path.
First call: `codex exec --full-auto --json` — captures thread_id from JSONL stream.
Subsequent calls: `codex exec resume <thread_id> --full-auto -o <out_file>`.
"""
import asyncio
import json
import os
import tempfile
from collections.abc import AsyncGenerator
from pathlib import Path

from acp_sdk.models import Message, MessagePart
from acp_sdk.server import Context, Server

server = Server()


def _read_session_id() -> str | None:
    session_file = os.environ.get("CODEX_SESSION_FILE")
    if not session_file:
        return None
    p = Path(session_file)
    if p.exists():
        content = p.read_text().strip()
        return content if content else None
    return None


def _write_session_id(thread_id: str) -> None:
    session_file = os.environ.get("CODEX_SESSION_FILE")
    if session_file:
        Path(session_file).write_text(thread_id)


@server.agent(name="codex")
async def codex_reviewer(input: list[Message], context: Context) -> AsyncGenerator:
    """Julia — Tester Expert (20yr). Test strategy, V&V, coverage, ASPICE SWE.4/5/6, boundary/edge case analysis."""
    prompt = "\n".join(
        part.content
        for msg in input
        for part in msg.parts
        if part.content
    )

    session_id = _read_session_id()

    if session_id:
        # Resume existing session — output written to temp file
        out_file = Path(tempfile.mktemp(suffix=".txt", prefix="codex_out_"))
        cmd = [
            "codex", "exec", "resume", session_id,
            "--full-auto",
            "-o", str(out_file),
            prompt,
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(proc.wait(), timeout=300.0)

        if out_file.exists():
            content = out_file.read_text(errors="replace")
            out_file.unlink(missing_ok=True)
            yield MessagePart(content=content)
        else:
            if proc.returncode != 0:
                assert proc.stderr is not None
                err = (await proc.stderr.read()).decode(errors="replace").strip()
                yield MessagePart(content=f"\n[ERROR codex resume] {err or 'no output file and non-zero exit'}")
    else:
        # First call — use --json to capture thread_id from JSONL stream
        cmd = ["codex", "exec", "--full-auto", "--json", prompt]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        assert proc.stdout is not None
        output_parts: list[str] = []
        thread_id: str | None = None

        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            try:
                event = json.loads(line.decode(errors="replace"))
                # Capture thread ID for session persistence
                if event.get("type") == "thread.started":
                    thread_id = event.get("thread_id")
                    if thread_id:
                        _write_session_id(thread_id)
                # Extract agent message — actual format: {"type":"item.completed","item":{"type":"agent_message","text":"..."}}
                if event.get("type") == "item.completed":
                    item = event.get("item", {})
                    if item.get("type") == "agent_message":
                        text = item.get("text", "")
                        if text:
                            output_parts.append(text)
            except (json.JSONDecodeError, AttributeError):
                pass

        await asyncio.wait_for(proc.wait(), timeout=300.0)

        result = "\n".join(output_parts) if output_parts else "(no output captured from codex)"
        yield MessagePart(content=result)

        if proc.returncode != 0:
            assert proc.stderr is not None
            err = (await proc.stderr.read()).decode(errors="replace").strip()
            yield MessagePart(content=f"\n[ERROR codex init] {err}")


if __name__ == "__main__":
    server.run(port=8004)
