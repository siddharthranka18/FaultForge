# FaultForge - Payments Service

Dependencies:
- fastapi
- uvicorn
- psycopg
- httpx
- pydantic
- python-dotenv

## Setup

1. Create a virtual environment and step into it:
`python -m venv .venv`
`source .venv/bin/activate` (or `.\.venv\Scripts\activate` on Windows)

2. Install dependencies:
`pip install -r requirements.txt`

3. Create your `.env` file based on `.env.example`. Make sure you have the FaultForge PostgreSQL database container running properly.

4. Initialize the DB structure:
`python -m app.db.init_db`

## Run

1. Make sure Orders service is running properly on port 8001.

2. Run the server on port 8002:
`uvicorn app.main:app --reload --port 8002`

## Local gateway smoke test

1. From the repository root, start the loopback fixture with `python scripts/run_payment_gateway_fixture.py`.
2. Start the payments API with `PAYMENT_GATEWAY_URL=http://127.0.0.1:18005/payments`. Leave `SIMULATE_PAYMENT_FAILURE=false`.
3. Run Orders and Prometheus on their usual ports. Create a fresh `payment_gateway_smoke_` PostgreSQL schema and run `python -m app.db.init_db` and the Incident Engine with `PGOPTIONS=-c search_path=<schema>` and polling enabled. Use that same schema for the smoke client.
4. With the Incident Engine Python environment, run `python scripts/live_payment_gateway_smoke.py generic`, then `python scripts/live_payment_gateway_smoke.py gateway-503`. Each run waits for alert clearance and incident resolution before returning.

The `generic` case bypasses the fixture and expects zero gateway `503` responses and an inconclusive diagnosis. The `gateway-503` case gets real HTTP responses from the fixture and expects the diagnosis to cite their recorded count. When the gateway URL is unset, the payments API uses its simulated processor.

## Database connectivity signal

`GET /health/db` reports whether a read-only database query succeeded. Prometheus uses the same probe for `payment_database_up` and fires `PaymentDatabaseUnreachable` after 15 seconds at `0`. The process can still respond to `/health` while its database is unreachable. A successful scrape by itself only establishes that Prometheus reached the application.
