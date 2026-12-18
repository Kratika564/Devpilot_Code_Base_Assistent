# DevPilot 2.0

AI-powered GitHub codebase assistant built with Retrieval-Augmented Generation (RAG), `pgvector`, Tree-sitter, FastAPI, and React.

## Features

- **User Authentication**: Argon2 password hashing (`pwdlib`), JWT Bearer authentication (`PyJWT`), and per-user resource ownership enforcement.
- **GitHub Repository Integration**: Connect and clone public `github.com` repositories via GitPython with URL, size, symlink, and timeout safety guards.
- **Code Discovery, Parsing & Chunking**: Scans 15 programming languages (Python, Java, JavaScript, TypeScript/TSX, C, C++, C#, Go, Rust, PHP, Ruby, Swift, Kotlin, HTML, CSS) using Tree-sitter syntax-aware spans with overlapping line-aware fallback chunking while ignoring secrets, binaries, lock files, virtual environments, and build outputs.
- **Incremental Commit-Aware Indexing**: Tracks `indexed_commit_sha`, fetches upstream commits, diffs added/modified/renamed/deleted files, embeds only new or changed chunks, and applies updates atomically.
- **Embeddings & Vector Search**: Generates 1536-dimension embeddings in batches (`text-embedding-3-small` via OpenAI or `gemini-embedding-001` via Gemini's OpenAI-compatible API) stored in PostgreSQL + `pgvector`.
- **RAG Q&A with SSE Streaming**: Supports OpenAI, Gemini, and local Ollama models, returning grounded answers with file paths and line-level citations, persisted in `conversations` and `messages`.
- **React Developer Dashboard**: Dark-themed SPA with Login/Register, Repository Dashboard, Connect Repository, Streaming Codebase Chat, Code Explorer with syntax and cited-line highlighting, Chat History, and Repository Management.

## Tech Stack

- **Frontend**: React 19, Vite, React Router, Fetch API, CSS
- **Backend**: Python 3.12, FastAPI, SQLAlchemy 2.x, Alembic, Pydantic, GitPython, Tree-sitter
- **Database**: PostgreSQL 16 + `pgvector`
- **LLM & Embeddings**: OpenAI API, Google Gemini (OpenAI-compatible endpoint), Ollama

## Architecture

- **Frontend (`frontend/`, Nginx in Docker or Vite dev server)**: React 19 SPA with React Router, shared `AuthContext`, Fetch + SSE client (`src/services/api.js`), Code Explorer, and Repository Settings.
- **Backend (`backend/`, FastAPI + Uvicorn)**: Modular routers (`auth`, `repositories`, `chat`) backed by services for Git cloning (`git_service.py`), Tree-sitter + incremental indexing (`indexing_service.py`), batched embeddings (`embedding_service.py`), pgvector cosine search (`retrieval_service.py`), LLM providers (`llm_provider.py`), and RAG orchestration (`rag_service.py`).
- **Database (`postgres`, `pgvector/pgvector:pg16`)**: Stores `users`, `repositories`, `files`, `code_chunks` (`vector(1536)`), `conversations`, and `messages`.

## Project Structure

```text
DevPilot/
├── backend/
│   ├── alembic/              # Database migrations
│   ├── routers/              # auth.py, repositories.py, chat.py
│   ├── services/             # git_service.py, indexing_service.py, embedding_service.py, retrieval_service.py, llm_provider.py, rag_service.py
│   ├── tests/                # pytest test suites
│   ├── auth.py               # Argon2 hashing, JWT tokens, get_current_user
│   ├── database.py           # SQLAlchemy engine, SessionLocal, get_db
│   ├── Dockerfile            # Backend image + Alembic startup
│   ├── main.py               # FastAPI application entrypoint
│   ├── models.py             # SQLAlchemy 2.x ORM models
│   ├── requirements.txt      # Backend dependencies
│   └── schemas.py            # Pydantic request/response schemas
├── frontend/
│   ├── src/
│   │   ├── components/       # AppLayout, ProtectedRoute, CodebaseChat, CodeExplorer, ChatHistory, RepositorySettings
│   │   ├── context/          # AuthContext
│   │   ├── pages/            # LoginPage, RegisterPage, DashboardPage, ConnectRepositoryPage, RepositoryWorkspacePage
│   │   ├── services/         # api.js (Fetch + SSE + GitHub tree/file helpers)
│   │   ├── test/             # Vitest + React Testing Library specs
│   │   └── utils/            # syntaxHighlight.js
│   ├── Dockerfile            # Multi-stage Node build + Nginx SPA/SSE proxy
│   ├── nginx.conf
│   ├── package.json
│   └── vite.config.js        # Proxies /api and /health to http://127.0.0.1:8000
├── docker-compose.yml        # PostgreSQL (pgvector), Backend, and Frontend services
├── .env.example              # Environment variable template
└── README.md
```

## Prerequisites

- **Docker Desktop** (with Compose v2)
- *(For local non-Docker dev/tests)* **Python** 3.12+, **Node.js** 20+, **Git** CLI
- **Ollama** (optional, for local LLM inference, e.g. `ollama pull qwen2.5-coder:3b`)

## 1. Environment Configuration

Copy `.env.example` to `.env` in the project root (`d:\DevPilot\.env`) and configure secrets:

```powershell
Copy-Item .env.example .env
```

Key environment variables in `.env`:
- `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_PORT`, `DATABASE_URL`
- `JWT_SECRET_KEY`, `JWT_ALGORITHM`, `ACCESS_TOKEN_EXPIRE_MINUTES`
- `REPOS_STORAGE_DIR` (local storage path; overridden to `/app/storage/repositories` inside Docker)
- `OPENAI_API_KEY` **or** `GEMINI_API_KEY` (embeddings & cloud chat), plus `OPENAI_EMBEDDING_MODEL`, `OPENAI_CHAT_MODEL`
- `OLLAMA_BASE_URL`, `OLLAMA_CHAT_MODEL` (in Docker Compose, backend defaults to `http://host.docker.internal:11434` or `DOCKER_OLLAMA_BASE_URL`)
- `RAG_TOP_K`, `RAG_SIMILARITY_THRESHOLD`, `RAG_MAX_CONTEXT_CHARS`, `RAG_HISTORY_MESSAGES`

> Never commit `.env` or real passwords/API keys to version control.

## 2. Quick Start with Docker Compose (Full Stack)

Start PostgreSQL (`pgvector`), FastAPI backend (runs `alembic upgrade head` on boot), and Nginx React frontend:

```powershell
cd d:\DevPilot
docker compose up -d --build --wait
docker compose ps
```

- **Frontend UI**: `http://localhost:5173` (Nginx health: `http://localhost:5173/health`)
- **Backend API & Docs**: `http://127.0.0.1:8000/health` and `http://127.0.0.1:8000/docs`
- To stop containers (keeping database and repository volumes intact): `docker compose down`

## 3. Local Development (Without Full-Stack Containers)

Start only PostgreSQL in Docker:

```powershell
cd d:\DevPilot
docker compose up -d --wait postgres
```

Install backend dependencies (first-time setup), apply Alembic migrations, and start FastAPI from `d:\DevPilot\backend`:

```powershell
python -m venv venv
.\venv\Scripts\pip.exe install -r requirements.txt
.\venv\Scripts\alembic.exe upgrade head
.\venv\Scripts\python.exe -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

In a separate terminal from `d:\DevPilot\frontend`:

```powershell
npm install
npm run dev
```

Vite serves the app on `http://localhost:5173` and proxies `/api` and `/health` to `http://127.0.0.1:8000`.

## 4. Usage

1. Open `http://localhost:5173/register` to create an account, or `http://localhost:5173/login` to sign in.
2. From the **Dashboard**, click **+ Connect Repository** and submit a public GitHub URL (e.g., `https://github.com/owner/repo`).
3. Wait for background indexing to move from `pending` -> `indexing` -> `completed` (or click **Index Now** / **Re-index Repository**).
4. Open the repository workspace to ask questions with SSE streaming, click citations to jump to highlighted lines in **Code Explorer**, or revisit threads in **Chat History**.

For API usage, call `POST /api/auth/login` with your email and password and pass the returned `access_token` in the `Authorization: Bearer <access_token>` header.

## Key API Endpoints

| Method & Path | Purpose |
| --- | --- |
| `GET /health` | API and PostgreSQL connectivity check |
| `POST /api/auth/register` | Register a new user account |
| `POST /api/auth/login` | Authenticate and receive a JWT access token |
| `GET /api/auth/me` | Get the current authenticated user |
| `POST /api/repositories` | Connect & clone a public GitHub repository (auto-indexes in background) |
| `POST /api/repositories/{repository_id}/index` | Trigger incremental indexing and embedding manually |
| `GET /api/repositories` | List the current user's repositories |
| `GET /api/repositories/{repository_id}` | Get repository details and indexing progress |
| `DELETE /api/repositories/{repository_id}` | Delete repository record, chunks, and local clone |
| `GET /api/chat/providers` | List configured LLM providers and available models |
| `POST /api/repositories/{repository_id}/ask` | Run synchronous RAG Q&A |
| `POST /api/repositories/{repository_id}/ask/stream` | Run SSE streaming RAG Q&A |
| `GET /api/repositories/{repository_id}/conversations` | List conversations for a repository |
| `GET /api/conversations/{conversation_id}/messages` | List messages in a conversation |

## Running Tests & Checks

Backend (`pytest`, requires PostgreSQL running via Docker Compose):

```powershell
cd d:\DevPilot\backend
.\venv\Scripts\python.exe -m pytest -v
```

Frontend (Vitest unit/UI tests, linter, and production build):

```powershell
cd d:\DevPilot\frontend
npm test
npm run lint
npm run build
```
