from dataclasses import dataclass
import hashlib
import logging
import os
from pathlib import Path
from typing import Any
import uuid

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session
from tree_sitter_language_pack import get_parser

from models import CodeChunk, File, Repository
from services.git_service import (
    MAX_REPO_SIZE_BYTES,
    RepositoryTooLargeError,
    fetch_latest_commit,
    get_commit_diff_changes,
)

logger = logging.getLogger(__name__)
_INDEXING_PROGRESS: dict[uuid.UUID, str] = {}


def get_indexing_progress(repository_id: uuid.UUID) -> str | None:
    return _INDEXING_PROGRESS.get(repository_id)


def _set_indexing_progress(repository_id: uuid.UUID, message: str | None) -> None:
    if message is None:
        _INDEXING_PROGRESS.pop(repository_id, None)
    else:
        _INDEXING_PROGRESS[repository_id] = message

MAX_INDEX_FILE_SIZE_KB = int(os.getenv("MAX_INDEX_FILE_SIZE_KB", "512"))
if MAX_INDEX_FILE_SIZE_KB <= 0:
    raise RuntimeError("MAX_INDEX_FILE_SIZE_KB must be a positive integer")
MAX_INDEX_FILE_SIZE_BYTES = MAX_INDEX_FILE_SIZE_KB * 1024

DEFAULT_MAX_CHUNK_LINES = 60
DEFAULT_OVERLAP_LINES = 15
DEFAULT_MAX_CHUNK_CHARS = 3000

# 15 supported programming languages mapped by lowercase file extension.
EXTENSION_LANGUAGE_MAP: dict[str, str] = {
    ".py": "python",
    ".pyw": "python",
    ".java": "java",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "typescript",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".hxx": "cpp",
    ".cs": "csharp",
    ".go": "go",
    ".rs": "rust",
    ".php": "php",
    ".rb": "ruby",
    ".swift": "swift",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
}

IGNORED_DIRS: set[str] = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".venv",
    "venv",
    "env",
    ".virtualenv",
    "virtualenv",
    ".conda",
    "conda",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    "dist",
    "build",
    "out",
    "target",
    "bin",
    "obj",
    ".next",
    ".nuxt",
    ".vite",
    ".turbo",
    ".parcel-cache",
    ".cache",
    "coverage",
    "htmlcov",
    ".gradle",
    ".idea",
    ".vscode",
}

IGNORED_FILENAMES: set[str] = {
    ".env",
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".htpasswd",
    ".secrets",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "pipfile.lock",
    "cargo.lock",
    "composer.lock",
    "gemfile.lock",
    "go.sum",
    "uv.lock",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
    "credentials.json",
    "service-account.json",
    "serviceaccount.json",
}

IGNORED_SUFFIXES: tuple[str, ...] = (
    ".min.js",
    ".min.css",
    ".bundle.js",
    ".bundle.css",
    ".chunk.js",
    ".map",
    ".pb.go",
    ".g.cs",
    ".designer.cs",
    ".generated.cs",
    ".generated.ts",
    ".generated.js",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".crt",
    ".cer",
    ".der",
    ".jks",
    ".keystore",
    ".kdbx",
    ".secret",
    ".lock",
)

BINARY_EXTENSIONS: set[str] = {
    ".pyc",
    ".pyo",
    ".pyd",
    ".so",
    ".dll",
    ".exe",
    ".bin",
    ".class",
    ".jar",
    ".war",
    ".wasm",
    ".o",
    ".a",
    ".lib",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".pdf",
    ".zip",
    ".tar",
    ".gz",
    ".7z",
    ".rar",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".mp3",
    ".mp4",
    ".mov",
    ".avi",
    ".db",
    ".sqlite",
    ".sqlite3",
}


class IndexingError(RuntimeError):
    """Raised when repository indexing fails due to invalid path or repository state."""


@dataclass(frozen=True)
class CodeChunkData:
    content: str
    start_line: int
    end_line: int


@dataclass(frozen=True)
class DiscoveredFile:
    relative_path: str
    language: str
    file_hash: str
    content: str


