"""Create a private text-only Pi session projection for transfer to another host."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from beaverlife.core.extension import IngestionError
from beaverlife.extensions.pi import PiToL0, session_files, transcript


def export(root: Path, destination: Path) -> tuple[int, int]:
    destination.mkdir(mode=0o700)
    folder = destination / "portable"
    folder.mkdir(mode=0o700)
    sessions = turns = 0
    for path in session_files(root):
        entries = transcript(path)
        header = next(entries, None)
        if not header:
            continue
        name = sha256(header["id"].encode()).hexdigest()
        with (folder / f"{name}.jsonl").open("x", encoding="utf-8") as output:
            output.write(json.dumps(header) + "\n")
            sessions += 1
            for entry in entries:
                output.write(json.dumps(entry, ensure_ascii=False) + "\n")
                turns += 1
    if not sessions:
        raise IngestionError("No Pi sessions found.")
    return sessions, turns


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="New private directory outside the source")
    parser.add_argument("--path", type=Path, default=Path(PiToL0.default_path))
    args = parser.parse_args()
    sessions, turns = export(args.path.expanduser(), args.destination)
    print(f"Exported {sessions} sessions, {turns} messages.")


if __name__ == "__main__":
    main()
