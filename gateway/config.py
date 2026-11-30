from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    database_url: str = "postgresql://govai:govai_secret@localhost:5432/govai"
    redis_url: str = "redis://localhost:6379"
    anthropic_api_key: str = ""
    deepseek_api_key: str = ""
    log_level: str = "INFO"

    # Progi Presidio — minimalny poziom pewności wykrycia PII
    pii_confidence_threshold: float = 0.7

    # TTL zadania w kolejce nadzoru (sekundy)
    oversight_ttl_seconds: int = 3600

    # Minimalna liczba sekund przeglądu — poniżej: alert o pozornym nadzorze
    min_review_seconds: int = 10

    # Limit czasu wywołania modelu LLM (sekundy) — po nim 504 (OpenAI-style, code "timeout").
    llm_timeout_seconds: float = 120.0

    # Domyślne api-version Azure OpenAI (provider_type 'azure' bez providers.api_version).
    azure_api_version: str = "2024-10-21"

    # Wątki analizy PII (Presidio/spaCy, CPU) poza pętlą zdarzeń. 1 = analizy
    # szeregowane w jednym wątku (bezpieczne wobec współbieżności spaCy; pętla
    # asyncio pozostaje wolna dla innych żądań i health checków).
    pii_scan_threads: int = 1

    # Tryb demo — zwraca gotowe odpowiedzi zamiast wywoływać Anthropic API
    demo_mode: bool = False

    # Maksymalny rozmiar puli połączeń asyncpg (Postgres B1ms: max_connections 50
    # na serwer — przy wielu replikach zmniejszyć).
    db_pool_max: int = 10

    # JWT — musi być identyczny z api/config.py
    jwt_secret: str = "ZMIEN_MNIE_NA_LOSOWY_32_BAJTOWY_KLUCZ_HEX"
    jwt_algorithm: str = "HS256"

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


settings = Settings()
