# Local Gateway demo GovAI (E6.1)

Organizacja demo GovAI korzysta z **własnej bramki Local Gateway**, zainstalowanej dokładnie jak u klienta
(projekt `docs/local-gateway-design.md` §17, D9): paczka compose z wydania GitHub (`lgw-vX.Y.Z`, obraz po skrócie),
rejestracja tokenem z panelu, klucze dostawców lokalnie, treść wywołań w dzienniku bramki — platforma dostaje
metadane. Modele „platformy” (Anthropic, DeepSeek, Azure OpenAI GovAI) są kluczami **tej bramki**; w Core
zostają tylko dla klasyfikatora AI Act.

| Element | Gdzie |
|---|---|
| Bramka | kontener `govai-lgw` na VM danych `vm-govai-data` (`/opt/govai-lgw`, systemd `govai-lgw`, kopie `/var/backups/govai-lgw`) — wariant „VM + compose” z `deploy/lgw/compose` |
| Platforma | **INT** (`https://app.int.govai.pl/api`) — jedna bramka rejestruje się w jednej platformie |
| Wejście | `https://lgw-demo.int.govai.pl` → edge (Container Apps) → `http://10.50.2.10:8001` (NSG: tylko z podsieci ACA) |
| Klucze dostawców | Key Vault `kv-govai` przez tożsamość VM: `anthropic-api-key-int`, `deepseek-api-key-int`; Azure OpenAI platformy **bez klucza** — tożsamość VM z rolą *Cognitive Services OpenAI User* (`GOVAI_LGW_AZURE_MANAGED_IDENTITY=1`, `GOVAI_LGW_AZURE_ENDPOINT`) |
| Klucz dziennika treści | `kv-govai/lgw-demo-int-journal-key` (zapisywany przy pierwszej instalacji) |
| Token rejestracji | `kv-govai/lgw-demo-int-enroll-token` (panel → Bramki → Dodaj; skrypt usuwa sekret po użyciu) |

Uruchomienie / aktualizacja do nowego wydania:

```sh
AZURE_CONFIG_DIR=C:/Users/apt/.azure-govai bash infra/lgw-demo/deploy.sh int lgw-v0.1.0
```

Dlaczego VM, a nie Container Apps: bramka trzyma stan w SQLite (outbox, dziennik treści) i plikach 0600 —
Azure Files (SMB) w Container Apps nie gwarantuje blokad SQLite ani uprawnień POSIX. VM danych już jest w sieci,
ma tożsamość i Docker; demo pokazuje wariant wdrożenia „VM + compose” jeden do jednego z paczką klienta.
