"""Loopback-only UX preview with a fixed demo identity; never deploy this server."""

import os
from pathlib import Path

import uvicorn


def main() -> None:
    os.environ["BOOKVIEW_DATABASE_PATH"] = str(
        Path(__file__).resolve().parent / "data" / "demo-v2.sqlite3"
    )

    from src.main import app, require_user

    app.dependency_overrides[require_user] = lambda: {
        "sub": "bookview-demo",
        "email": "demo@example.test",
        "name": "演示家庭成员",
    }

    uvicorn.run(app, host="127.0.0.1", port=8767)


if __name__ == "__main__":
    main()
