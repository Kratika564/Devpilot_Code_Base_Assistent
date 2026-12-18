from pathlib import Path
import uuid

import pytest
from sqlalchemy import delete, select

from auth import hash_password
from database import SessionLocal
from models import CodeChunk, File, Repository, User
from services.git_service import RepositoryTooLargeError
from services.indexing_service import (
    chunk_code,
    index_repository,
    scan_repository_files,
)

LANGUAGE_SAMPLES: dict[str, tuple[str, str]] = {
    "src/app.py": ("python", "def greet(name: str) -> str:\n    return f'Hello {name}'\n"),
    "src/Main.java": (
        "java",
        "public class Main {\n    public static void main(String[] args) {}\n}\n",
    ),
    "src/index.js": ("javascript", "export function add(a, b) {\n  return a + b;\n}\n"),
    "src/app.ts": ("typescript", "export const mul = (a: number, b: number): number => a * b;\n"),
    "src/View.tsx": ("typescript", "export function View() {\n  return <div>Hello</div>;\n}\n"),
    "src/main.c": ("c", "#include <stdio.h>\nint main(void) { return 0; }\n"),
    "src/main.cpp": ("cpp", "#include <iostream>\nint sum(int a, int b) { return a + b; }\n"),
    "src/Program.cs": ("csharp", "namespace App { class Program { static void Main() {} } }\n"),
    "src/main.go": ("go", "package main\nfunc add(a int, b int) int { return a + b }\n"),
    "src/lib.rs": ("rust", "pub fn square(x: i32) -> i32 {\n    x * x\n}\n"),
    "src/index.php": ("php", "<?php\nfunction hello($n) { return 'Hi ' . $n; }\n"),
    "src/app.rb": ("ruby", "def hello(name)\n  \"Hello #{name}\"\nend\n"),
    "src/App.swift": ("swift", "func greet(name: String) -> String {\n    return \"Hi \\(name)\"\n}\n"),
    "src/App.kt": ("kotlin", "fun add(a: Int, b: Int): Int {\n    return a + b\n}\n"),
    "public/index.html": ("html", "<!doctype html>\n<html><body><h1>DevPilot</h1></body></html>\n"),
    "public/styles.css": ("css", "body {\n  margin: 0;\n  color: #111;\n}\n"),
}


@pytest.fixture
def cleanup_db_users():
    emails: list[str] = []
    yield emails
    if emails:
        with SessionLocal() as db:
            db.execute(delete(User).where(User.email.in_(emails)))
            db.commit()


def _write_file(base: Path, rel: str, content: str | bytes) -> None:
    target = base / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        target.write_bytes(content)
    else:
        target.write_text(content, encoding="utf-8")


def test_scan_supports_15_languages_and_filters_ignored_files(tmp_path: Path):
    for rel_path, (_lang, code) in LANGUAGE_SAMPLES.items():
        _write_file(tmp_path, rel_path, code)

    # Ignored directories
    _write_file(tmp_path, ".git/config.py", "x = 1\n")
    _write_file(tmp_path, "node_modules/pkg/index.js", "export const x = 1;\n")
    _write_file(tmp_path, ".venv/lib/site.py", "x = 1\n")
    _write_file(tmp_path, "venv/bin/activate.py", "x = 1\n")
    _write_file(tmp_path, "dist/app.js", "console.log(1);\n")
    _write_file(tmp_path, "build/out.cpp", "int main() { return 0; }\n")
    _write_file(tmp_path, "target/gen.rs", "fn main() {}\n")
    _write_file(tmp_path, "__pycache__/app.py", "x = 1\n")

    # Ignored secrets, generated, lock, binary, unsupported, empty, large files
    _write_file(tmp_path, ".env", "JWT_SECRET_KEY=secret\n")
    _write_file(tmp_path, ".env.production", "API_KEY=secret\n")
    _write_file(tmp_path, "certs/private.pem", "SECRET KEY")
    _write_file(tmp_path, "secrets.json", '{"api_key": "123"}')
    _write_file(tmp_path, "package-lock.json", "{}")
    _write_file(tmp_path, "public/app.min.js", "function a(){return 1}")
    _write_file(tmp_path, "public/app.min.css", "body{margin:0}")
    _write_file(tmp_path, "assets/logo.png", b"\x89PNG\r\n\x1a\n\x00\x00")
    _write_file(tmp_path, "src/binary_disguised.py", b"def a():\x00pass\n")
    _write_file(tmp_path, "src/invalid_utf8.py", b"\xff\xfe\xfddef bad(): pass\n")
    _write_file(tmp_path, "README.md", "# Docs\n")
    _write_file(tmp_path, "notes.txt", "plain text\n")
    _write_file(tmp_path, "src/empty.py", "")
    _write_file(tmp_path, "src/whitespace.js", "   \n\t\n")
    _write_file(tmp_path, "src/large.py", "x = 1\n" * 500)

    discovered, skipped_count = scan_repository_files(tmp_path, max_file_bytes=1024)
    discovered_map = {item.relative_path: item for item in discovered}

    assert set(discovered_map.keys()) == set(LANGUAGE_SAMPLES.keys())
    for rel_path, (expected_lang, _code) in LANGUAGE_SAMPLES.items():
        assert discovered_map[rel_path].language == expected_lang
    assert skipped_count > 0


def test_scan_enforces_repository_size_limit(tmp_path: Path):
    _write_file(tmp_path, "a.py", "a = 1\n" * 50)
    _write_file(tmp_path, "b.py", "b = 2\n" * 50)

    with pytest.raises(RepositoryTooLargeError):
        scan_repository_files(tmp_path, max_file_bytes=1000, max_repo_bytes=400)


