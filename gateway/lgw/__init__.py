"""
Local Gateway — tryb bramki uruchamianej w infrastrukturze klienta (plan local-gateway, E3;
projekt docs/local-gateway-design.md §4–§7, §10).

Ta sama logika bramki co w wersji hostowanej; różnica to adaptery runtime:
  BundleConfigSource — konfiguracja z podpisanego pakietu na dysku (pobranego z platformy albo
                       wgranego pakietem awaryjnym .govai), weryfikowanego kluczem platformy;
  OutboxEventSink    — zdarzenia audytu/nadzoru do lokalnego bufora (SQLite), wysyłanego do platformy
                       kanałem wychodzącym — wyłącznie metadane (D1).
Łącznik (connector) utrzymuje: pobranie pakietu (ETag), polecenia, wysyłkę partii, heartbeat.
Jedyny stan to katalog danych (GOVAI_LGW_DATA_DIR): tożsamość, pakiety, outbox.
Włączenie: GOVAI_MODE=lgw (main.py). Baza i Redis nie są potrzebne.
"""
