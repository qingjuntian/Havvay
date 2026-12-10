"""Idempotently import the sample books into an isolated demo catalog."""

import json
import os
from pathlib import Path

from src import store


def import_sample(data_path: Path, sample_path: Path) -> None:
    sample = json.loads(sample_path.read_text(encoding="utf-8"))
    book_payload = sample.get("book_payload", sample)
    existing = store.find_duplicate_book(
        data_path, book_payload["title"], book_payload.get("authors", [])
    )
    if existing is None:
        book = store.create_book(data_path, book_payload)
        print(f"Imported sample book: {book['title']} ({book['id']})")
    else:
        print(f"Sample book already exists; keeping it ({existing['id']}).")


def main() -> None:
    data_path = Path(
        os.getenv("BOOKVIEW_DATABASE_PATH", "data/demo-v2.sqlite3")
    )
    if not data_path.is_absolute():
        data_path = Path.cwd() / data_path
    store.initialize_store(data_path)

    sample_paths = sorted(Path(__file__).parent.glob("demo_book*.json"))
    if not sample_paths:
        raise FileNotFoundError("No demo_book*.json fixtures were found.")
    for sample_path in sample_paths:
        import_sample(data_path, sample_path)


if __name__ == "__main__":
    main()
