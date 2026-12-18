"""Print a one-click demo link for the browser pages.

    python -m scripts.demo_link --base-url https://<service>.onrender.com

The keys go in the URL fragment (after "#"). Browsers never send the fragment
to the server, so the keys do not appear in request logs; the page saves them
in the browser and removes them from the address bar.

Treat the link like a password: anyone holding it can use the demo
identities. Use it only against a demo database, and rotate the credentials
(python -m scripts.create_credentials) when the demo period is over.
"""

import argparse
import base64
import json
import sys

IDENTITIES = ("alder_feed", "birch_feed", "alder_operations", "alder_finance", "birch_operations", "birch_finance")


def build_link(base_url: str, tokens: dict[str, str], path: str = "/") -> str:
    keys = {k: tokens[k] for k in IDENTITIES if k in tokens}
    if not keys:
        raise ValueError("no known identities in the tokens file")
    payload = json.dumps(keys, separators=(",", ":")).encode("utf-8")
    encoded = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    return f"{base_url.rstrip('/')}{path}#k={encoded}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", required=True, help="where the service is deployed")
    parser.add_argument("--tokens", default=".secrets/demo_tokens.json")
    args = parser.parse_args(argv)

    with open(args.tokens, encoding="utf-8") as fh:
        tokens = json.load(fh)
    print(build_link(args.base_url, tokens))
    print("Keep this link private: it contains the demo access keys.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
