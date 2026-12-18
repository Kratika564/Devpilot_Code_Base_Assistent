
# DevPilot 2.0 - Project Instructions

## Project overview
Build DevPilot 2.0, an AI-powered GitHub codebase assistant using RAG.

## Technology stack
Frontend:
- React
- Vite
- JavaScript
- CSS

Backend:
- Python
- FastAPI
- SQLAlchemy 2.x
- Alembic
- Pydantic

Database:
- PostgreSQL
- pgvector

AI:
- OpenAI API
- Ollama
- Direct provider integrations; do not use LangChain initially.

Other:
- GitPython
- Tree-sitter
- JWT authentication
- Server-Sent Events (SSE)
- pytest
- Docker Compose

## Strict development rules

1. Write clean, simple and readable code.
2. Do not create unnecessary files, folders, classes or abstractions.
3. Before creating a file, inspect the existing project structure.
4. Reuse existing files, functions, components and utilities whenever possible.
5. Never create duplicate functions or duplicate API endpoints.
6. Do not rewrite working code unnecessarily.
7. Do not install a library when the existing stack can handle the requirement.
8. Do not add LangChain, LangGraph, microservices or Kubernetes.
9. Keep the backend modular but avoid overengineering.
10. Use meaningful variable, function and file names.
11. Keep configuration in environment variables.
12. Never hardcode API keys, passwords or secrets.
13. Never expose backend secrets to React.
14. Add comments only where they improve understanding.
15. Handle errors properly.
16. Follow consistent naming conventions.
17. Do not create documentation files unless requested or genuinely necessary.
18. Do not change unrelated files.
19. Do not silently remove existing functionality.
20. Do not use placeholder implementations when a working implementation is requested.

## Development workflow

For every module:

1. Inspect existing files before coding.
2. Explain which files need to be created or modified.
3. Prepare a short implementation plan.
4. Wait for approval if the task requires major architectural changes.
5. Implement only the requested module.
6. Reuse existing code.
7. Run relevant tests.
8. Fix errors caused by the implementation.
9. Report all created and modified files.
10. Explain how to test the feature manually.

## Code quality

- Prefer simple functions over unnecessary abstractions.
- Avoid overly long files.
- Use SQLAlchemy ORM for database operations.
- Use Alembic for schema migrations.
- Use Pydantic for API validation.
- Use async functions where appropriate.
- Use dependency injection where it simplifies FastAPI code.
- Use React functional components and hooks.
- Keep API calls in reusable frontend service functions.
- Avoid duplicate CSS and components.
- Use consistent error response formats.

## Security

- Validate user input.
- Hash passwords securely.
- Protect private API routes.
- Enforce repository ownership.
- Never execute downloaded repository code.
- Ignore secrets, binary files and unnecessary directories during indexing.
- Prevent path traversal and unsafe file access.
- Do not log passwords, tokens or API keys.

## Important
Work module by module.
Do not implement future modules unless explicitly requested.
Do not assume that a feature is complete until it has been tested.
