"""Replay a fixture file against POST /events, one line per request, in order.

    python -m scripts.replay fixtures/events.jsonl --base-url http://localhost:8000

Each line looks like {"feed": "alder_feed", "event": {...}}. Only "event" is
sent, using the token for that feed from .secrets/demo_tokens.json. Expected
errors (such as the intentional 409 on the last Alder event) are printed and
the replay keeps going.
"""

import argparse
import json
from collections import Counter
from pathlib import Path

import httpx


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("file", type=Path)
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--tokens", type=Path, default=Path(".secrets/demo_tokens.json"))
    parser.add_argument("--results", type=Path, help="also write one JSON result per line here")
    args = parser.parse_args()

    tokens = json.loads(args.tokens.read_text(encoding="utf-8"))
    counts = Counter()
    results = []

    with httpx.Client(base_url=args.base_url, timeout=30) as client:
        for lineno, line in enumerate(args.file.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            wrapper = json.loads(line)
            feed, event = wrapper["feed"], wrapper["event"]
            if feed not in tokens:
                raise SystemExit(f"line {lineno}: no token for feed {feed!r}")

            resp = client.post(
                "/events",
                content=json.dumps(event),
                headers={"Authorization": f"Bearer {tokens[feed]}", "Content-Type": "application/json"},
            )
            body = resp.json()
            outcome = body.get("status") or body.get("error", {}).get("code")
            counts[f"{resp.status_code} {outcome}"] += 1
            results.append({"line": lineno, "feed": feed, "event_id": event.get("event_id"),
                            "http": resp.status_code, "result": body})
            print(f"{lineno:4}  {feed:11}  {str(event.get('event_id')):24}  "
                  f"doc={str(event.get('document_id')):12} rev={str(event.get('revision')):4}  "
                  f"-> {resp.status_code} {outcome}")

    print("\nsummary:")
    for key, n in sorted(counts.items()):
        print(f"  {key:32} {n}")
    if args.results:
        args.results.write_text("\n".join(json.dumps(r) for r in results) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
