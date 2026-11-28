"""Fetch configured chats or sheet ranges within the Codex package identity."""
import base64
import json
import os
import tempfile
from pathlib import Path
from common import message, parser, post, run


def ps_literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def encoded(script):
    return base64.b64encode(script.encode("utf-16le")).decode("ascii")


def lark_run_js():
    if os.environ.get("DROVER_LARK_CLI_JS"):
        return os.environ["DROVER_LARK_CLI_JS"]
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        return str(Path(appdata) / "npm" / "node_modules" / "@larksuite" / "cli" / "scripts" / "run.js")
    return str(Path.home() / ".npm-global" / "lib" / "node_modules" / "@larksuite" / "cli" / "scripts" / "run.js")


def package_read(arguments):
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp)/"result.json"
        done = Path(tmp)/"exit.txt"
        payload = f"""
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$env:LARKSUITE_CLI_NO_UPDATE_NOTIFIER='1'
$env:LARKSUITE_CLI_NO_SKILLS_NOTIFIER='1'
& node {ps_literal(lark_run_js())} {' '.join(map(ps_literal,arguments))} 2>$null | Set-Content -Encoding utf8 -LiteralPath {ps_literal(output)}
$LASTEXITCODE | Set-Content -Encoding ascii -LiteralPath {ps_literal(done)}
"""
        launch = f"""
$ErrorActionPreference='Stop'
Invoke-CommandInDesktopPackage -PackageFamilyName 'OpenAI.Codex_2p2nqsd0c76g0' -AppId 'App' -Command 'C:\\Windows\\System32\\conhost.exe' -Args '--headless C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe -NoProfile -NonInteractive -EncodedCommand {encoded(payload)}' -PreventBreakaway
$deadline=(Get-Date).AddSeconds(50)
while (-not (Test-Path -LiteralPath {ps_literal(done)})) {{ if ((Get-Date) -gt $deadline) {{throw 'Codex package read timeout'}}; Start-Sleep -Milliseconds 150 }}
"""
        run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded(launch)], 60)
        if done.read_text().strip() != "0":
            raise RuntimeError("Feishu read failed in Codex package")
        doc = json.loads(output.read_text(encoding="utf-8-sig"))
        return doc.get("data", doc)


def main():
    p = parser(__doc__)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--chat")
    group.add_argument("--sheet")
    p.add_argument("--range", help="sheetId!A1:H50")
    p.add_argument("--input", type=Path, help="Replay a CLI JSON response")
    args = p.parse_args()
    if args.sheet and not args.range:
        p.error("--sheet requires --range")
    if args.input:
        data = json.loads(args.input.read_text(encoding="utf-8-sig"))
        data = data.get("data", data)
    elif args.chat:
        data = package_read(["im","+chat-messages-list","--chat-id",args.chat,"--as","user","--format","json","--no-reactions"])
    else:
        sheet_id, region = args.range.split("!", 1)
        data = package_read(["sheets","+table-get","--spreadsheet-token",args.sheet,"--sheet-id",sheet_id,
                             "--range",region,"--as","user"])
    if args.chat:
        records = data["messages"]
    else:
        sheet = data["sheets"][0] if "sheets" in data else data
        if data.get("truncated") or sheet.get("truncated"):
            raise ValueError("sheet range truncated; reduce --range")
        values = sheet.get("data", sheet.get("values"))
        if values is None:
            raise ValueError("sheet response missing values")
        records = [{"message_id":f"{args.range}:{i}", "text":" | ".join(map(str, row))}
                   for i,row in enumerate(values) if any(row)]
    items = [v for r in records if (v := message("feishu", args.chat or args.sheet, r))]
    post(args, "ingest", {"items":items})


if __name__ == "__main__":
    main()

