from __future__ import annotations

import unittest
from pathlib import Path
from threading import Event, Thread
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch
from zipfile import ZipFile

import chromadb
import ingest
import main
from fastapi import HTTPException


class AskEndpointTests(unittest.TestCase):
    def test_model_id_is_discovered_once_and_cached(self) -> None:
        original_model_id = main.LLAMA_MODEL_ID
        original_cache = main._cached_model_id
        main.LLAMA_MODEL_ID = ""
        main._cached_model_id = None
        response = Mock()
        response.json.return_value = {"data": [{"id": "local-model"}]}

        try:
            with patch.object(main.requests, "get", return_value=response) as get:
                self.assertEqual(main._model_id(), "local-model")
                self.assertEqual(main._model_id(), "local-model")
                get.assert_called_once_with(f"{main.LLAMA_BASE_URL}/models", timeout=5)
        finally:
            main.LLAMA_MODEL_ID = original_model_id
            main._cached_model_id = original_cache

    def test_remote_llama_url_is_rejected_before_network_access(self) -> None:
        original_url = main.LLAMA_BASE_URL
        original_cache = main._cached_model_id
        main.LLAMA_BASE_URL = "https://example.com/v1"
        main._cached_model_id = None

        try:
            with patch.object(main.requests, "get") as get:
                with self.assertRaisesRegex(RuntimeError, "loopback IP"):
                    main._model_id()
                get.assert_not_called()
        finally:
            main.LLAMA_BASE_URL = original_url
            main._cached_model_id = original_cache

    def test_ask_limits_retrieval_and_generation(self) -> None:
        search_result = {
            "distances": [[0.1]],
            "documents": [["The library opens at 8 AM."]],
            "metadatas": [[{"filename": "hours.txt", "page": 1}]],
        }
        response = Mock()
        response.json.return_value = {
            "choices": [{"message": {"content": "It opens at 8 AM."}}]
        }

        with (
            patch.object(main.ingest, "query", return_value=search_result) as query,
            patch.object(main.ingest, "list_files", return_value=[{"filename": "hours.txt"}]),
            patch.object(main, "_model_id", return_value="local-model"),
            patch.object(main.requests, "post", return_value=response) as post,
            patch.object(main.ingest, "set_query_generation_active") as generation,
        ):
            result = main.ask(main.AskRequest(question="When does the library open?", filename="hours.txt"))

        query.assert_called_once_with(
            "When does the library open?",
            limit=main.RETRIEVAL_LIMIT,
            filename="hours.txt",
        )
        request_body = post.call_args.kwargs["json"]
        self.assertEqual(request_body["max_tokens"], main.MAX_ANSWER_TOKENS)
        self.assertEqual(
            generation.call_args_list,
            [call(True), call(False), call(True), call(False)],
        )
        self.assertEqual(result["answer"], "It opens at 8 AM. [hours.txt • p.1]")
        self.assertEqual(result["sources"][0]["filename"], "hours.txt")

    def test_generation_priority_is_released_when_local_request_fails(self) -> None:
        search_result = {
            "distances": [[0.1]],
            "documents": [["The library opens at 8 AM."]],
            "metadatas": [[{"filename": "hours.txt", "page": 1}]],
        }

        with (
            patch.object(main.ingest, "query", return_value=search_result),
            patch.object(main, "_model_id", return_value="local-model"),
            patch.object(main.requests, "post", side_effect=main.requests.ConnectionError("offline")),
            patch.object(main.ingest, "set_query_generation_active") as generation,
        ):
            with self.assertRaises(HTTPException) as raised:
                main.ask(main.AskRequest(question="When does the library open?"))

        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(
            generation.call_args_list,
            [call(True), call(False), call(True), call(False)],
        )

    def test_selected_file_must_be_in_the_current_index(self) -> None:
        with (
            patch.object(main.ingest, "list_files", return_value=[]),
            patch.object(main.ingest, "query") as query,
        ):
            with self.assertRaises(HTTPException) as raised:
                main.ask(main.AskRequest(question="Question", filename="../outside.txt"))

        self.assertEqual(raised.exception.status_code, 404)
        query.assert_not_called()

    def test_successful_search_reports_missing_local_model_separately(self) -> None:
        search_result = {
            "distances": [[0.1]],
            "documents": [["Selected document evidence."]],
            "metadatas": [[{"filename": "selected.md", "page": 1}]],
        }
        original_model_id = main.LLAMA_MODEL_ID
        original_cache = main._cached_model_id
        main.LLAMA_MODEL_ID = ""
        main._cached_model_id = None

        try:
            with (
                patch.object(main.ingest, "list_files", return_value=[{"filename": "selected.md"}]),
                patch.object(main.ingest, "query", return_value=search_result) as query,
                patch.object(main.requests, "get", side_effect=main.requests.ConnectionError("offline")),
            ):
                with self.assertRaises(HTTPException) as raised:
                    main.ask(main.AskRequest(question="Question", filename="selected.md"))
        finally:
            main.LLAMA_MODEL_ID = original_model_id
            main._cached_model_id = original_cache

        query.assert_called_once_with(
            "Question",
            limit=main.RETRIEVAL_LIMIT,
            filename="selected.md",
        )
        self.assertIn("Start llama.cpp/llama.app", raised.exception.detail)
        self.assertEqual(raised.exception.status_code, 503)

    def test_search_error_is_returned_with_diagnostic_detail(self) -> None:
        with patch.object(main.ingest, "query", side_effect=ValueError("test Chroma failure")):
            with self.assertRaises(HTTPException) as raised:
                main.ask(main.AskRequest(question="Question"))

        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("ValueError", raised.exception.detail)
        self.assertIn("test Chroma failure", raised.exception.detail)


