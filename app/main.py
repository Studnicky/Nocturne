import logging

from fastapi import FastAPI
from scalar_fastapi import get_scalar_api_reference

from app.api.conversations import router as conversations_router
from app.api.settings import router as settings_router
from app.core.config import settings
from app.core.readiness import readiness_snapshot
from app.database.manager import db
from app.observability.request_context import RequestIdMiddleware


logger = logging.getLogger(__name__)


def _log_startup_readiness() -> None:
    """Log resolved per-agent (provider, model, key-present) at startup.

    Prints a one-line summary per agent so operators can confirm the resolved
    config matches their intent, then — only if keys are missing — a multiline
    guidance block explaining how to supply them via ``.env`` or ``PUT /settings``.
    """
    snapshot = readiness_snapshot()
    if not snapshot.agents:
        logger.warning(
            "[nocturne] startup: no agents found in %s — check CONFIG_PATH.",
            settings.config_path,
        )
        return
    for agent in snapshot.agents:
        status = "key=ready" if agent.has_key else f"key=MISSING ({agent.env_var})"
        logger.info(
            "[nocturne] startup: agent=%s provider=%s model=%s %s",
            agent.agent,
            agent.provider,
            agent.model,
            status,
        )
    if not snapshot.is_ready:
        missing_agents = ", ".join(a.agent for a in snapshot.missing)
        missing_envs = ", ".join(sorted({a.env_var for a in snapshot.missing if a.env_var}))
        logger.warning(
            "[nocturne] startup: %s cannot dispatch — no key for %s.\n"
            "    POST /conversations/{id}/messages will return 503 until resolved.\n"
            "    Option A (env):     set %s in .env and restart.\n"
            "    Option B (runtime): curl -X PUT http://localhost:8000/settings "
            "-H 'Content-Type: application/json' "
            "-d '{\"anthropic_api_key\":\"sk-ant-...\"}'",
            missing_agents,
            missing_envs,
            missing_envs,
        )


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

_log_startup_readiness()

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