@dataclass(frozen=True)
class IndexingResult:
    files_indexed: int
    files_unchanged: int
    files_removed: int
    files_skipped: int
    chunks_created: int
    languages: dict[str, int]


def detect_language(file_path: Path) -> str | None:
    """Identify one of the 15 supported programming languages by file extension."""
    return EXTENSION_LANGUAGE_MAP.get(file_path.suffix.lower())


def is_ignored_dir(dir_name: str) -> bool:
    lowered = dir_name.lower()
    return (
        lowered in IGNORED_DIRS
        or lowered.endswith(".egg-info")
        or lowered.endswith(".dist-info")
    )


def is_ignored_file(file_path: Path) -> bool:
    name_lower = file_path.name.lower()
    if name_lower == ".env" or name_lower.startswith(".env."):
        return True
    if name_lower in IGNORED_FILENAMES:
        return True
    if name_lower.endswith(IGNORED_SUFFIXES):
        return True
    if file_path.suffix.lower() in BINARY_EXTENSIONS:
        return True
    return False


def _treesitter_language_name(file_path: Path, language: str) -> str:
    if file_path.suffix.lower() == ".tsx":
        return "tsx"
    return language


def _read_text_file_safely(
    file_path: Path, max_bytes: int = MAX_INDEX_FILE_SIZE_BYTES
) -> str | None:
    """Safely read a non-binary UTF-8 text file within size limits without following symlinks."""
    if file_path.is_symlink() or not file_path.is_file():
        return None

    size = file_path.stat().st_size
    if size == 0 or size > max_bytes:
        return None

    raw_bytes = file_path.read_bytes()
    if not raw_bytes or b"\x00" in raw_bytes:
        return None

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return None

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.strip():
        return None
    return normalized


def _chunk_lines(
    lines: list[str],
    start_line_offset: int = 1,
    max_lines: int = DEFAULT_MAX_CHUNK_LINES,
    overlap_lines: int = DEFAULT_OVERLAP_LINES,
    max_chars: int = DEFAULT_MAX_CHUNK_CHARS,
) -> list[CodeChunkData]:
    """Split a list of lines into overlapping, line-aware chunks preserving 1-based lines."""
    if not lines:
        return []

    chunks: list[CodeChunkData] = []
    total = len(lines)
    idx = 0

    while idx < total:
        end_idx = idx
        char_count = 0

        while end_idx < total and (end_idx - idx) < max_lines:
            line_len = len(lines[end_idx]) + (1 if end_idx > idx else 0)
            if end_idx > idx and (char_count + line_len) > max_chars:
                break
            char_count += line_len
            end_idx += 1

        # Guarantee forward progress even if a single line exceeds max_chars.
        if end_idx == idx:
            end_idx = idx + 1

        chunk_text = "\n".join(lines[idx:end_idx])
        if chunk_text.strip():
            chunks.append(
                CodeChunkData(
                    content=chunk_text,
                    start_line=start_line_offset + idx,
                    end_line=start_line_offset + end_idx - 1,
                )
            )

        if end_idx >= total:
            break

        next_idx = max(idx + 1, end_idx - overlap_lines)
        idx = next_idx

    return chunks


def _node_line_span(node) -> tuple[int, int]:
    start_line = node.start_point.row + 1
    end_row = node.end_point.row
    end_col = node.end_point.column
    end_line = end_row if (end_col == 0 and end_row > node.start_point.row) else end_row + 1
    return start_line, max(start_line, end_line)


def _span_char_len(lines: list[str], start_line: int, end_line: int) -> int:
    return sum(len(lines[i]) for i in range(start_line - 1, end_line)) + max(
        0, end_line - start_line
    )