class LocalScanTests(unittest.TestCase):
    def test_scan_includes_supported_documents_and_skips_private_cache_trees(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / "Documents").mkdir()
            (root / "Documents" / "notes.md").write_text("Local notes", encoding="utf-8")
            (root / "AppData" / "Local").mkdir(parents=True)
            (root / "AppData" / "Local" / "secret.txt").write_text("Do not index", encoding="utf-8")
            (root / ".hidden").mkdir()
            (root / ".hidden" / "hidden.txt").write_text("Do not index", encoding="utf-8")
            (root / "node_modules" / "package").mkdir(parents=True)
            (root / "node_modules" / "package" / "readme.md").write_text("Do not index", encoding="utf-8")
            (root / "installer.exe").write_bytes(b"not searchable")

            with patch.object(ingest, "VAULT_DIR", root):
                paths = list(ingest.iter_supported_files())
                names = {path.relative_to(root).as_posix() for path in paths}

        self.assertEqual(names, {"Documents/notes.md"})

    def test_extracts_text_from_common_office_and_web_documents(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            presentation = root / "notes.pptx"
            with ZipFile(presentation, "w") as archive:
                archive.writestr(
                    "ppt/slides/slide1.xml",
                    '<p:sld xmlns:p="p" xmlns:a="a"><a:t>Project meeting notes</a:t></p:sld>',
                )
            spreadsheet = root / "budget.xlsx"
            with ZipFile(spreadsheet, "w") as archive:
                archive.writestr(
                    "xl/sharedStrings.xml",
                    '<sst xmlns="x"><si><t>Quarterly budget</t></si></sst>',
                )
                archive.writestr(
                    "xl/worksheets/sheet1.xml",
                    '<worksheet xmlns="x"><sheetData><row><c t="s"><v>0</v></c></row></sheetData></worksheet>',
                )
            web_page = root / "report.html"
            web_page.write_text(
                "<html><body><h1>Quarterly report</h1><script>hidden secret</script></body></html>",
                encoding="utf-8",
            )

            presentation_text = " ".join(chunk["text"] for chunk in ingest._extract(presentation))
            spreadsheet_text = " ".join(chunk["text"] for chunk in ingest._extract(spreadsheet))
            web_text = " ".join(chunk["text"] for chunk in ingest._extract(web_page))

        self.assertIn("Project meeting notes", presentation_text)
        self.assertIn("Quarterly budget", spreadsheet_text)
        self.assertIn("Quarterly report", web_text)
        self.assertNotIn("hidden secret", web_text)

    def test_query_filters_to_the_selected_filename(self) -> None:
        collection = Mock()
        collection.count.return_value = 10
        collection.query.return_value = {"documents": [["selected chunk"]]}

        with (
            patch.object(ingest, "_get_collection", return_value=collection),
            patch.object(ingest, "_embed", return_value=[[0.1, 0.2]]) as embed,
        ):
            ingest.query("question", limit=3, filename="Documents/notes.md")

        embed.assert_called_once_with(["question"], prioritize=True)
        collection.query.assert_called_once_with(
            query_embeddings=[[0.1, 0.2]],
            n_results=3,
            include=["documents", "metadatas", "distances"],
            where={"filename": "Documents/notes.md"},
        )

    def test_selected_file_query_works_with_installed_chroma(self) -> None:
        client = chromadb.EphemeralClient()
        collection = client.create_collection("query-test")
        collection.add(
            ids=["selected", "other"],
            documents=["selected evidence", "other evidence"],
            embeddings=[[1.0, 0.0], [0.0, 1.0]],
            metadatas=[
                {"filename": "selected.md"},
                {"filename": "other.md"},
            ],
        )

        with (
            patch.object(ingest, "_get_collection", return_value=collection),
            patch.object(ingest, "_embed", return_value=[[1.0, 0.0]]),
        ):
            result = ingest.query("question", limit=4, filename="selected.md")

        self.assertEqual(result["documents"], [["selected evidence"]])
        self.assertEqual(result["metadatas"][0][0]["filename"], "selected.md")

    def test_index_embeddings_are_batched_to_leave_time_for_queries(self) -> None:
        class EmbeddingModel:
            def __init__(self) -> None:
                self.batch_sizes: list[int] = []

            def embed(self, texts: list[str]) -> list[list[float]]:
                self.batch_sizes.append(len(texts))
                return [[1.0, 0.0] for _ in texts]

        model = EmbeddingModel()
        texts = [f"chunk {index}" for index in range(130)]
        with (
            patch.object(ingest, "_embedding_model", model),
            patch.object(ingest, "_embedding_error", None),
        ):
            vectors = ingest._embed(texts)

        self.assertEqual(len(vectors), len(texts))
        self.assertEqual(model.batch_sizes, [16, 16, 16, 16, 16, 16, 16, 16, 2])

    def test_missing_embedding_model_uses_offline_fallback(self) -> None:
        with (
            patch.object(ingest, "_embedding_model", None),
            patch.object(ingest, "_embedding_error", "model unavailable"),
        ):
            vectors = ingest._embed(["offline document"])

        self.assertEqual(len(vectors), 1)
        self.assertEqual(len(vectors[0]), 384)

    def test_query_priority_can_be_set_while_index_batch_is_embedding(self) -> None:
        embedding_started = Event()
        release_embedding = Event()
        priority_set = Event()

        class BlockingEmbeddingModel:
            def embed(self, texts: list[str]) -> list[list[float]]:
                if texts == ["index"]:
                    embedding_started.set()
                    release_embedding.wait(timeout=5)
                return [[1.0, 0.0] for _ in texts]

        model = BlockingEmbeddingModel()
        with (
            patch.object(ingest, "_embedding_model", model),
            patch.object(ingest, "_embedding_error", None),
        ):
            index_thread = Thread(target=ingest._embed, args=(["index"],))
            priority_thread: Thread | None = None
            index_thread.start()
            try:
                self.assertTrue(embedding_started.wait(timeout=2))

                def set_priority() -> None:
                    ingest.set_query_generation_active(True)
                    priority_set.set()

                priority_thread = Thread(
                    target=set_priority
                )
                priority_thread.start()
                self.assertTrue(priority_set.wait(timeout=1))
            finally:
                release_embedding.set()
                index_thread.join(timeout=2)
                if priority_thread is not None:
                    priority_thread.join(timeout=2)
                ingest.set_query_generation_active(False)


if __name__ == "__main__":
    unittest.main()
