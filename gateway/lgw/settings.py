"""Konfiguracja Local Gateway ze zmiennych środowiskowych (prefiks GOVAI_LGW_)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    return os.environ.get(f"GOVAI_LGW_{name}", default)


@dataclass(frozen=True)
class LgwSettings:
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", "/var/lib/govai")))
    # Adres platformy (API) — tylko połączenia wychodzące, HTTPS
    platform_url: str = field(default_factory=lambda: _env("PLATFORM_URL", "https://app.govai.pl/api").rstrip("/"))
    # Interwały łącznika (s)
    bundle_poll_seconds: int = field(default_factory=lambda: int(_env("BUNDLE_POLL_SECONDS", "60")))
    events_flush_seconds: int = field(default_factory=lambda: int(_env("EVENTS_FLUSH_SECONDS", "10")))
    events_batch_size: int = field(default_factory=lambda: int(_env("EVENTS_BATCH_SIZE", "200")))
    heartbeat_seconds: int = field(default_factory=lambda: int(_env("HEARTBEAT_SECONDS", "60")))
    # Praca bez łączności: po max_stale_days (z pakietu; tu tylko zachowanie po przekroczeniu)
    stale_behaviour: str = field(default_factory=lambda: _env("STALE_BEHAVIOUR", "continue"))  # continue | reject
    # Limit outboxu (bajty) — alarm przy 80%, odrzucanie nowych wpisów przy 100% nie następuje
    # (zdarzenia są ważniejsze niż dysk — zamiast tego alarm w heartbeat i logu)
    outbox_max_bytes: int = field(default_factory=lambda: int(_env("OUTBOX_MAX_BYTES", str(2 * 1024 ** 3))))
    # Przypięta lista dozwolonych hostów dostawców AI (plik klienta, jeden host na wiersz; pusty = brak ograniczeń)
    allowed_providers_file: Path = field(default_factory=lambda: Path(_env("ALLOWED_PROVIDERS_FILE", "/etc/govai/allowed-providers.txt")))
    # Lokalny dziennik treści (D11): domyślnie włączony; retencja — zmienna klienta, inaczej parametr
    # gateway.journal_retention_days z pakietu (panel), inaczej 90 dni. Klucz: GOVAI_LGW_JOURNAL_KEY albo plik.
    journal_enabled: bool = field(default_factory=lambda: _env("JOURNAL", "1") not in ("0", "false", "off"))
    journal_retention_days: int = field(default_factory=lambda: int(_env("JOURNAL_RETENTION_DAYS", "0")))   # 0 = z pakietu
    journal_max_bytes: int = field(default_factory=lambda: int(_env("JOURNAL_MAX_BYTES", str(10 * 1024 ** 3))))
    # Odkrywanie systemów AI w Azure klienta (3c): domyślnie wyłączone; tożsamość klienta (DefaultAzureCredential)
    discovery_enabled: bool = field(default_factory=lambda: _env("DISCOVERY", "0").lower() in ("1", "true", "yes", "on"))
    discovery_scopes: str = field(default_factory=lambda: _env("DISCOVERY_SCOPES", ""))
    discovery_interval_hours: int = field(default_factory=lambda: int(_env("DISCOVERY_INTERVAL_HOURS", "24")))

    @property
    def bundle_path(self) -> Path:
        return self.data_dir / "bundle.json"

    @property
    def bundle_prev_path(self) -> Path:
        return self.data_dir / "bundle.prev.json"

    @property
    def identity_path(self) -> Path:
        return self.data_dir / "identity.json"

    @property
    def outbox_path(self) -> Path:
        return self.data_dir / "outbox.sqlite"

    @property
    def platform_key_path(self) -> Path:
        return self.data_dir / "platform-key.json"

    @property
    def journal_path(self) -> Path:
        return self.data_dir / "journal.sqlite"

    @property
    def journal_key_path(self) -> Path:
        return self.data_dir / "journal.key"

    @property
    def discovery_pending_path(self) -> Path:
        return self.data_dir / "discovery-pending.json"


settings = LgwSettings()
