"""Точка входа: python -m apps.companion"""

from __future__ import annotations

import os

import uvicorn

from core.env import load_env_file


def main() -> None:
    load_env_file()
    host = os.environ.get("COMPANION_HOST", "127.0.0.1")
    port = int(os.environ.get("COMPANION_PORT", "8000"))
    uvicorn.run("apps.companion.app:create_app", host=host, port=port,
                factory=True)


if __name__ == "__main__":
    main()
