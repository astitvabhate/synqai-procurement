"""Post-deploy smoke check.

    python -m scripts.smoke --base-url https://<service-host> --supplier "Kite Bearings"

1. GET /readyz: the service ran SELECT 1 and read schema_migrations from its
   database, so a 200 here means the deployed app can read Neon.
2. POST /answers as each reader in the token file and print the status and
   citation count (not the excerpts).
3. Check that a reader token is refused on POST /events.

Exits non-zero if any check fails.
"""

import argparse
import json
import sys
from pathlib import Path

import httpx


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--tokens", type=Path, default=Path(".secrets/demo_tokens.json"))
    parser.add_argument("--supplier", default="Kite Bearings")
    args = parser.parse_args()

    tokens = json.loads(args.tokens.read_text(encoding="utf-8"))
    ok = True
    with httpx.Client(base_url=args.base_url, timeout=30) as client:
        r = client.get("/readyz")
        print(f"readyz            -> {r.status_code} {r.text}")
        ok &= r.status_code == 200

        for identity in ("alder_operations", "alder_finance", "birch_operations", "birch_finance"):
            if identity not in tokens:
                continue
            r = client.post(
                "/answers",
                json={"supplier": args.supplier, "question": "What are the payment terms?"},
                headers={"Authorization": f"Bearer {tokens[identity]}"},
            )
            body = r.json()
            print(f"answers {identity:17} -> {r.status_code} status={body.get('status')} "
                  f"net_days={body.get('net_days')} citations={len(body.get('citations', []))}")
            ok &= r.status_code == 200

        if "alder_operations" in tokens:
            r = client.post("/events", json={},
                            headers={"Authorization": f"Bearer {tokens['alder_operations']}"})
            print(f"reader on /events -> {r.status_code} (expect 403)")
            ok &= r.status_code == 403

    print("SMOKE OK" if ok else "SMOKE FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
