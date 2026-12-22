"""Wczytywanie listy klientow z Excela lub CSV."""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from datetime import date, datetime
from typing import Any

from openpyxl import Workbook, load_workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from przeglady.models import Client

HEADERS = ["Nazwa", "Telefon", "E-mail", "Adres", "Przegląd", "Ostatni przegląd", "Co ile miesięcy"]

ALIASES = {
    "name": {"nazwa", "klient", "imie i nazwisko", "nazwisko"},
    "phone": {"telefon", "tel", "tel.", "nr telefonu", "numer telefonu", "komorka"},
    "email": {"e-mail", "email", "mail"},
    "address": {"adres", "ulica"},
    "service": {"przeglad", "usluga", "rodzaj", "rodzaj przegladu"},
    "last_done": {"ostatni przeglad", "data przegladu", "ostatnia wizyta", "data"},
    "interval_months": {"co ile miesiecy", "miesiace", "interwal", "cykl"},
}


def strip_accents(value: str) -> str:
    value = value.translate(str.maketrans("łŁ", "lL"))
    return unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()


def parse_phone(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)  # Excel lubi zapisac telefon jako 600100200.0
    raw = str(value or "").strip()
    if not raw:
        return ""
    digits = re.sub(r"\D", "", raw)
    digits = re.sub(r"^(00)?48(?=\d{9}$)", "", digits)
    if len(digits) != 9:
        raise ValueError(f"nieprawidłowy telefon „{raw}”")
    return "48" + digits


def parse_email(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw and not re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+", raw):
        raise ValueError(f"nieprawidłowy e-mail „{raw}”")
    return raw


def parse_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value or "").strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"nieprawidłowa data „{raw}”" if raw else "brak daty ostatniego przeglądu")


def parse_client(raw: dict[str, Any], today: date) -> dict[str, Any]:
    """Sprawdza jeden wiersz; ValueError niesie komunikat dla uzytkownika."""
    data = {
        "name": str(raw.get("name") or "").strip(),
        "phone": parse_phone(raw.get("phone")),
        "email": parse_email(raw.get("email")),
        "address": str(raw.get("address") or "").strip(),
        "service": str(raw.get("service") or "").strip(),
        "last_done": parse_date(raw.get("last_done")),
    }
    if not data["name"]:
        raise ValueError("brak nazwy klienta")
    if not data["service"]:
        raise ValueError("brak rodzaju przeglądu")
    if not data["phone"] and not data["email"]:
        raise ValueError("brak telefonu i e-maila")
    if data["last_done"] > today:
        raise ValueError("data ostatniego przeglądu jest w przyszłości")
    interval = raw.get("interval_months")
    try:
        months = 12 if interval in (None, "") else int(float(interval))
    except (TypeError, ValueError, OverflowError):
        months = 0
    if not 1 <= months <= 120:
        raise ValueError(f"nieprawidłowa liczba miesięcy „{interval}”")
    data["interval_months"] = months
    return data


def read_rows(filename: str, content: bytes) -> list[list[Any]]:
    if filename.lower().endswith(".xlsx"):
        try:
            sheet = load_workbook(io.BytesIO(content), read_only=True, data_only=True).worksheets[0]
        except Exception as exc:
            raise ValueError("Nie udało się otworzyć pliku Excel.") from exc
        return [list(row) for row in sheet.iter_rows(values_only=True)]
    if filename.lower().endswith(".csv"):
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("cp1250", errors="replace")  # polski Excel
        first_line = text.partition("\n")[0]
        delimiter = max(";,\t", key=first_line.count)
        return [list(row) for row in csv.reader(io.StringIO(text), delimiter=delimiter)]
    raise ValueError("Wgraj plik .xlsx albo .csv.")


def save_client(session: Session, data: dict[str, Any]) -> bool:
    """Dodaje klienta albo aktualizuje istniejacego. Zwraca True dla nowego."""
    contact = Client.phone == data["phone"] if data["phone"] else Client.email == data["email"]
    query = select(Client).where(
        contact, Client.service == data["service"], Client.address == data["address"]
    )
    client = session.scalars(query).first()
    if client is None:
        session.add(Client(**data))
        session.flush()
        return True
    # Stary plik nie moze cofnac przegladu odhaczonego juz w aplikacji.
    data = {**data, "last_done": max(client.last_done, data["last_done"])}
    for key, value in data.items():
        if value:
            setattr(client, key, value)
    return False


def import_clients(session: Session, filename: str, content: bytes, today: date) -> dict[str, Any]:
    rows = read_rows(filename, content)
    header = [strip_accents(str(c or "")).strip().lower() for c in (rows[0] if rows else [])]
    columns = {
        field: next((i for i, h in enumerate(header) if h in names), None)
        for field, names in ALIASES.items()
    }
    required = {"name": "Nazwa", "service": "Przegląd", "last_done": "Ostatni przegląd"}
    missing = [label for field, label in required.items() if columns[field] is None]
    if missing:
        raise ValueError(f"W pierwszym wierszu brakuje kolumn: {', '.join(missing)}.")

    result: dict[str, Any] = {"added": 0, "updated": 0, "errors": []}
    for number, row in enumerate(rows[1:], start=2):
        if not any(str(c or "").strip() for c in row):
            continue
        raw = {f: row[i] for f, i in columns.items() if i is not None and i < len(row)}
        try:
            data = parse_client(raw, today)
        except ValueError as exc:
            result["errors"].append(f"Wiersz {number}: {exc}")
            continue
        result["added" if save_client(session, data) else "updated"] += 1
    return result


def template_xlsx() -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Klienci"
    sheet.append(HEADERS)
    sheet.append(
        ["Jan Przykładowy", "600 100 200", "jan@example.com", "ul. Lipowa 1, Wrocław",
         "Przegląd kominiarski", "15.01.2026", 12]
    )
    for column in "ABCDEFG":
        sheet.column_dimensions[column].width = 24
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()
