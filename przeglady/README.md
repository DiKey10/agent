# Przeglądy

Panel dla firm kominiarskich, gazowych i serwisów klimatyzacji. Pilnuje terminów
przeglądów, wysyła klientom SMS lub e-mail z linkiem, a klient sam wybiera godzinę wizyty.

## Uruchomienie

```bash
cd przeglady
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env        # ustaw PRZEGLADY_HASLO
python -m przeglady.demo    # opcjonalnie: 10 zmyślonych klientów
uvicorn --factory przeglady.main:create_app
```

Panel: http://localhost:8000, login `firma`, hasło z `.env`. Testy: `python -m pytest`.

## Jak to działa

- **Lista klientów:** Excel lub CSV (szablon jest w panelu). Jeden wiersz to jeden przegląd.
  Ponowne wgranie aktualizuje dane i nie cofa przeglądów już odhaczonych.
- **Przypomnienia:** 30 dni przed terminem, 7 dni przed i raz po terminie. Każde wychodzi raz.
  Umówieni klienci i ci, którzy zrezygnowali z przypomnień, są pomijani. Nieudana wysyłka
  jest ponawiana, łącznie do 3 prób.
- **Wizyty:** jedna na godzinę, pn.–pt., od jutra do 30 dni naprzód, bez polskich świąt
  i dni zablokowanych w kalendarzu.
- **Następny cykl:** przycisk „Wykonana” liczy kolejny termin od daty wizyty.

## Wysyłka na żywo

Domyślnie działa podgląd i nic nie wychodzi. Aby wysyłać naprawdę, ustaw w `.env`:

1. `PRZEGLADY_ADRES`: publiczny adres https,
2. token SMSAPI albo dane skrzynki SMTP,
3. `PRZEGLADY_TRYB=na_zywo`,
4. `PRZEGLADY_AUTO=true`, jeśli aplikacja ma wysyłać sama między 9:00 a 18:00
   (uruchamiaj wtedy jeden proces serwera).

## Ograniczenia prototypu

- Jedna instalacja obsługuje jedną firmę i jedną ekipę.
- Klient nie dostaje potwierdzenia ani informacji, gdy firma odwoła wizytę.
- Kopię zapasową pliku `data/przeglady.db` trzeba robić samodzielnie.
- Przed pracą na prawdziwych danych: umowa powierzenia danych (RODO) i sprawdzenie
  z prawnikiem, na jakiej podstawie firma wysyła przypomnienia.
