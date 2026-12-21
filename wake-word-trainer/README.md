# Wake Word Trainer dla macOS

Lokalny trener hasła wybudzającego dla XGO Duck. Do treningu wystarczy Mac z kopią tego repozytorium. Panel korzysta z modeli dźwiękowych w `../python/vendor/luwu_os/model`. Ten katalog trenera pozostaje poza pakietem aplikacji Arduino.

## Uruchomienie

Otwórz **Wake Word Trainer.command** w Finderze. Panel działa pod [127.0.0.1:8765](http://127.0.0.1:8765/). Zostaw okno Terminala otwarte, a po skończonej pracy użyj Ctrl+C. Ponowne otwarcie skrótu przy działającym serwerze otworzy panel.

Na nowym komputerze do pierwszej instalacji potrzebne są narzędzie `uv` i internet. Skrypt tworzy osobne środowisko Python 3.12 w `.venv`. Po instalacji trening i testy działają lokalnie. Trener nie używa klucza API. Jeśli port jest zajęty, w katalogu modułu uruchom poniższe polecenie.

```sh
./Wake\ Word\ Trainer.command --port 8766
```

## Pierwszy projekt

1. Wpisz krótkie hasło, np. **Hej Kropka**, i wybierz **Otwórz projekt**. Każda fraza ma własne nagrania i model. Wielkość liter nie ma znaczenia.
2. W zakładce **Hasło** nagraj 15–30 powtórzeń jako osobne próbki. Kliknij **Nagraj próbkę**, poczekaj na komunikat „Nagrywam” i powiedz hasło jeden raz, w czasie poniżej 1,8 s. Każda próbka ma 3 s. Zmieniaj tempo, odległość i głośność. Warto eksperymentować także z innymi głosami.
3. W **Inne dźwięki** nagraj przynajmniej tyle samo przykładów. Uwzględnij samo imię, podobne słowa, pytania, głosy z tła oraz dźwięki robota. Pomiń pełne hasło. Odsłuchaj i usuń błędne próbki. Możesz też zaimportować pliki audio obsługiwane przez przeglądarkę, np. WAV, po 0,25–5 s.
4. Wybierz rozmiar treningu. 480 wariantów wystarczy do wstępnej próby. **2 400** to dobry punkt startowy. Opcja Zosia używa polskiego głosu macOS i dodaje przykłady z różnym tempem oraz inne zdania. Działa też bez własnych nagrań, ale wynik wymaga sprawdzenia na ludzkim głosie. Bez syntezy wymagane są co najmniej cztery nagrania w każdej grupie.
5. Kliknij **Trenuj model**. Poprzedni model pozostaje dostępny na dysku do czasu pomyślnego zakończenia treningu.
6. Użyj **Testuj głosem** przez 4 s lub **Testuj plik**. Sprawdź nowe nagrania, w tym podobne frazy. Wynik to maksymalna wartość detektora w nagraniu. Nie jest to skalibrowane prawdopodobieństwo. Jeśli zwykła mowa wybudza model, dodaj podobne przykłady do grupy negatywnej i ponów trening. Jeśli wybudzenia są zbyt rzadkie, spróbuj niższego progu.
7. **Pobierz model ZIP** zapisuje model i aktualny próg. Trener nie wysyła niczego na robota. Skopiuj własny ZIP na robota. Przy wybranym GPT-Live w katalogu aplikacji uruchom `python3 tools/live-voice.py install-wake /ścieżka/do/modelu.zip` i zrestartuj aplikację. Sprawdź hasło w Link AI. Aby wrócić do „Hey Ducky”, użyj `python3 tools/live-voice.py enable --language pl --wake hey-ducky` i zrestartuj aplikację.

## Jak interpretować wynik

Trener oddziela część próbek przed tworzeniem wariantów z pogłosem, szumem, przesunięciem w czasie i zmianą prędkości. Wskaźniki w panelu liczą odłożone nagrania z wybranym progiem. Powtórzenia jednego głosu syntetycznego nie mierzą skuteczności dla różnych osób. Liczba fałszywych wybudzeń w krótkich próbkach nie mierzy wybudzeń na godzinę. Sprawdź mikrofon docelowego urządzenia i hałas w domu przed użyciem na robocie.

## Dane i zgodność

- Próbki treningowe WAV i model są przechowywane w `workspace/` w folderze projektu. Pliki są lokalne i niezaszyfrowane. Usuń katalog odpowiedniego projektu po zakończeniu pracy, jeśli nie chcesz ich zachować. Nagrania z testu są analizowane w pamięci. Panel nasłuchuje tylko na interfejsie lokalnym.
- Archiwum zawiera tylko `wake.onnx` i `profile.json`. Profil opisuje próg, czas między wykryciami, normalizację i sumy kontrolne. Nie publikuj próbek innych osób bez ich zgody.
- Trener używa przetwarzania XGO dla mono PCM16 16 kHz, skali 1, okna 2 s i kroku 80 ms. Wejście klasyfikatora ONNX to float32 [batch, 16, 96], wyjście to [batch, 1]. Model korzysta z ONNX Runtime. Nie zawiera binarnego wariantu NEON int8.
- Testy offline można uruchomić przez `.venv/bin/python -m unittest -v test_trainer`.
