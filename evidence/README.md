Saved command outputs for the submission. No tokens or passwords appear in them.

| File | What it shows |
| --- | --- |
| `neon_replay.txt`, `neon_replay_results.jsonl` | The supplied `events.jsonl` replayed against Neon: 7 applied, 2 stale, 1 retry, 1 duplicate_revision, the intended 409 |
| `neon_smoke.txt` | Smoke check against Neon right after that replay |
| `neon_container_smoke.txt` | The production container image (Dockerfile) running with the Neon URL, smoke check plus its JSON log lines |
| `migration_rehearsal.txt` | Migrations on a disposable Postgres 16 database: pending, applied, re-run is a no-op, tables listed, database dropped |
| `concurrency_test.txt` | `pytest -s tests/test_concurrency.py`: status counts and final state from the HTTP and separate-connection race tests |
