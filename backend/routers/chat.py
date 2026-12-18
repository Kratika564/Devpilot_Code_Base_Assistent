import asyncio
import json
from typing import Any
import uuid

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from auth import get_current_user, verify_resource_owner
from database import SessionLocal, get_db
from models import Conversation, Message, Repository, User
from schemas import (
    AskQuestionRequest,
    AskQuestionResponse,
    CitationResponse,
    ConversationResponse,
    MessageResponse,
    ProviderInfoResponse,
)
from services.embedding_service import EmbeddingError, EmbeddingRateLimitError
from services.llm_provider import (
    LLMModelNotAvailableError,
    LLMProviderError,
    LLMRateLimitError,
    OllamaProvider,
    OpenAIProvider,
)
from services.rag_service import (
    MISSING_CONTEXT_RESPONSE,
    RAG_SYSTEM_PROMPT,
    RAGAnswer,
    ask_repository_question,
    build_rag_answer,
    prepare_rag_turn,
    save_rag_turn,
)

router = APIRouter(prefix="/api", tags=["chat"])


def _to_ask_response(result: RAGAnswer) -> AskQuestionResponse:
    return AskQuestionResponse(
        conversation_id=result.conversation_id,
        repository_id=result.repository_id,
        provider=result.provider,
        model=result.model,
        answer=result.answer,
        found_relevant_context=result.found_relevant_context,
        citations=[
            CitationResponse(
                file_path=c.file_path,
                start_line=c.start_line,
                end_line=c.end_line,
                language=c.language,
                similarity=c.similarity,
            )
            for c in result.citations
        ],
    )


def _format_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _next_stream_chunk(stream: Any) -> tuple[str | None, bool]:
    try:
        return next(stream), False
    except StopIteration:
        return None, True


@router.get("/chat/providers", response_model=list[ProviderInfoResponse])
def list_llm_providers(_current_user: User = Depends(get_current_user)):
    providers = [OpenAIProvider(), OllamaProvider()]
    return [
        ProviderInfoResponse(
            name=p.name,  # type: ignore[arg-type]
            default_model=p.default_model(),
            models=p.available_models(),
        )
        for p in providers
    ]


@router.post(
    "/repositories/{repository_id}/ask",
    response_model=AskQuestionResponse,
)
def ask_question(
    repository_id: uuid.UUID,
    payload: AskQuestionRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        result = ask_repository_question(
            repository_id=repository_id,
            question=payload.question,
            user=current_user,
            db=db,
            provider_name=payload.provider,
            model=payload.model,
            conversation_id=payload.conversation_id,
        )
    except (LLMModelNotAvailableError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except (EmbeddingRateLimitError, LLMRateLimitError) as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc
    except (EmbeddingError, LLMProviderError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    return _to_ask_response(result)


@router.post("/repositories/{repository_id}/ask/stream")
async def stream_question(
    repository_id: uuid.UUID,
    payload: AskQuestionRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        prepared = prepare_rag_turn(
            repository_id=repository_id,
            question=payload.question,
            user=current_user,
            db=db,
            provider_name=payload.provider,
            model=payload.model,
            conversation_id=payload.conversation_id,
        )
    except (LLMModelNotAvailableError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except (EmbeddingRateLimitError, LLMRateLimitError) as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc
    except (EmbeddingError, LLMProviderError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    async def event_stream():
        if not prepared.found_relevant_context:
            if await request.is_disconnected():
                return
            with SessionLocal() as save_db:
                save_rag_turn(prepared, MISSING_CONTEXT_RESPONSE, save_db)
            yield _format_sse("chunk", {"delta": MISSING_CONTEXT_RESPONSE})
            done_payload = _to_ask_response(
                build_rag_answer(prepared, MISSING_CONTEXT_RESPONSE)
            ).model_dump(mode="json")
            yield _format_sse("done", done_payload)
            return

        token_stream = prepared.provider.stream_generate(
            system_prompt=RAG_SYSTEM_PROMPT,
            messages=prepared.llm_messages,
            model=prepared.model,
        )
        answer_parts: list[str] = []

        try:
            while True:
                if await request.is_disconnected():
                    return

                chunk, is_done = await anyio.to_thread.run_sync(
                    _next_stream_chunk, token_stream
                )
                if is_done:
                    break
                if chunk:
                    answer_parts.append(chunk)
                    if await request.is_disconnected():
                        return
                    yield _format_sse("chunk", {"delta": chunk})

            full_answer = "".join(answer_parts).strip()
            if not full_answer:
                raise LLMProviderError("Provider returned an empty streamed response")

            if await request.is_disconnected():
                return

            with SessionLocal() as save_db:
                save_rag_turn(prepared, full_answer, save_db)

            done_payload = _to_ask_response(
                build_rag_answer(prepared, full_answer)
            ).model_dump(mode="json")
            yield _format_sse("done", done_payload)
        except asyncio.CancelledError:
            raise
        except LLMRateLimitError as exc:
            yield _format_sse(
                "error", {"code": "rate_limit", "detail": str(exc)}
            )
        except LLMProviderError as exc:
            yield _format_sse(
                "error", {"code": "provider_error", "detail": str(exc)}
            )
        except Exception:
            yield _format_sse(
                "error",
                {"code": "internal_error", "detail": "Streaming response failed"},
            )
        finally:
            if hasattr(token_stream, "close"):
                token_stream.close()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get(
    "/repositories/{repository_id}/conversations",
    response_model=list[ConversationResponse],
)
def list_repository_conversations(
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

    return db.scalars(
        select(Conversation)
        .where(
            Conversation.repository_id == repository_id,
            Conversation.user_id == current_user.id,
        )
        .order_by(Conversation.created_at.desc())
    ).all()


@router.get(
    "/conversations/{conversation_id}/messages",
    response_model=list[MessageResponse],
)
def list_conversation_messages(
    conversation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )
    verify_resource_owner(conversation.user_id, current_user)

    return db.scalars(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.asc())
    ).all()
