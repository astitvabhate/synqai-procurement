"""Fire the concurrency fixture at a running service all at once.

    python -m scripts.race_demo --base-url http://localhost:8000

Every event in fixtures/concurrency_events.jsonl is sent twice (the second copy
is a retry), from 32 threads that start together, in a shuffled order. Prints
the status counts and the final document state reported by /answers.
"""

import argparse
import json
import random
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

FIXTURE = Path("fixtures/concurrency_events.jsonl")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--tokens", type=Path, default=Path(".secrets/demo_tokens.json"))
    parser.add_argument("--threads", type=int, default=32)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()

    tokens = json.loads(args.tokens.read_text(encoding="utf-8"))
    lines = [json.loads(l) for l in FIXTURE.read_text(encoding="utf-8").splitlines() if l.strip()]
    jobs = lines + lines
    random.Random(args.seed).shuffle(jobs)

    start = threading.Barrier(min(args.threads, len(jobs)))
    client = httpx.Client(base_url=args.base_url, timeout=60,
                          limits=httpx.Limits(max_connections=args.threads))

    def send(job):
        try:
            start.wait(timeout=10)
        except threading.BrokenBarrierError:
            pass
        r = client.post("/events", content=json.dumps(job["event"]),
                        headers={"Authorization": f"Bearer {tokens[job['feed']]}",
                                 "Content-Type": "application/json"})
        body = r.json()
        return r.status_code, body.get("status") or body["error"]["code"]

    with ThreadPoolExecutor(max_workers=args.threads) as pool:
        outcomes = list(pool.map(send, jobs))

    print("status counts:")
    for (code, status), n in sorted(Counter(outcomes).items()):
        print(f"  {code} {status:20} {n}")

    r = client.post("/answers", json={"supplier": "Race Supplier", "question": "What are the payment terms?"},
                    headers={"Authorization": f"Bearer {tokens['alder_finance']}"})
    print("\nfinal answer for Race Supplier (alder_finance):")
    print(json.dumps(r.json(), indent=2))


if __name__ == "__main__":
    main()
