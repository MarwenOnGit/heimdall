"""Serve the console on this machine only.

uv run python -m console [--port 8700]
"""

import argparse

import uvicorn

from console.app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8700)
    args = parser.parse_args()
    print(f"Heimdall console: http://127.0.0.1:{args.port}")
    # There is no login, so it must never listen on another address.
    uvicorn.run(create_app(), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
