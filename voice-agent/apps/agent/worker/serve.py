"""Run the Worker Agent HTTP service that chat and voice navigation depend on.

From voice-agent/:  python -m apps.agent.worker.serve
Listens on 127.0.0.1:8001 (match WorkerAgent:BaseUrl in the ASP.NET app).
"""

import os

import uvicorn
from dotenv import load_dotenv

from packages.core.config import ROOT

load_dotenv(ROOT / ".env")

from apps.agent.worker.http_server import create_worker_app  # noqa: E402  (needs env loaded first)


def main() -> None:
    if not os.getenv("MINDCARE_SERVICE_TOKEN"):
        raise SystemExit("MINDCARE_SERVICE_TOKEN is missing in voice-agent/.env; it must match the ASP.NET app.")
    if not os.getenv("GEMINI_API_KEY"):
        raise SystemExit("GEMINI_API_KEY is missing in voice-agent/.env; the worker needs it to understand requests.")
    uvicorn.run(
        create_worker_app(),
        host=os.getenv("WORKER_HOST", "127.0.0.1"),
        port=int(os.getenv("WORKER_PORT", "8001")),
    )


if __name__ == "__main__":
    main()
