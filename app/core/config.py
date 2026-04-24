from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings, loaded from environment and ``.env``.

    Every field is overridable at process start via an environment variable
    matching the field name, upper-cased (e.g. ``ANTHROPIC_API_KEY``,
    ``DEFAULT_PROVIDER``, ``MODEL_NAME``, ``OXIGRAPH_PATH``, ``LOGS_DIR``).
    Values loaded here are the cold-start defaults; per-agent provider/model
    selection and API keys can additionally be hot-swapped at runtime through
    ``PUT /settings`` without a restart — see
    :mod:`app.core.runtime_overrides`.
    """

    # App Settings
    app_name: str = "Nocturne: Agentic Night-Out Architect"
    debug: bool = False

    # API Keys
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    google_api_key: str | None = None

    # Provider Settings
    default_provider: str = "openai"
    model_name: str = "gpt-4o"

    # Paths
    config_path: str = "config/agents_config.yaml"
    ttl_path: str = "config/city-events.ttl"
    logs_dir: str = "logs"
    oxigraph_path: str = ""  # empty = in-memory; set to a directory to persist on disk

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")


settings = Settings()