def test_chunk_code_preserves_exact_line_numbers_and_overlap_with_treesitter():
    functions = [
        f"def func_{i}(x: int) -> int:\n"
        f"    step1 = x + {i}\n"
        f"    step2 = step1 * 2\n"
        f"    return step2\n"
        for i in range(15)
    ]
    source = "\n".join(functions)
    lines = source.splitlines()

    chunks = chunk_code(
        source,
        language="python",
        max_lines=16,
        overlap_lines=4,
        max_chars=600,
    )

    assert len(chunks) >= 3
    for chunk in chunks:
        assert chunk.start_line >= 1
        assert chunk.end_line >= chunk.start_line
        assert chunk.end_line <= len(lines)
        expected = "\n".join(lines[chunk.start_line - 1 : chunk.end_line])
        assert chunk.content == expected

    # Verify consecutive chunks cover the file with overlapping lines
    assert chunks[0].start_line == 1
    assert chunks[-1].end_line == len(lines)
    assert any(
        chunks[i].start_line <= chunks[i - 1].end_line
        for i in range(1, len(chunks))
    )


@pytest.mark.parametrize("rel_path,sample", list(LANGUAGE_SAMPLES.items()))
def test_chunk_code_supports_all_15_languages(
    rel_path: str, sample: tuple[str, str]
):
    language, code = sample
    ts_language = "tsx" if rel_path.endswith(".tsx") else language
    chunks = chunk_code(code, language=language, ts_language=ts_language)
    lines = code.splitlines()

    assert len(chunks) >= 1
    for chunk in chunks:
        assert chunk.start_line >= 1
        assert chunk.end_line <= len(lines)
        assert chunk.content == "\n".join(lines[chunk.start_line - 1 : chunk.end_line])


def test_chunk_code_fallback_when_treesitter_unavailable():
    lines_src = [f"line_{i} = {i}" for i in range(1, 41)]
    source = "\n".join(lines_src) + "\n"

    chunks = chunk_code(
        source,
        language="unknown_lang",
        max_lines=12,
        overlap_lines=3,
        max_chars=500,
    )

    assert len(chunks) >= 4
    for i, chunk in enumerate(chunks):
        expected = "\n".join(lines_src[chunk.start_line - 1 : chunk.end_line])
        assert chunk.content == expected
        if i > 0:
            assert chunk.start_line == chunks[i - 1].end_line - 3 + 1

    assert chunk_code("", language="python") == []
    assert chunk_code("   \n\n", language="python") == []


def test_index_repository_persists_and_deduplicates_on_reindex(
    tmp_path: Path, cleanup_db_users: list[str]
):
    _write_file(
        tmp_path,
        "app.py",
        "def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n",
    )
    _write_file(
        tmp_path,
        "web/index.ts",
        "export function greet(user: string): string {\n  return `Hi ${user}`;\n}\n",
    )
    _write_file(tmp_path, "empty.py", "")
    _write_file(tmp_path, "notes.txt", "ignored")

    suffix = uuid.uuid4().hex[:8]
    email = f"indexer_{suffix}@example.com"
    cleanup_db_users.append(email)

    with SessionLocal() as db:
        user = User(
            id=uuid.uuid4(),
            username=f"indexer_{suffix}",
            email=email,
            hashed_password=hash_password("StrongPassword123!"),
        )
        repo = Repository(
            id=uuid.uuid4(),
            user_id=user.id,
            name="sample-repo",
            github_url=f"https://github.com/octocat/sample-{suffix}",
            local_path=str(tmp_path),
            indexing_status="pending",
        )
        db.add_all([user, repo])
        db.commit()

        # First index
        first = index_repository(repo, db)
        assert first.files_indexed == 2
        assert first.files_unchanged == 0
        assert first.chunks_created >= 2
        assert first.languages == {"python": 1, "typescript": 1}
        assert repo.indexing_status == "indexed"

        files_after_first = db.scalars(
            select(File).where(File.repository_id == repo.id)
        ).all()
        chunks_after_first = db.scalars(
            select(CodeChunk).where(CodeChunk.repository_id == repo.id)
        ).all()
        assert {f.file_path for f in files_after_first} == {"app.py", "web/index.ts"}
        assert len(chunks_after_first) == first.chunks_created
        assert all(c.embedding is None for c in chunks_after_first)

        # Second index with no changes -> zero duplicates
        second = index_repository(repo, db)
        assert second.files_indexed == 0
        assert second.files_unchanged == 2
        assert second.files_removed == 0
        assert second.chunks_created == 0

        files_after_second = db.scalars(
            select(File).where(File.repository_id == repo.id)
        ).all()
        chunks_after_second = db.scalars(
            select(CodeChunk).where(CodeChunk.repository_id == repo.id)
        ).all()
        assert len(files_after_second) == len(files_after_first)
        assert len(chunks_after_second) == len(chunks_after_first)

        # Modify app.py, delete web/index.ts, add main.go -> reindex updates cleanly
        _write_file(
            tmp_path,
            "app.py",
            "def add(a, b, c):\n    return a + b + c\n",
        )
        (tmp_path / "web/index.ts").unlink()
        _write_file(tmp_path, "main.go", "package main\nfunc main() {}\n")

        third = index_repository(repo, db)
        assert third.files_indexed == 2
        assert third.files_unchanged == 0
        assert third.files_removed == 1

        files_after_third = db.scalars(
            select(File).where(File.repository_id == repo.id)
        ).all()
        assert {f.file_path for f in files_after_third} == {"app.py", "main.go"}
