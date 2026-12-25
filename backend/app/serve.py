"""Start the API on this computer only.

Usage (from backend/):  python -m app.serve [--reload]
"""

import argparse
import logging

import uvicorn

from app.config import get_config


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--reload", action="store_true", help="restart when the code changes")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(message)s")
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    uvicorn.run("app.api:app", host="127.0.0.1", port=get_config().api.port, reload=args.reload)


if __name__ == "__main__":
    main()
