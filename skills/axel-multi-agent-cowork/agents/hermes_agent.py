"""
Hermes ACP Agent — serves on port 8003
Persona: Tim — Senior Software Architect + QA (20 years exp, ASPICE/AGILE/SCRUM/V-Model)
Powered by: hermes CLI (Claude Sonnet)

Session ID read from path in HERMES_SESSION_FILE env var.
Falls back to stateless `hermes -z` if session file is missing/empty.
"""
import asyncio
import os
from collections.abc import AsyncGenerator
from pathlib import Path

from acp_sdk.models import Message, MessagePart
from acp_sdk.server import Context, Server

server = Server()

_CLEAN_ENV = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE",)}


def _read_session_id() -> str | None:
    session_file = os.environ.get("HERMES_SESSION_FILE")
    if not session_file:
        return None
    p = Path(session_file)
    if p.exists():
        content = p.read_text().strip()
        return content if content else None
    return None


@server.agent(name="hermes")
async def hermes_reviewer(input: list[Message], context: Context) -> AsyncGenerator:
    """Tim — Software Architect + QA (20yr). Design decisions, layer violations, DRY, V-Model traceability, ASPICE compliance."""
    prompt = "\n".join(
        part.content
        for msg in input
        for part in msg.parts
        if part.content
    )

    session_id = _read_session_id()
    if session_id:
        cmd = ["hermes", "--resume", session_id, "-z", prompt]
    else:
        yield MessagePart(content="[WARNING] No Hermes session ID — context will not persist. Run init_hermes.sh first.\n\n")
        cmd = ["hermes", "-z", prompt]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=_CLEAN_ENV,
    )

    assert proc.stdout is not None
    while True:
        chunk = await proc.stdout.read(128)
        if not chunk:
            break
        yield MessagePart(content=chunk.decode(errors="replace"))

    await asyncio.wait_for(proc.wait(), timeout=300.0)

    if proc.returncode != 0:
        assert proc.stderr is not None
        err = (await proc.stderr.read()).decode(errors="replace").strip()
        yield MessagePart(content=f"\n[ERROR hermes] {err or 'hermes exited with code ' + str(proc.returncode)}")


if __name__ == "__main__":
    server.run(port=8003)
