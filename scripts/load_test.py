"""Small load test (Phase 14) — LOCAL ONLY, never against production.

    python -m scripts.load_test --users 25 --seconds 20

Creates a throw-away account + organization, then N concurrent "users" loop
over the most common read requests (profile, organizations, documents,
billing, notifications) for S seconds. Prints throughput, latency
percentiles and errors per endpoint, then deletes everything it created.

Uses the API directly (no browser). Read-only endpoints are not rate
limited; the script logs in once and shares the token.
"""

import argparse
import asyncio
import statistics
import subprocess
import sys
import time
import uuid
from collections import defaultdict
from pathlib import Path

import httpx

from app.core.config import settings

ROOT = Path(__file__).resolve().parent.parent
PASSWORD = "load-test-password-123"


def psql(sql: str) -> None:
    subprocess.run(
        ["docker", "compose", "exec", "-T", "db", "psql", "-U", settings.postgres_user, "-d", settings.postgres_db,
         "-Atc", sql],
        cwd=ROOT, check=True, capture_output=True,
    )


async def run(base: str, users: int, seconds: int) -> int:
    email = f"loadtest-{uuid.uuid4().hex[:8]}@example.com"
    async with httpx.AsyncClient(base_url=base, timeout=30) as client:
        r = await client.post("/auth/register", json={"email": email, "password": PASSWORD, "full_name": "Load Test"})
        r.raise_for_status()
        token = r.json()["access_token"] if "access_token" in r.json() else None
        if token is None:
            r = await client.post("/auth/login", json={"email": email, "password": PASSWORD})
            r.raise_for_status()
            token = r.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        org = (await client.post("/organizations", json={"name": "Load test"}, headers=headers)).json()["id"]

        endpoints = [
            ("GET /users/me", "/users/me"),
            ("GET /organizations", "/organizations"),
            ("GET /organizations/{id}", f"/organizations/{org}"),
            ("GET /documents", f"/organizations/{org}/documents"),
            ("GET /billing", f"/organizations/{org}/billing"),
            ("GET /notifications", "/users/me/notifications"),
        ]
        latencies: dict[str, list[float]] = defaultdict(list)
        errors: dict[str, int] = defaultdict(int)
        samples: list[str] = []
        deadline = time.perf_counter() + seconds

        async def virtual_user(n: int) -> None:
            i = n
            while time.perf_counter() < deadline:
                name, path = endpoints[i % len(endpoints)]
                i += 1
                start = time.perf_counter()
                try:
                    response = await client.get(path, headers=headers)
                    status = str(response.status_code)
                    if response.status_code != 200 and len(samples) < 3:
                        samples.append(f"{name} {status}: {response.text[:200]}")
                except httpx.HTTPError as exc:
                    status = type(exc).__name__
                latencies[name].append((time.perf_counter() - start) * 1000)
                if status != "200":
                    errors[name] += 1

        started = time.perf_counter()
        await asyncio.gather(*(virtual_user(n) for n in range(users)))
        elapsed = time.perf_counter() - started

    try:
        psql(
            f"DELETE FROM organizations WHERE id = '{org}'; "
            f"DELETE FROM outgoing_emails WHERE to_email = '{email}'; DELETE FROM users WHERE email = '{email}'"
        )
    except subprocess.CalledProcessError:
        print("! cleanup failed — delete the loadtest-* user manually")

    total = sum(len(v) for v in latencies.values())
    all_ms = sorted(ms for v in latencies.values() for ms in v)

    def pct(values: list[float], p: float) -> float:
        return values[min(len(values) - 1, int(len(values) * p))]

    print(f"\n{users} concurrent users, {elapsed:.1f} s: {total} requests, {total / elapsed:.0f} req/s, "
          f"{sum(errors.values())} errors")
    print(f"{'endpoint':<26}{'count':>7}{'p50 ms':>9}{'p95 ms':>9}{'p99 ms':>9}{'errors':>8}")
    for name, values in latencies.items():
        values.sort()
        print(f"{name:<26}{len(values):>7}{statistics.median(values):>9.1f}{pct(values, .95):>9.1f}"
              f"{pct(values, .99):>9.1f}{errors[name]:>8}")
    print(f"{'ALL':<26}{total:>7}{statistics.median(all_ms):>9.1f}{pct(all_ms, .95):>9.1f}{pct(all_ms, .99):>9.1f}")
    for sample in samples:
        print("  error:", sample)
    return 1 if errors else 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000/api/v1")
    parser.add_argument("--users", type=int, default=25)
    parser.add_argument("--seconds", type=int, default=20)
    args = parser.parse_args()
    if "127.0.0.1" not in args.base and "localhost" not in args.base:
        print("Refusing: this script is for local load tests only.")
        return 2
    return asyncio.run(run(args.base, args.users, args.seconds))


if __name__ == "__main__":
    sys.exit(main())
