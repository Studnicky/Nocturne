import logging

from fastapi import FastAPI
from scalar_fastapi import get_scalar_api_reference

from app.api.conversations import router as conversations_router
from app.api.settings import router as settings_router
from app.core.config import settings
from app.database.manager import db
from app.observability.request_context import RequestIdMiddleware


logger = logging.getLogger(__name__)


app = FastAPI(
    title=settings.app_name,
    description="Two-agent conversational city-visit planner.",
    version="1.0.0",
    openapi_url="/openapi.json",
    docs_url=None,
    redoc_url=None,
)

app.add_middleware(RequestIdMiddleware)

db.load_initial_data(settings.ttl_path)

if (
    settings.default_provider != "ollama"
    and not settings.anthropic_api_key
    and not settings.openai_api_key
    and not settings.google_api_key
):
    logger.warning(
        "[nocturne] WARNING: default_provider=%s but ANTHROPIC_API_KEY is not set.\n"
        "  → Set a key in .env, OR switch provider at runtime:\n"
        "    curl -X PUT http://localhost:8000/settings -H 'Content-Type: application/json' \\\n"
        "      -d '{\"agents\":{\"concierge_intake\":{\"provider\":\"ollama\",\"model\":\"llama3.2:3b\"},\n"
        "                      \"proposal_specialist\":{\"provider\":\"ollama\",\"model\":\"mistral:latest\"}}}'",
        settings.default_provider,
    )

app.include_router(conversations_router, prefix="/conversations", tags=["Conversations"])
app.include_router(settings_router, prefix="/settings", tags=["Settings"])


@app.get("/docs", include_in_schema=False)
async def scalar_html():
    return get_scalar_api_reference(
        openapi_url=app.openapi_url,
        title=app.title,
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
