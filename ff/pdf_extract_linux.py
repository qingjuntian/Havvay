#!/usr/bin/env python3
"""Extract PDF text on Linux and OCR pages with little or no text."""

import json
import importlib
import subprocess
import sys


MAX_PAGES = 500
OCR_MIN_TEXT_CHARS = 100


def extract_pages(document, pymupdf_module, ocr_page):
    page_texts = []
    for page in document:
        text = page.get_text("text") or ""
        if len(text.strip()) <= OCR_MIN_TEXT_CHARS:
            recognized = ocr_page(page, pymupdf_module).strip()
            if recognized:
                text = recognized
        page_texts.append(text)
    return page_texts


def ocr_page(page, pymupdf_module):
    image = page.get_pixmap(matrix=pymupdf_module.Matrix(2, 2), alpha=False)
    result = subprocess.run(
        ["tesseract", "stdin", "stdout", "-l", "chi_sim+eng", "--psm", "3"],
        input=image.tobytes("png"),
        capture_output=True,
        check=True,
        timeout=60,
    )
    return result.stdout.decode("utf-8", errors="replace")


def main(pdf_path):
    pymupdf = importlib.import_module("pymupdf")

    with pymupdf.open(pdf_path) as document:
        if document.is_encrypted:
            raise ValueError("Password-protected PDFs are not supported.")
        if document.page_count > MAX_PAGES:
            raise ValueError(f"PDF has more than {MAX_PAGES} pages.")
        pages = extract_pages(document, pymupdf, ocr_page)

    response = {
        "pageCount": len(pages),
        "pages": pages,
        "text": "\n".join(pages),
    }
    print(json.dumps(response, ensure_ascii=False))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: pdf_extract_linux.py <pdf-path>")
    try:
        main(sys.argv[1])
    except Exception as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1) from error