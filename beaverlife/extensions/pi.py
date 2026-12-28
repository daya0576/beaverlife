"""Read Pi Coding Agent session trees without indexing agent internals."""

from hashlib import sha256
import json
import re
from pathlib import Path

from beaverlife.core.extension import IngestionError, StepSpec
from beaverlife.core.models import Message
from beaverlife.extensions.reference import ReferenceSource, ReferenceTransform
from beaverlife.extensions.snapshot import timestamp


def session_files(root: Path):
    # Native layout: sessions/<encoded working directory>/<timestamp>_<id>.jsonl.
    for directory in sorted(root.iterdir()):
        if directory.is_symlink() or not directory.is_dir():
            continue
        for path in sorted(directory.iterdir()):
            if path.suffix == ".jsonl" and not path.is_symlink() and path.is_file():
                yield path


def _user_text(body: str) -> str:
    # Pi persists /skill:name as the entire expanded SKILL.md plus the user's arguments.
    if not body.startswith("<skill "):
        return body
    match = re.fullmatch(r'<skill name="([^"]+)" location="[^"]+">\n.*?\n</skill>(?:\n\n(.*))?', body, re.S)
    if not match:
        raise IngestionError("Unrecognized expanded Pi skill. Check the session format.")
    return f"/skill:{match[1]}" + (f" {match[2]}" if match[2] else "")


def _text(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        block["text"] for block in content
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
    )


def transcript(path: Path):
    """Yield a minimal Pi-compatible header and only completed conversational turns."""
    with path.open("rb") as stream:
        for number, line in enumerate(stream, 1):
            try:
                entry = json.loads(line)
            except (ValueError, UnicodeError):
                if not line.endswith(b"\n"):
                    break  # A writer may be appending the final entry. Retry after the file changes.
                raise IngestionError(f"Invalid Pi JSONL at line {number}. Check the session files.") from None
            if not isinstance(entry, dict):
                raise IngestionError("Expected a Pi session entry.")
            key = entry.get("id")
            if number == 1:
                if entry.get("type") != "session" or not isinstance(key, str) or not key:
                    raise IngestionError("Missing Pi session header or ID.")
                yield {"type": "session", "id": key}
                continue
            if entry.get("type") != "message":
                continue
            message = entry.get("message")
            if not isinstance(message, dict):
                raise IngestionError("Invalid Pi message entry.")
            role = message.get("role")
            if role != "user" and not (role == "assistant" and message.get("stopReason") == "stop"):
                continue
            body = _text(message.get("content"))
            if role == "user":
                body = _user_text(body)
            if not body.strip():
                continue
            when = entry.get("timestamp")
            if not isinstance(key, str) or not key or not isinstance(when, str) or not timestamp(when, ""):
                raise IngestionError("Expected Pi messages with stable IDs and timestamps.")
            turn = {"role": role, "content": body}
            if role == "assistant":
                turn["stopReason"] = "stop"
            yield {"type": "message", "id": key, "timestamp": when, "message": turn}


class PiToL0(ReferenceSource):
    name = "pi -> L0"
    input = "source:pi"
    output = "L0:pi"
    title = "Pi Coding Agent"
    platform = "CLI"
    default_path = "~/.pi/agent/sessions"
    custom_label = "Pi session directory"
    steps = (
        StepSpec("ready", "Session access"),
        StepSpec("check_source", "Check sessions"),
        StepSpec("capture", "Reference sessions (L0)", ("done",)),
    )
    records_label = "Read conversations (L1)"
    next_step = "Confirm the session directory and device."
    description = "Index user text and final assistant replies from Pi sessions."
    options = {"path": "Pi sessions directory", "label": "Optional public device label"}
    hint = "Use one connection per device. Confirm the directory and private scope before import."

    def pipeline_title(self, state, data):
        return f"{self.title} · {data['label']}" if data.get("label") else self.title

    def check(self, path, ctx):
        if not path.is_dir() or not next(session_files(path), None):
            raise IngestionError("No Pi session files found. Select the parent of the project directories.")


class PiToL1(ReferenceTransform):
    name = "L0:pi -> L1"
    input = "L0:pi"

    def read(self, path, record, *, state=None, query=None, ctx=None):
        for file in session_files(path):
            stat = file.stat()
            key = sha256(str(file.relative_to(path)).encode()).hexdigest()
            signature = [stat.st_size, stat.st_mtime_ns, stat.st_ino]
            if state is not None and state.get(key) == signature:
                continue
            entries = transcript(file)
            header = next(entries, None)
            if not header:
                continue
            session = sha256(header["id"].encode()).hexdigest()
            thread = f"pi:{session}"
            if query and query.id and not query.id.startswith(thread + ":"):
                continue
            for entry in entries:
                message = entry["message"]
                role = message["role"]
                yield Message(
                    id=f"{thread}:{entry['id']}:{role}", source="pi", thread=thread,
                    time=timestamp(entry["timestamp"], ""), sender=role, body=message["content"],
                    provenance_refs=[record.ref],
                )
            if state is not None:
                state[key] = signature
