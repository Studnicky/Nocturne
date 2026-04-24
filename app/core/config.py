from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional

class Settings(BaseSettings):
    # App Settings
    app_name: str = "Nocturne: Agentic Night-Out Architect"
    debug: bool = False
    
    # API Keys
    openai_api_key: Optional[str] = None
    anthropic_api_key: Optional[str] = None
    google_api_key: Optional[str] = None
    
    # Provider Settings
    default_provider: str = "openai"
    model_name: str = "gpt-4o"
    ollama_base_url: str = "http://localhost:11434"

    # Paths
    config_path: str = "config/agents_config.yaml"
    ttl_path: str = "config/city-events.ttl"
    logs_dir: str = "logs"
    oxigraph_path: str = ""  # empty = in-memory; set to a directory to persist on disk
    
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

settings = Settings()
