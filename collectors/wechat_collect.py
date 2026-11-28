"""Read selected conversation text with the existing read-only database exporter."""
import json
import tempfile
from pathlib import Path
from common import message, parser, post, run


def main():
    p = parser(__doc__)
    p.add_argument("--chat", action="append", required=True)
    p.add_argument("--limit", type=int, default=80)
    p.add_argument("--skill", type=Path, default=Path.home()/".codex/skills/wechat-skill")
    p.add_argument("--input", type=Path, help="Replay a previously exported chat")
    args = p.parse_args()
    if args.input and len(args.chat) != 1:
        p.error("--input represents one chat")
    for chat in args.chat:
        with tempfile.TemporaryDirectory() as tmp:
            source = args.input or Path(tmp)/"records.json"
            if not args.input:
                run([str(args.skill/".venv/Scripts/python.exe"), str(args.skill/"scripts/wechat_task.py"),
                     "dump-chat", "--backend", "database", "--chat", chat, "--number", str(args.limit),
                     "--out", str(source)], 90)
            records = json.loads(source.read_text(encoding="utf-8-sig"))["records"]
        items = [item for r in records if (item := message("wechat", chat, r))]
        post(args, "ingest", {"items": items})


if __name__ == "__main__":
    main()

