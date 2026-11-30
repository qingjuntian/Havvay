import json

from pdf_extract_linux import extract_pages
import pdf_extract_linux


class FakePage:
    def __init__(self, text):
        self.text = text

    def get_text(self, _format):
        return self.text


def test_extract_pages_ocr_only_pages_with_little_text():
    text_page = FakePage("A" * 101)
    scanned_page = FakePage(" ")
    calls = []

    def fake_ocr(page, _fitz_module):
        calls.append(page)
        return "识别出的扫描页文字"

    pages = extract_pages([text_page, scanned_page], object(), fake_ocr)

    assert pages == ["A" * 101, "识别出的扫描页文字"]
    assert calls == [scanned_page]


def test_extract_pages_keeps_existing_short_text_when_ocr_is_empty():
    page = FakePage("短标题")

    pages = extract_pages([page], object(), lambda *_args: " ")

    assert pages == ["短标题"]


def test_main_imports_recommended_pymupdf_module_and_emits_json(monkeypatch, capsys):
    class FakeDocument(list):
        is_encrypted = False
        page_count = 1

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    document = FakeDocument([FakePage("A" * 101)])
    imported_modules = []

    class FakePyMuPDF:
        @staticmethod
        def open(_pdf_path):
            return document

    def fake_import_module(name):
        imported_modules.append(name)
        return FakePyMuPDF

    monkeypatch.setattr(pdf_extract_linux.importlib, "import_module", fake_import_module)

    pdf_extract_linux.main("sample.pdf")

    output = capsys.readouterr()
    assert imported_modules == ["pymupdf"]
    assert output.err == ""
    assert json.loads(output.out) == {
        "pageCount": 1,
        "pages": ["A" * 101],
        "text": "A" * 101,
    }