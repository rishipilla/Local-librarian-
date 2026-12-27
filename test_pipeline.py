from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any


def write_fixtures(vault: Path) -> None:
    vault.mkdir(parents=True, exist_ok=True)

    (vault / "handbook.md").write_text(
        "# Student Handbook\n\n"
        "Attendance requirement: Students must attend at least 75% of all scheduled classes. "
        "Documented medical leave may be approved by the department head.\n\n"
        "Library access: The library is open from 8:00 AM to 8:00 PM on weekdays.\n",
        encoding="utf-8",
    )
    (vault / "lab_rules.txt").write_text(
        "Lab safety rule: Wear safety goggles and closed-toe shoes before entering the electronics lab. "
        "Report any damaged cable to the lab supervisor immediately.\n",
        encoding="utf-8",
    )
    (vault / "courses.csv").write_text(
        "code,title,credits\n"
        "CS101,Introduction to Programming,4\n"
        "AI204,Applied Machine Learning,3\n"
        "LIB110,Information Literacy,2\n",
        encoding="utf-8",
    )

    from docx import Document

    document = Document()
    document.add_paragraph(
        "Library policy: Students may borrow up to four books for fourteen days. "
        "Late returns are charged a small daily fine."
    )
    document.save(vault / "policy.docx")

    # A valid PDF with no extractable text: exercises the scanned/empty-PDF warning path.
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.write(vault / "empty.pdf")

    # A corrupt PDF: exercises graceful ERROR logging without crashing the pipeline.
    (vault / "corrupt.pdf").write_bytes(b"this is not a valid PDF file")


def print_result_table(results: list[dict[str, Any]]) -> None:
    print("\nIngestion results")
    print("-" * 78)
    print(f"{'file':28} {'status':12} {'chunks':>8}  detail")
    print("-" * 78)
    for item in results:
        detail = item.get("error", "")
        print(f"{item.get('file', '?'):28} {item.get('status', '?'):12} {item.get('chunks', 0):>8}  {detail}")
    print("-" * 78)


