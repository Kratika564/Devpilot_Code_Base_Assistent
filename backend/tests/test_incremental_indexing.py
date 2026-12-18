from pathlib import Path
from types import SimpleNamespace
import uuid

from git import Repo
from openai import APIConnectionError
import pytest
from sqlalchemy import delete, select

from auth import hash_password
from database import SessionLocal
from models import EMBEDDING_DIMENSION, CodeChunk, File, Repository, User
from services.embedding_service import EmbeddingError
from services.indexing_service import run_repository_indexing


class _CountingEmbedClient:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.embedded_inputs: list[str] = []
        self.embeddings = SimpleNamespace(create=self._create)

    def _create(self, model: str, input: list[str]):
        if self.fail:
            raise APIConnectionError(request=SimpleNamespace(url="https://api.openai.com"))
        self.embedded_inputs.extend(input)
        return SimpleNamespace(
            data=[
                SimpleNamespace(
                    index=i,
                    embedding=[float(len(t) % 7 + 1)] + [0.0] * (EMBEDDING_DIMENSION - 1),
                )
                for i, t in enumerate(input)
            ]
        )


@pytest.fixture
def cleanup_db_users():
    emails: list[str] = []
    yield emails
    if emails:
        with SessionLocal() as db:
            db.execute(delete(User).where(User.email.in_(emails)))
            db.commit()


def _commit_repo(git_repo: Repo, message: str) -> str:
    git_repo.git.add(A=True)
    commit = git_repo.index.commit(message)
    return commit.hexsha


