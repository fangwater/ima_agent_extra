#!/usr/bin/env python3
"""Read-only Tencent ima OpenAPI client; Python standard library only."""

import argparse
import getpass
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class ImaError(Exception):
    pass


class ImaClient:
    def __init__(self, client_id, api_key):
        self.headers = {
            "ima-openapi-clientid": client_id,
            "ima-openapi-apikey": api_key,
            "Content-Type": "application/json",
        }

    def post(self, endpoint, body):
        request = Request(
            "https://ima.qq.com/openapi/wiki/v1/" + endpoint,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=self.headers,
            method="POST",
        )
        try:
            with urlopen(request, timeout=60) as response:
                result = json.load(response)
        except HTTPError as exc:
            raise ImaError(f"HTTP {exc.code}") from exc
        if result.get("code") != 0:
            raise ImaError(f"[{result.get('code')}] {result.get('msg', 'API error')}")
        return result["data"]

    def catalog(self, knowledge_base_id, folder_id=None, all_pages=False):
        body = {"knowledge_base_id": knowledge_base_id, "cursor": "", "limit": 50}
        if folder_id:
            body["folder_id"] = folder_id
        records, seen_cursors = {}, {""}
        pages = 0
        while True:
            data = self.post("get_knowledge_list", body)
            pages += 1
            for item in data["knowledge_list"]:
                records[item["media_id"]] = item
            if "is_end" not in data:
                raise ImaError("API response lacks is_end; cannot confirm pagination status")
            cursor = data.get("next_cursor", "")
            if data["is_end"] or not all_pages:
                return {
                    "knowledge_base_id": knowledge_base_id,
                    "folder_id": folder_id or knowledge_base_id,
                    "pages": pages,
                    "complete": data["is_end"],
                    "next_cursor": cursor,
                    "knowledge_list": list(records.values()),
                }
            if not cursor or cursor in seen_cursors:
                raise ImaError("API returned an empty or repeated pagination cursor")
            seen_cursors.add(cursor)
            body["cursor"] = cursor

    def download_pdf(self, media_id, target):
        data = self.post("get_media_info", {"media_id": media_id})
        info = data.get("url_info") or {}
        if not info.get("url"):
            raise ImaError("API did not return an original-file URL; use the ima client")
        # File hosts receive only the headers provided in url_info, never API credentials.
        request = Request(info["url"], headers=info.get("headers") or {})
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        created = False
        try:
            with urlopen(request, timeout=60) as response:
                prefix = response.read(5)
                if prefix != b"%PDF-":
                    raise ImaError("Original-file response does not have a PDF signature")
                with target.open("xb") as output:
                    created = True
                    output.write(prefix)
                    while chunk := response.read(1024 * 1024):
                        output.write(chunk)
            return {"path": str(target), "bytes": target.stat().st_size}
        except BaseException:
            if created:
                target.unlink(missing_ok=True)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Save JSON instead of printing it")
    commands = parser.add_subparsers(dest="command", required=True)
    bases = commands.add_parser("bases", help="Search knowledge bases")
    bases.add_argument("--query", default="")
    bases.add_argument("--cursor", default="")
    catalog = commands.add_parser("catalog", help="List files and folders")
    catalog.add_argument("--kb-id", required=True)
    catalog.add_argument("--folder-id")
    catalog.add_argument("--all", action="store_true", help="Fetch every page in this folder")
    search = commands.add_parser("search", help="Search within a knowledge base")
    search.add_argument("--kb-id", required=True)
    search.add_argument("--query", required=True)
    search.add_argument("--cursor", default="")
    download = commands.add_parser("download", help="Download a PDF when API access is permitted")
    download.add_argument("--media-id", required=True)
    download.add_argument("--file", type=Path, required=True)
    args = parser.parse_args()

    try:
        client_id = os.environ.get("IMA_CLIENT_ID")
        api_key = os.environ.get("IMA_API_KEY")
        if sys.stdin.isatty():
            client_id = client_id or getpass.getpass("Client ID: ")
            api_key = api_key or getpass.getpass("API Key: ")
        if not client_id or not api_key:
            raise ImaError("Set IMA_CLIENT_ID and IMA_API_KEY, or run in an interactive terminal")
        client = ImaClient(client_id, api_key)
        if args.command == "bases":
            result = client.post("search_knowledge_base", {
                "query": args.query, "cursor": args.cursor, "limit": 20,
            })
        elif args.command == "catalog":
            result = client.catalog(args.kb_id, args.folder_id, args.all)
        elif args.command == "search":
            result = client.post("search_knowledge", {
                "knowledge_base_id": args.kb_id, "query": args.query, "cursor": args.cursor,
            })
        else:
            result = client.download_pdf(args.media_id, args.file)
        text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open("x", encoding="utf-8") as output:
                output.write(text)
            print(f"Saved: {args.output}")
        else:
            print(text, end="")
        return 0
    except (ImaError, OSError, URLError, ValueError, EOFError) as exc:
        # Avoid printing a server or network message containing either credential.
        message = str(exc)
        for secret in (locals().get("client_id"), locals().get("api_key")):
            if secret:
                message = message.replace(secret, "[REDACTED]")
        print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
