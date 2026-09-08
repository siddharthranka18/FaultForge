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