def test_incremental_indexing_commits_renames_deletes_empty_and_failure_safety(
    tmp_path: Path, cleanup_db_users: list[str]
):
    repo_dir = tmp_path / "inc_repo"
    repo_dir.mkdir(parents=True)

    git_repo = Repo.init(repo_dir)
    with git_repo.config_writer() as cfg:
        cfg.set_value("user", "name", "DevPilot Test")
        cfg.set_value("user", "email", "test@example.com")

    try:
        (repo_dir / "alpha.py").write_text(
            "def alpha():\n    return 'v1'\n", encoding="utf-8"
        )
        (repo_dir / "beta.py").write_text(
            "def beta():\n    return 'unchanged'\n", encoding="utf-8"
        )
        (repo_dir / "old_name.py").write_text(
            "def legacy():\n    return 42\n", encoding="utf-8"
        )
        sha_1 = _commit_repo(git_repo, "initial commit")

        suffix = uuid.uuid4().hex[:8]
        email = f"inc_{suffix}@example.com"
        cleanup_db_users.append(email)

        with SessionLocal() as db:
            user = User(
                id=uuid.uuid4(),
                username=f"inc_{suffix}",
                email=email,
                hashed_password=hash_password("StrongPassword123!"),
            )
            repo = Repository(
                id=uuid.uuid4(),
                user_id=user.id,
                name="inc-repo",
                github_url=f"https://github.com/octocat/inc-{suffix}",
                local_path=str(repo_dir),
                latest_commit_sha=sha_1,
                indexed_commit_sha=None,
                indexing_status="pending",
            )
            db.add_all([user, repo])
            db.commit()
            repo_id = repo.id

            # 1. Initial index
            client_1 = _CountingEmbedClient()
            s1 = run_repository_indexing(repo_id, db, embedding_client=client_1)
            assert s1.indexing_status == "completed"
            assert s1.indexed_commit_sha == sha_1
            assert s1.files_added == 3
            assert s1.chunks_embedded == 3
            assert len(client_1.embedded_inputs) == 3

            beta_chunk_before = db.scalar(
                select(CodeChunk)
                .join(File, CodeChunk.file_id == File.id)
                .where(File.repository_id == repo_id, File.file_path == "beta.py")
            )
            assert beta_chunk_before is not None
            beta_chunk_id = beta_chunk_before.id

            # 2. Re-index unchanged repository -> zero embeddings generated
            client_2 = _CountingEmbedClient()
            s2 = run_repository_indexing(repo_id, db, embedding_client=client_2)
            assert s2.files_added == 0
            assert s2.files_modified == 0
            assert s2.files_deleted == 0
            assert s2.files_unchanged == 3
            assert s2.chunks_embedded == 0
            assert len(client_2.embedded_inputs) == 0

            # 3. Modify alpha.py and add gamma.py (leave beta.py and old_name.py untouched)
            (repo_dir / "alpha.py").write_text(
                "def alpha():\n    return 'v2_updated'\n", encoding="utf-8"
            )
            (repo_dir / "gamma.py").write_text(
                "def gamma():\n    return 'new_file'\n", encoding="utf-8"
            )
            sha_2 = _commit_repo(git_repo, "modify alpha and add gamma")

            client_3 = _CountingEmbedClient()
            s3 = run_repository_indexing(repo_id, db, embedding_client=client_3)
            assert s3.previous_commit_sha == sha_1
            assert s3.indexed_commit_sha == sha_2
            assert s3.files_added == 1
            assert s3.files_modified == 1
            assert s3.files_deleted == 0
            assert s3.files_unchanged == 2
            assert s3.chunks_embedded == 2
            assert len(client_3.embedded_inputs) == 2
            assert all("beta" not in txt for txt in client_3.embedded_inputs)
            assert any("v2_updated" in txt for txt in client_3.embedded_inputs)
            assert any("gamma" in txt for txt in client_3.embedded_inputs)

            # Verify beta.py chunk was NOT replaced/re-created
            beta_chunk_after = db.scalar(
                select(CodeChunk)
                .join(File, CodeChunk.file_id == File.id)
                .where(File.repository_id == repo_id, File.file_path == "beta.py")
            )
            assert beta_chunk_after is not None
            assert beta_chunk_after.id == beta_chunk_id

            # Verify outdated alpha.py chunk was replaced cleanly
            alpha_chunks = db.scalars(
                select(CodeChunk)
                .join(File, CodeChunk.file_id == File.id)
                .where(File.repository_id == repo_id, File.file_path == "alpha.py")
            ).all()
            assert len(alpha_chunks) == 1
            assert "v2_updated" in alpha_chunks[0].content

            # 4. Rename old_name.py -> renamed_name.py
            (repo_dir / "old_name.py").rename(repo_dir / "renamed_name.py")
            sha_3 = _commit_repo(git_repo, "rename old_name to renamed_name")

            client_4 = _CountingEmbedClient()
            s4 = run_repository_indexing(repo_id, db, embedding_client=client_4)
            assert s4.indexed_commit_sha == sha_3
            assert s4.files_deleted == 1
            assert s4.files_added == 1
            assert db.scalar(
                select(File).where(
                    File.repository_id == repo_id, File.file_path == "old_name.py"
                )
            ) is None
            assert db.scalar(
                select(File).where(
                    File.repository_id == repo_id, File.file_path == "renamed_name.py"
                )
            ) is not None

            # 5. Delete gamma.py
            (repo_dir / "gamma.py").unlink()
            sha_4 = _commit_repo(git_repo, "delete gamma.py")

            client_5 = _CountingEmbedClient()
            s5 = run_repository_indexing(repo_id, db, embedding_client=client_5)
            assert s5.indexed_commit_sha == sha_4
            assert s5.files_deleted == 1
            assert s5.chunks_embedded == 0
            assert db.scalar(
                select(File).where(
                    File.repository_id == repo_id, File.file_path == "gamma.py"
                )
            ) is None

            # 6. Empty commit
            sha_5 = git_repo.index.commit("empty commit").hexsha
            client_6 = _CountingEmbedClient()
            s6 = run_repository_indexing(repo_id, db, embedding_client=client_6)
            assert s6.indexed_commit_sha == sha_5
            assert s6.files_added == 0
            assert s6.files_modified == 0
            assert s6.files_deleted == 0
            assert s6.chunks_embedded == 0
            assert len(client_6.embedded_inputs) == 0

            # 7. Failure during embedding preserves existing working data and previous SHA
            (repo_dir / "alpha.py").write_text(
                "def alpha():\n    return 'v3_failed_first'\n", encoding="utf-8"
            )
            sha_6 = _commit_repo(git_repo, "update alpha v3")

            failing_client = _CountingEmbedClient(fail=True)
            with pytest.raises(EmbeddingError):
                run_repository_indexing(
                    repo_id, db, embedding_client=failing_client
                )

            repo_after_fail = db.get(Repository, repo_id)
            assert repo_after_fail is not None
            assert repo_after_fail.indexing_status == "failed"
            assert repo_after_fail.indexed_commit_sha == sha_5

            # Old v2 working chunk is still intact!
            alpha_after_fail = db.scalars(
                select(CodeChunk)
                .join(File, CodeChunk.file_id == File.id)
                .where(File.repository_id == repo_id, File.file_path == "alpha.py")
            ).all()
            assert len(alpha_after_fail) == 1
            assert "v2_updated" in alpha_after_fail[0].content

            # Retry succeeds and advances indexed_commit_sha to sha_6
            retry_client = _CountingEmbedClient()
            s7 = run_repository_indexing(repo_id, db, embedding_client=retry_client)
            assert s7.indexing_status == "completed"
            assert s7.previous_commit_sha == sha_5
            assert s7.indexed_commit_sha == sha_6
            assert s7.files_modified == 1
            assert s7.chunks_embedded == 1
    finally:
        git_repo.close()
