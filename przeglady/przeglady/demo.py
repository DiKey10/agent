"""Wypelnia pusta baze zmyslonymi klientami: python -m przeglady.demo"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from przeglady.config import Settings, now
from przeglady.main import create_app
from przeglady.models import Booking, Client, add_months
from przeglady.slots import free_slots

# (nazwa, adres, usluga, za ile dni mija termin)
CLIENTS = [
    ("Wspólnota Lipowa 12", "ul. Lipowa 12, Wrocław", "Przegląd kominiarski", -41),
    ("Anna Przykładowa", "ul. Klonowa 3, Wrocław", "Przegląd instalacji gazowej", -6),
    ("Biuro Testowe sp. z o.o.", "ul. Długa 40, Wrocław", "Serwis klimatyzacji", 4),
    ("Marek Wzorcowy", "ul. Polna 8, Oleśnica", "Przegląd kominiarski", 6),
    ("Salon Fryzjerski Demo", "ul. Krótka 1, Wrocław", "Serwis klimatyzacji", 15),
    ("Ewa Próbna", "ul. Ogrodowa 22, Trzebnica", "Przegląd instalacji gazowej", 21),
    ("Wspólnota Parkowa 5", "ul. Parkowa 5, Wrocław", "Przegląd kominiarski", 27),
    ("Piekarnia Przykład", "ul. Rynkowa 9, Oława", "Przegląd kominiarski", 75),
    ("Tomasz Fikcyjny", "ul. Leśna 17, Wrocław", "Serwis klimatyzacji", 160),
    ("Hotel Demo", "ul. Zamkowa 2, Wrocław", "Przegląd instalacji gazowej", 240),
]


def main() -> None:
    settings = Settings()
    if settings.live:
        raise SystemExit("Dane demo działają tylko w trybie podglądu.")
    app = create_app(settings)
    today = now().date()
    with app.state.sessions() as session:
        if session.scalars(select(Client)).first():
            raise SystemExit("Baza nie jest pusta, nic nie dodano.")
        for i, (name, address, service, left) in enumerate(CLIENTS):
            session.add(Client(
                name=name, address=address, service=service, phone=f"4860000000{i}",
                last_done=add_months(today + timedelta(days=left), -12), interval_months=12,
            ))
        session.flush()
        slots = [s for day in free_slots(session, settings.godziny, now()).values() for s in day]
        clients = session.scalars(select(Client).order_by(Client.id)).all()
        for client, slot in ((clients[3], slots[1]), (clients[5], slots[2])):
            session.add(Booking(client_id=client.id, starts_at=slot))
        session.commit()
    print(f"Dodano {len(CLIENTS)} przykładowych klientów.")


if __name__ == "__main__":
    main()