def _collect_treesitter_spans(
    node,
    lines: list[str],
    max_lines: int,
    max_chars: int,
) -> list[tuple[int, int]]:
    """Collect syntax-aligned line spans, descending into oversized container nodes."""
    start_line, end_line = _node_line_span(node)
    line_count = end_line - start_line + 1
    char_count = _span_char_len(lines, start_line, end_line)

    if line_count <= max_lines and char_count <= max_chars:
        return [(start_line, end_line)]

    named_children = node.named_children
    if len(named_children) <= 1:
        # Unwrap single-child wrappers (e.g. a class body block) if they expose finer children.
        if len(named_children) == 1 and named_children[0].named_children:
            return _collect_treesitter_spans(
                named_children[0], lines, max_lines, max_chars
            )
        return [(start_line, end_line)]

    spans: list[tuple[int, int]] = []
    cursor = start_line

    for child in named_children:
        child_start, child_end = _node_line_span(child)
        if child_start > cursor:
            gap_text = "\n".join(lines[cursor - 1 : child_start - 1])
            if gap_text.strip():
                spans.append((cursor, child_start - 1))

        spans.extend(
            _collect_treesitter_spans(child, lines, max_lines, max_chars)
        )
        cursor = max(cursor, child_end + 1)

    if cursor <= end_line:
        tail_text = "\n".join(lines[cursor - 1 : end_line])
        if tail_text.strip():
            spans.append((cursor, end_line))

    return spans


