from datetime import datetime
from typing import Literal
import uuid

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    computed_field,
    field_validator,
)

from services.git_service import parse_github_url
from services.indexing_service import get_indexing_progress


class UserRegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=100)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Username must be at least 3 non-whitespace characters")
        return cleaned

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class UserLoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    username: str
    email: EmailStr
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


class RepositoryCreateRequest(BaseModel):
    github_url: str = Field(min_length=1, max_length=500)

    @field_validator("github_url")
    @classmethod
    def validate_github_url(cls, value: str) -> str:
        return parse_github_url(value).canonical_url


class RepositoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    name: str
    github_url: str
    latest_commit_sha: str | None
    indexed_commit_sha: str | None = None
    indexing_status: str
    created_at: datetime

    @computed_field
    @property
    def owner(self) -> str:
        return parse_github_url(self.github_url).owner

    @computed_field
    @property
    def indexing_progress(self) -> str | None:
        return get_indexing_progress(self.id)


class RepositoryIndexResponse(BaseModel):
    repository_id: uuid.UUID
    indexing_status: str
    previous_commit_sha: str | None = None
    indexed_commit_sha: str | None = None
    files_added: int = 0
    files_modified: int = 0
    files_deleted: int = 0
    files_indexed: int
    files_unchanged: int
    files_removed: int
    files_skipped: int
    chunks_created: int
    chunks_embedded: int
    chunks_unchanged: int
    total_chunks: int
    languages: dict[str, int]


class ProviderInfoResponse(BaseModel):
    name: Literal["openai", "gemini", "ollama"]
    default_model: str
    models: list[str]


class AskQuestionRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    provider: Literal["openai", "gemini", "ollama"] | None = None
    model: str | None = Field(default=None, max_length=100)
    conversation_id: uuid.UUID | None = None

    @field_validator("question")
    @classmethod
    def validate_question(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Question cannot be empty")
        return cleaned


class CitationResponse(BaseModel):
    file_path: str
    start_line: int
    end_line: int
    language: str | None
    similarity: float


class AskQuestionResponse(BaseModel):
    conversation_id: uuid.UUID
    repository_id: uuid.UUID
    provider: str
    model: str
    answer: str
    found_relevant_context: bool
    citations: list[CitationResponse]


class ConversationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    repository_id: uuid.UUID
    title: str
    created_at: datetime


class MessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    conversation_id: uuid.UUID
    role: str
    content: str
    created_at: datetime
