# Paczki wdrożeniowe Local Gateway (E3.6)

Ten sam obraz bramki (`ghcr.io/adapakse/govai-gateway`, podpisany cosign, SBOM) uruchamiany u klienta
z `GOVAI_MODE=lgw`. Dwa warianty — standard narzucany (projekt `docs/local-gateway-design.md` §18.4),
odstępstwa tylko jawnie w profilu wdrożenia klienta:

| Wariant | Katalog | Dla kogo |
|---|---|---|
| VM + Docker Compose | `compose/` | klient bez Kubernetes: systemd, zapora wychodząca, osobny wolumen stanu, kopia zapasowa |
| Kubernetes (Helm) | `helm/govai-lgw/` | AKS/EKS/on-prem: osobna przestrzeń nazw, Pod Security *restricted*, NetworkPolicy „zabroń domyślnie”, StatefulSet z wolumenem na replikę, workload identity |

Instrukcja krok po kroku (rejestracja, zmienne, CLI `govai-lgw`, praca offline, dziennik treści):
`docs/local-gateway-install.md`. Wydanie nowej wersji = nowa paczka instalowana przez klienta (D12) — bramka
nigdy nie aktualizuje się sama. Weryfikacja podpisu obrazu przed instalacją:

```sh
cosign verify ghcr.io/adapakse/govai-gateway:<wersja> \
  --certificate-identity-regexp 'https://github.com/adapakse/GovAI/.github/workflows/release-lgw.yml@.*' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

Walidacja paczek w CI: `helm lint --strict`, `helm template` z przykładowymi wartościami, `docker compose config`.
