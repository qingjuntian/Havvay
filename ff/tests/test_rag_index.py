import tempfile
import unittest
from pathlib import Path

from rag_index import chunk_pages, search_index, upsert_document


class RagIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "index.sqlite3"

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_search_returns_matching_contract_clause_and_page(self):
        pages = [
            "保险责任\n被保险人身故后，保险公司按合同给付身故保险金。",
            "保费缴纳\n本合同每年交纳保险费，缴费期限为五年。",
        ]
        upsert_document(self.database_path, "寿险.pdf", "hash-1", pages)

        results = search_index(self.database_path, "身故保险金如何给付")

        self.assertTrue(results)
        self.assertEqual(results[0]["page_number"], 1)
        self.assertIn("身故保险金", results[0]["content"])

    def test_chunk_pages_keeps_page_numbers_and_bounds_chunk_size(self):
        chunks = chunk_pages(["标题\n" + "身故责任条款。" * 200], max_chars=120, overlap=20)

        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(chunk["page_number"] == 1 for chunk in chunks))
        self.assertTrue(all(len(chunk["content"]) <= 120 for chunk in chunks))

    def test_index_redacts_national_id_and_mobile_numbers(self):
        chunks = chunk_pages(["投保人信息\n证件号码 11010519491231002X，联系电话 13800138000"])

        self.assertEqual(len(chunks), 1)
        self.assertNotIn("11010519491231002X", chunks[0]["content"])
        self.assertNotIn("13800138000", chunks[0]["content"])

    def test_reindex_replaces_old_chunks_for_same_file(self):
        upsert_document(self.database_path, "保单.pdf", "old", ["旧版条款\n旧责任内容。"])
        upsert_document(self.database_path, "保单.pdf", "new", ["新版条款\n新责任内容。"])

        results = search_index(self.database_path, "新版责任")

        self.assertTrue(results)
        self.assertIn("新版", results[0]["content"])
        self.assertTrue(all("旧版" not in result["content"] for result in results))


if __name__ == "__main__":
    unittest.main()