def main() -> int:
    parser = argparse.ArgumentParser(description="Librarian ingestion and similarity smoke test")
    parser.add_argument("--strict", action="store_true", help="Require the expected handbook result to pass the similarity gate")
    parser.add_argument("--keep-temp", action="store_true", help="Keep the temporary vault and Chroma directory for inspection")
    args = parser.parse_args()

    temp_root = Path(tempfile.mkdtemp(prefix="librarian-test-"))
    vault_dir = temp_root / "vault_docs"
    chroma_dir = temp_root / "chroma_db"

    # Set environment BEFORE importing ingest because ingest reads these at import time.
    os.environ["VAULT_DIR"] = str(vault_dir)
    os.environ["LIBRARIAN_SCAN_ROOT"] = str(vault_dir)
    os.environ["CHROMA_DIR"] = str(chroma_dir)
    os.environ["CHUNK_SIZE"] = "300"
    os.environ["CHUNK_OVERLAP"] = "40"
    os.environ["SIMILARITY_THRESHOLD"] = "0.35"

    write_fixtures(vault_dir)

    import ingest

    print("Librarian pipeline smoke test")
    print(f"Temp vault:  {vault_dir}")
    print(f"Temp chroma: {chroma_dir}")

    first = ingest.reindex_all(force=False)
    print_result_table(first["results"])
    by_file = {item["file"]: item for item in first["results"]}

    checks: list[tuple[str, bool]] = []
    checks.append(("handbook.md indexed with chunks", by_file.get("handbook.md", {}).get("status") == "indexed" and by_file["handbook.md"].get("chunks", 0) > 0))
    checks.append(("policy.docx indexed with chunks", by_file.get("policy.docx", {}).get("status") == "indexed" and by_file["policy.docx"].get("chunks", 0) > 0))
    checks.append(("courses.csv indexed", by_file.get("courses.csv", {}).get("status") == "indexed"))
    checks.append(("empty.pdf handled without chunks", by_file.get("empty.pdf", {}).get("status") == "indexed" and by_file["empty.pdf"].get("chunks") == 0))
    checks.append(("corrupt.pdf logged as error", by_file.get("corrupt.pdf", {}).get("status") == "error"))

    collection = ingest._get_collection()
    vector_count = collection.count()
    checks.append(("vector collection populated", vector_count > 0))

    second = ingest.reindex_all(force=False)
    second_by_file = {item["file"]: item for item in second["results"]}
    checks.append(("unchanged file skipped by SHA-256", second_by_file.get("handbook.md", {}).get("status") == "skipped"))

    (vault_dir / "handbook.md").write_text(
        "# Student Handbook\n\n"
        "Attendance requirement updated: Students must attend at least 80% of all scheduled classes. "
        "Documented medical leave may be approved by the department head.\n",
        encoding="utf-8",
    )
    changed = ingest.index_file(vault_dir / "handbook.md")
    checks.append(("modified file re-indexed", changed.get("status") == "indexed"))

    current = collection.get(where={"filename": "handbook.md"}, include=["documents"])
    current_text = "\n".join(current.get("documents") or [])
    checks.append(("old chunk replaced cleanly", "75%" not in current_text and "80%" in current_text))

    query_text = "What is the attendance requirement?"
    result = ingest.query(query_text, limit=5)
    distances = (result.get("distances") or [[]])[0]
    documents = (result.get("documents") or [[]])[0]
    metadatas = (result.get("metadatas") or [[]])[0]
    scores = [max(0.0, min(1.0, 1.0 - float(distance))) for distance in distances]

    print("\nSimilarity search")
    print(f"Query: {query_text}")
    print("-" * 78)
    print(f"{'rank':>4}  {'score':>7}  {'source':34} page")
    print("-" * 78)
    for rank, (score, meta) in enumerate(zip(scores, metadatas), start=1):
        filename = meta.get("filename", "unknown")
        page = meta.get("page", 1)
        print(f"{rank:>4}  {score:>7.4f}  {filename:34} p.{page}")
    print("-" * 78)

    best_score = max(scores, default=0.0)
    threshold = float(os.environ.get("SIMILARITY_THRESHOLD", "0.35"))
    top_source = metadatas[0].get("filename") if metadatas else None
    embedding_status = ingest.embedding_status()

    checks.append(("similarity search returned results", bool(documents)))
    checks.append(("similarity scores in [0, 1]", all(0.0 <= score <= 1.0 for score in scores)))
    checks.append(("top source is handbook.md", top_source == "handbook.md"))

    print(f"Embedding backend: {embedding_status}")
    print(f"Top source: {top_source}")
    print(f"Best similarity: {best_score:.4f}")
    print(f"Threshold: {threshold:.2f}")
    print("Gate result:", "PASS — answer allowed" if best_score >= threshold else "REFUSED — below threshold")

    if embedding_status == "fallback":
        print("WARN: FastEmbed is using the emergency deterministic fallback; semantic quality is limited until the local model cache exists.")

    irrelevant = ingest.query("zxqvblorpt mystical quantum pineapple", limit=5)
    irrelevant_scores = [max(0.0, min(1.0, 1.0 - float(d))) for d in (irrelevant.get("distances") or [[]])[0]]
    irrelevant_best = max(irrelevant_scores, default=0.0)
    print(f"Unrelated query best score: {irrelevant_best:.4f} (diagnostic, not a hard assertion)")

    logs = ingest.get_logs(50)
    checks.append(("ring-buffer contains corrupt.pdf error log", any("corrupt.pdf" in item.get("message", "") for item in logs)))

    print("\nChecks")
    print("-" * 78)
    failed = 0
    for name, passed in checks:
        print(f"{'PASS' if passed else 'FAIL'}  {name}")
        if not passed:
            failed += 1
    print("-" * 78)

    if args.strict and (top_source != "handbook.md" or best_score < threshold):
        print("STRICT FAIL: expected handbook.md above the similarity threshold")
        failed += 1

    if args.keep_temp:
        print(f"Kept temp directory: {temp_root}")
    else:
        shutil.rmtree(temp_root, ignore_errors=True)

    if failed:
        print(f"RESULT: {failed} check(s) failed")
        return 1
    print("RESULT: all structural checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
