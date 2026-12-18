import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from auth import get_current_user, verify_resource_owner
from database import get_db
from models import Repository, User
from schemas import (
    RepositoryCreateRequest,
    RepositoryIndexResponse,
    RepositoryResponse,
)
from services.embedding_service import EmbeddingError, EmbeddingRateLimitError
from services.git_service import (
    GitCloneError,
    InvalidGitHubURLError,
    RepositoryTooLargeError,
    clone_repository,
    delete_repository_directory,
    parse_github_url,
)
from services.indexing_service import (
    IndexingError,
    run_repository_indexing,
    run_repository_indexing_background,
)

router = APIRouter(prefix="/api/repositories", tags=["repositories"])


@router.post(
    "",
    response_model=RepositoryResponse,
    status_code=status.HTTP_201_CREATED,
)
def connect_repository(
    payload: RepositoryCreateRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        repo_info = parse_github_url(payload.github_url)
    except InvalidGitHubURLError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    existing = db.scalar(
        select(Repository).where(
            Repository.user_id == current_user.id,
            func.lower(Repository.github_url) == repo_info.canonical_url.lower(),
        )
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Repository is already connected",
        )

    repo_id = uuid.uuid4()
    try:
        cloned = clone_repository(
            canonical_url=repo_info.canonical_url,
            user_id=current_user.id,
            repo_id=repo_id,
        )
    except RepositoryTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
        ) from exc
    except GitCloneError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    repository = Repository(
        id=repo_id,
        user_id=current_user.id,
        name=repo_info.name,
        github_url=repo_info.canonical_url,
        local_path=cloned.local_path,
        latest_commit_sha=cloned.latest_commit_sha,
        indexing_status="pending",
    )
    db.add(repository)
    try:
        db.commit()
    except Exception:
        db.rollback()
        delete_repository_directory(cloned.local_path, current_user.id)
        raise
    db.refresh(repository)
    background_tasks.add_task(run_repository_indexing_background, repository.id)
    return repository


@router.post(
    "/{repository_id}/index",
    response_model=RepositoryIndexResponse,
)
def index_connected_repository(
    repository_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    repository = db.get(Repository, repository_id)
    if repository is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository not found",
        )
    verify_resource_owner(repository.user_id, current_user)

    try:
        summary = run_repository_indexing(repository.id, db)
    except RepositoryTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
        ) from exc
    except (IndexingError, GitCloneError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except EmbeddingRateLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc
    except EmbeddingError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    return RepositoryIndexResponse(
        repository_id=summary.repository_id,
        indexing_status=summary.indexing_status,
        previous_commit_sha=summary.previous_commit_sha,
        indexed_commit_sha=summary.indexed_commit_sha,
        files_added=summary.files_added,
        files_modified=summary.files_modified,
        files_deleted=summary.files_deleted,
        files_indexed=summary.files_indexed,
        files_unchanged=summary.files_unchanged,
        files_removed=summary.files_removed,
        files_skipped=summary.files_skipped,
        chunks_created=summary.chunks_created,
        chunks_embedded=summary.chunks_embedded,
        chunks_unchanged=summary.chunks_unchanged,
        total_chunks=summary.total_chunks,
        languages=summary.languages,
    )


@router.get("", response_model=list[RepositoryResponse])
def list_repositories(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    repositories = db.scalars(
        select(Repository)
        .where(Repository.user_id == current_user.id)
        .order_by(Repository.created_at.desc())
    ).all()
    return repositories


@router.get("/{repository_id}", response_model=RepositoryResponse)
def get_repository(
    repository_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    repository = db.get(Repository, repository_id)
    if repository is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository not found",
        )
    verify_resource_owner(repository.user_id, current_user)
    return repository


@router.delete("/{repository_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_repository(
    repository_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    repository = db.get(Repository, repository_id)
    if repository is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Repository not found",
        )
    verify_resource_owner(repository.user_id, current_user)

    local_path = repository.local_path
    db.delete(repository)
    db.commit()
    delete_repository_directory(local_path, current_user.id)