def chunk_code(
    content: str,
    language: str | None = None,
    ts_language: str | None = None,
    max_lines: int = DEFAULT_MAX_CHUNK_LINES,
    overlap_lines: int = DEFAULT_OVERLAP_LINES,
    max_chars: int = DEFAULT_MAX_CHUNK_CHARS,
) -> list[CodeChunkData]:
    """Parse code with Tree-sitter when available and split into overlapping line-aware chunks."""
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.strip():
        return []

    lines = normalized.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    if not lines:
        return []

    spans: list[tuple[int, int]] | None = None
    parser_name = ts_language or language
    if parser_name:
        try:
            parser = get_parser(parser_name)
            tree = parser.parse("\n".join(lines).encode("utf-8"))
            if tree is not None and tree.root_node is not None:
                spans = _collect_treesitter_spans(
                    tree.root_node, lines, max_lines, max_chars
                )
        except Exception:
            spans = None

    if not spans:
        return _chunk_lines(
            lines,
            start_line_offset=1,
            max_lines=max_lines,
            overlap_lines=overlap_lines,
            max_chars=max_chars,
        )

    # Group consecutive small syntax spans and split oversized spans with line overlap.
    chunks: list[CodeChunkData] = []
    group_start: int | None = None
    group_end: int | None = None

    def flush_group() -> None:
        nonlocal group_start, group_end
        if group_start is None or group_end is None:
            return
        group_lines = lines[group_start - 1 : group_end]
        if "\n".join(group_lines).strip():
            chunks.append(
                CodeChunkData(
                    content="\n".join(group_lines),
                    start_line=group_start,
                    end_line=group_end,
                )
            )
        group_start = None
        group_end = None

    for span_start, span_end in spans:
        span_len = span_end - span_start + 1
        span_chars = _span_char_len(lines, span_start, span_end)

        if span_len > max_lines or span_chars > max_chars:
            flush_group()
            sub_lines = lines[span_start - 1 : span_end]
            chunks.extend(
                _chunk_lines(
                    sub_lines,
                    start_line_offset=span_start,
                    max_lines=max_lines,
                    overlap_lines=overlap_lines,
                    max_chars=max_chars,
                )
            )
            continue

        if group_start is None:
            group_start = span_start
            group_end = span_end
            continue

        candidate_lines = span_end - group_start + 1
        candidate_chars = _span_char_len(lines, group_start, span_end)
        if candidate_lines <= max_lines and candidate_chars <= max_chars:
            group_end = span_end
        else:
            prev_len = (group_end - group_start + 1) if group_end is not None else 0
            flush_group()
            # Add bounded line overlap across chunk boundaries without duplicating small chunks.
            overlap = min(overlap_lines, max(0, prev_len // 3))
            candidate_start = max(1, span_start - overlap)
            if (span_end - candidate_start + 1) <= max_lines and _span_char_len(
                lines, candidate_start, span_end
            ) <= max_chars:
                group_start = candidate_start
            else:
                group_start = span_start
            group_end = span_end

    flush_group()
    return chunks


def _discover_single_file(
    repo_root: Path,
    rel_path: str,
    max_file_bytes: int = MAX_INDEX_FILE_SIZE_BYTES,
) -> tuple[DiscoveredFile | None, int]:
    """Safely validate and read a single repository-relative file."""
    normalized_rel = Path(rel_path).as_posix()
    file_path = repo_root / normalized_rel
    if any(is_ignored_dir(part) for part in Path(normalized_rel).parts[:-1]):
        return None, 0

    if file_path.is_symlink() or not file_path.exists() or not file_path.is_file():
        return None, 0

    resolved_file = file_path.resolve()
    if not resolved_file.is_relative_to(repo_root):
        return None, 0

    if is_ignored_file(file_path):
        return None, 0

    language = detect_language(file_path)
    if language is None:
        return None, 0

    file_size = file_path.stat().st_size
    if file_size == 0 or file_size > max_file_bytes:
        return None, 0

    content = _read_text_file_safely(file_path, max_bytes=max_file_bytes)
    if content is None:
        return None, 0

    file_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return (
        DiscoveredFile(
            relative_path=normalized_rel,
            language=language,
            file_hash=file_hash,
            content=content,
        ),
        file_size,
    )


def scan_repository_files(
    repo_dir: str | Path,
    max_file_bytes: int = MAX_INDEX_FILE_SIZE_BYTES,
    max_repo_bytes: int = MAX_REPO_SIZE_BYTES,
) -> tuple[list[DiscoveredFile], int]:
    """Scan a repository directory safely, returning supported text files and skipped count."""
    repo_root = Path(repo_dir).resolve()
    if not repo_root.exists() or not repo_root.is_dir():
        raise IndexingError("Repository local directory does not exist")

    discovered: list[DiscoveredFile] = []
    skipped_count = 0
    total_bytes = 0

    for root, dirs, filenames in os.walk(repo_root, followlinks=False):
        root_path = Path(root)
        # Prune ignored or symlinked directories in-place before descending.
        dirs[:] = sorted(
            d
            for d in dirs
            if not is_ignored_dir(d) and not (root_path / d).is_symlink()
        )

        for filename in sorted(filenames):
            file_path = root_path / filename
            if file_path.is_symlink():
                skipped_count += 1
                continue

            rel_path = file_path.relative_to(repo_root).as_posix()
            item, file_size = _discover_single_file(
                repo_root, rel_path, max_file_bytes=max_file_bytes
            )
            if item is None:
                skipped_count += 1
                continue

            if (total_bytes + file_size) > max_repo_bytes:
                raise RepositoryTooLargeError(
                    "Repository exceeds the maximum allowed indexing size limit"
                )
            total_bytes += file_size
            discovered.append(item)

    return discovered, skipped_count


def index_repository(
    repository: Repository,
    db: Session,
    max_file_bytes: int = MAX_INDEX_FILE_SIZE_BYTES,
    max_repo_bytes: int = MAX_REPO_SIZE_BYTES,
) -> IndexingResult:
    """Discover, parse, chunk, and store repository files and code chunks without duplicates."""
    if not repository.local_path:
        raise IndexingError("Repository does not have a local clone path")

    discovered_files, skipped_count = scan_repository_files(
        repository.local_path,
        max_file_bytes=max_file_bytes,
        max_repo_bytes=max_repo_bytes,
    )

    existing_files = db.scalars(
        select(File).where(File.repository_id == repository.id)
    ).all()
    existing_by_path = {f.file_path: f for f in existing_files}

    seen_paths: set[str] = set()
    files_indexed = 0
    files_unchanged = 0
    files_removed = 0
    chunks_created = 0
    languages: dict[str, int] = {}

    for item in discovered_files:
        seen_paths.add(item.relative_path)
        languages[item.language] = languages.get(item.language, 0) + 1

        existing_file = existing_by_path.get(item.relative_path)
        if existing_file is not None:
            chunk_count = db.scalar(
                select(func.count(CodeChunk.id)).where(
                    CodeChunk.file_id == existing_file.id
                )
            )
            if (
                existing_file.file_hash == item.file_hash
                and existing_file.language == item.language
                and (chunk_count or 0) > 0
            ):
                files_unchanged += 1
                continue

            existing_file.language = item.language
            existing_file.file_hash = item.file_hash
            db.execute(
                delete(CodeChunk).where(CodeChunk.file_id == existing_file.id)
            )
            file_record = existing_file
        else:
            file_record = File(
                id=uuid.uuid4(),
                repository_id=repository.id,
                file_path=item.relative_path,
                language=item.language,
                file_hash=item.file_hash,
            )
            db.add(file_record)
            db.flush()

        ts_lang = _treesitter_language_name(
            Path(item.relative_path), item.language
        )
        chunks = chunk_code(
            item.content, language=item.language, ts_language=ts_lang
        )
        for chunk in chunks:
            db.add(
                CodeChunk(
                    id=uuid.uuid4(),
                    repository_id=repository.id,
                    file_id=file_record.id,
                    content=chunk.content,
                    start_line=chunk.start_line,
                    end_line=chunk.end_line,
                    embedding=None,
                )
            )
        files_indexed += 1
        chunks_created += len(chunks)

    for old_path, old_file in existing_by_path.items():
        if old_path not in seen_paths:
            db.delete(old_file)
            files_removed += 1

    repository.indexing_status = "indexed"
    db.commit()

    return IndexingResult(
        files_indexed=files_indexed,
        files_unchanged=files_unchanged,
        files_removed=files_removed,
        files_skipped=skipped_count,
        chunks_created=chunks_created,
        languages=languages,
    )


@dataclass(frozen=True)
class RepositoryIndexingSummary:
    repository_id: uuid.UUID
    indexing_status: str
    previous_commit_sha: str | None
    indexed_commit_sha: str | None
    files_added: int
    files_modified: int
    files_deleted: int
    files_indexed: int
    files_unchanged: int
    files_removed: int
    files_skipped: int
    chunks_created: int
    chunks_embedded: int
    chunks_unchanged: int
    total_chunks: int
    languages: dict[str, int]


def _chunk_discovered_file(item: DiscoveredFile) -> list[CodeChunkData]:
    ts_lang = _treesitter_language_name(Path(item.relative_path), item.language)
    return chunk_code(item.content, language=item.language, ts_language=ts_lang)


def run_repository_indexing(
    repository_id: uuid.UUID,
    db: Session,
    embedding_client: Any = None,
) -> RepositoryIndexingSummary:
    """Run incremental commit-aware indexing and embedding atomically."""
    from services.embedding_service import EMBEDDING_BATCH_SIZE, generate_embeddings

    repository = db.get(Repository, repository_id)
    if repository is None:
        raise IndexingError("Repository not found")
    if not repository.local_path:
        raise IndexingError("Repository does not have a local clone path")

    repo_root = Path(repository.local_path).resolve()
    if not repo_root.exists() or not repo_root.is_dir():
        raise IndexingError("Repository local directory does not exist")

    previous_sha = repository.indexed_commit_sha
    repository.indexing_status = "indexing"
    db.commit()

    try:
        _set_indexing_progress(repository_id, "Fetching latest repository commit...")
        latest_sha = fetch_latest_commit(repo_root)

        existing_files = db.scalars(
            select(File).where(File.repository_id == repository.id)
        ).all()
        existing_by_path = {f.file_path: f for f in existing_files}

        total_existing_chunks = (
            db.scalar(
                select(func.count(CodeChunk.id)).where(
                    CodeChunk.repository_id == repository.id
                )
            )
            or 0
        )
        unembedded_chunks = (
            db.scalar(
                select(func.count(CodeChunk.id)).where(
                    CodeChunk.repository_id == repository.id,
                    CodeChunk.embedding.is_(None),
                )
            )
            or 0
        )

        # Unchanged repository commit with complete embeddings -> zero work needed.
        if (
            previous_sha is not None
            and latest_sha is not None
            and previous_sha == latest_sha
            and unembedded_chunks == 0
        ):
            repository.latest_commit_sha = latest_sha
            repository.indexing_status = "completed"
            db.commit()
            languages_map: dict[str, int] = {}
            for existing_file in existing_files:
                if existing_file.language:
                    languages_map[existing_file.language] = (
                        languages_map.get(existing_file.language, 0) + 1
                    )
            return RepositoryIndexingSummary(
                repository_id=repository.id,
                indexing_status=repository.indexing_status,
                previous_commit_sha=previous_sha,
                indexed_commit_sha=latest_sha,
                files_added=0,
                files_modified=0,
                files_deleted=0,
                files_indexed=0,
                files_unchanged=len(existing_files),
                files_removed=0,
                files_skipped=0,
                chunks_created=0,
                chunks_embedded=0,
                chunks_unchanged=total_existing_chunks,
                total_chunks=total_existing_chunks,
                languages=languages_map,
            )

        use_full_scan = previous_sha is None or latest_sha is None
        added_items: list[DiscoveredFile] = []
        modified_items: list[DiscoveredFile] = []
        deleted_paths: set[str] = set()
        skipped_count = 0

        if not use_full_scan and previous_sha is not None and latest_sha is not None:
            _set_indexing_progress(repository_id, "Comparing commit changes...")
            diff = get_commit_diff_changes(repo_root, previous_sha, latest_sha)
            if diff.requires_full_scan:
                use_full_scan = True
            else:
                for rel_path in diff.deleted:
                    if rel_path in existing_by_path:
                        deleted_paths.add(rel_path)

                for rel_path in diff.added:
                    item, _size = _discover_single_file(repo_root, rel_path)
                    if item is not None:
                        if rel_path in existing_by_path:
                            modified_items.append(item)
                        else:
                            added_items.append(item)
                    else:
                        skipped_count += 1

                for rel_path in diff.modified:
                    item, _size = _discover_single_file(repo_root, rel_path)
                    if item is not None:
                        if rel_path in existing_by_path:
                            existing_file = existing_by_path[rel_path]
                            has_unembedded = (
                                db.scalar(
                                    select(func.count(CodeChunk.id)).where(
                                        CodeChunk.file_id == existing_file.id,
                                        CodeChunk.embedding.is_(None),
                                    )
                                )
                                or 0
                            ) > 0
                            if (
                                existing_file.file_hash == item.file_hash
                                and existing_file.language == item.language
                                and not has_unembedded
                            ):
                                continue
                            modified_items.append(item)
                        else:
                            added_items.append(item)
                    else:
                        skipped_count += 1
                        if rel_path in existing_by_path:
                            deleted_paths.add(rel_path)

        if use_full_scan:
            _set_indexing_progress(repository_id, "Scanning repository files...")
            discovered_files, skipped_count = scan_repository_files(repo_root)
            seen_paths: set[str] = set()
            for item in discovered_files:
                seen_paths.add(item.relative_path)
                existing_file = existing_by_path.get(item.relative_path)
                if existing_file is not None:
                    total_for_file = (
                        db.scalar(
                            select(func.count(CodeChunk.id)).where(
                                CodeChunk.file_id == existing_file.id
                            )
                        )
                        or 0
                    )
                    embedded_for_file = (
                        db.scalar(
                            select(func.count(CodeChunk.id)).where(
                                CodeChunk.file_id == existing_file.id,
                                CodeChunk.embedding.is_not(None),
                            )
                        )
                        or 0
                    )
                    if (
                        existing_file.file_hash == item.file_hash
                        and existing_file.language == item.language
                        and total_for_file > 0
                        and embedded_for_file == total_for_file
                    ):
                        continue
                    modified_items.append(item)
                else:
                    added_items.append(item)

            for old_path in existing_by_path:
                if old_path not in seen_paths:
                    deleted_paths.add(old_path)

        # Parse and chunk ONLY added and modified files before mutating DB rows.
        files_to_process: list[tuple[DiscoveredFile, bool]] = [
            *((item, False) for item in added_items),
            *((item, True) for item in modified_items),
        ]
        if files_to_process:
            _set_indexing_progress(
                repository_id,
                f"Parsing and chunking {len(files_to_process)} changed files...",
            )

        prepared_entries: list[
            tuple[DiscoveredFile, bool, list[CodeChunkData]]
        ] = []
        chunk_texts: list[str] = []
        for item, is_modified in files_to_process:
            chunks = _chunk_discovered_file(item)
            prepared_entries.append((item, is_modified, chunks))
            for chunk in chunks:
                chunk_texts.append(f"File: {item.relative_path}\n{chunk.content}")

        # Generate embeddings in memory BEFORE deleting/replacing any working DB rows.
        embeddings: list[list[float]] = []
        if chunk_texts:
            total_to_embed = len(chunk_texts)
            for start in range(0, total_to_embed, EMBEDDING_BATCH_SIZE):
                _set_indexing_progress(
                    repository_id,
                    f"Generating embeddings ({start}/{total_to_embed} chunks)...",
                )
                batch = chunk_texts[start : start + EMBEDDING_BATCH_SIZE]
                embeddings.extend(
                    generate_embeddings(
                        batch,
                        batch_size=EMBEDDING_BATCH_SIZE,
                        client=embedding_client,
                    )
                )

        # Commit all additions, modifications, deletions, and commit SHA atomically.
        _set_indexing_progress(repository_id, "Saving updated index to database...")

        for del_path in deleted_paths:
            old_file = existing_by_path.get(del_path)
            if old_file is not None:
                db.delete(old_file)

        emb_idx = 0
        chunks_created = 0
        for item, is_modified, chunks in prepared_entries:
            if is_modified:
                file_record = existing_by_path[item.relative_path]
                file_record.language = item.language
                file_record.file_hash = item.file_hash
                db.execute(
                    delete(CodeChunk).where(CodeChunk.file_id == file_record.id)
                )
            else:
                file_record = File(
                    id=uuid.uuid4(),
                    repository_id=repository.id,
                    file_path=item.relative_path,
                    language=item.language,
                    file_hash=item.file_hash,
                )
                db.add(file_record)
                db.flush()

            for chunk in chunks:
                vector = embeddings[emb_idx]
                emb_idx += 1
                db.add(
                    CodeChunk(
                        id=uuid.uuid4(),
                        repository_id=repository.id,
                        file_id=file_record.id,
                        content=chunk.content,
                        start_line=chunk.start_line,
                        end_line=chunk.end_line,
                        embedding=vector,
                    )
                )
            chunks_created += len(chunks)

        if latest_sha is not None:
            repository.latest_commit_sha = latest_sha
            repository.indexed_commit_sha = latest_sha
        repository.indexing_status = "completed"
        db.commit()

        final_files = db.scalars(
            select(File).where(File.repository_id == repository.id)
        ).all()
        final_total_chunks = (
            db.scalar(
                select(func.count(CodeChunk.id)).where(
                    CodeChunk.repository_id == repository.id
                )
            )
            or 0
        )
        languages_map = {}
        for f in final_files:
            if f.language:
                languages_map[f.language] = languages_map.get(f.language, 0) + 1

        files_unchanged = max(
            0, len(final_files) - len(added_items) - len(modified_items)
        )
        chunks_unchanged = max(0, final_total_chunks - chunks_created)

        return RepositoryIndexingSummary(
            repository_id=repository.id,
            indexing_status=repository.indexing_status,
            previous_commit_sha=previous_sha,
            indexed_commit_sha=repository.indexed_commit_sha,
            files_added=len(added_items),
            files_modified=len(modified_items),
            files_deleted=len(deleted_paths),
            files_indexed=len(added_items) + len(modified_items),
            files_unchanged=files_unchanged,
            files_removed=len(deleted_paths),
            files_skipped=skipped_count,
            chunks_created=chunks_created,
            chunks_embedded=len(embeddings),
            chunks_unchanged=chunks_unchanged,
            total_chunks=final_total_chunks,
            languages=languages_map,
        )
    except Exception:
        db.rollback()
        failed_repo = db.get(Repository, repository_id)
        if failed_repo is not None:
            failed_repo.indexing_status = "failed"
            db.commit()
        raise
    finally:
        _set_indexing_progress(repository_id, None)


def run_repository_indexing_background(repository_id: uuid.UUID) -> None:
    """Background task entry point for indexing and embedding a newly connected repo."""
    from database import SessionLocal

    with SessionLocal() as db:
        try:
            run_repository_indexing(repository_id, db)
        except Exception:
            logger.exception(
                "Background indexing failed for repository %s", repository_id
            )
