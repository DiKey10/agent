import io
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import select

from przeglady import importer, main, reminders
from przeglady.config import Settings
from przeglady.models import Booking, Client, Reminder, add_months
from przeglady.slots import free_slots

NOW = datetime(2026, 12, 22, 10, 0)
AUTH = ("firma", "sekret")


@pytest.fixture
def make_app(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "now", lambda: NOW)
    monkeypatch.setattr(reminders, "now", lambda: NOW)

    def build(**extra):
        settings = Settings(_env_file=None, firma="Kominiarz Łoś", haslo="sekret", data_dir=tmp_path, **extra)
        return main.create_app(settings)

    return build


@pytest.fixture
def app(make_app):
    return make_app()


def add(app, due=date(2027, 1, 10), **extra):
    data = {"name": "Jan", "phone": "48600100200", "service": "Przegląd kominiarski",
            "last_done": add_months(due, -12), "interval_months": 12, **extra}
    with app.state.sessions() as session:
        client = Client(**data)
        session.add(client)
        session.commit()
        return client


def rows(app, model):
    with app.state.sessions() as session:
        return session.scalars(select(model)).all()


def live(make_app):
    return make_app(tryb="na_zywo", adres="https://firma.example", sms_token="x")


# --- import --------------------------------------------------------------------


def test_import_xlsx_reports_bad_rows_and_does_not_duplicate(app):
    book = Workbook()
    book.active.append(["Nazwa", "Telefon", "Przegląd", "Ostatni przegląd", "Co ile miesięcy"])
    book.active.append(["Anna", 600100200.0, "Gaz", datetime(2026, 1, 15), 12])
    book.active.append(["Bez kontaktu", None, "Gaz", "15.01.2026", 12])
    book.active.append(["Zła data", "600100201", "Gaz", "kiedyś", 12])
    buffer = io.BytesIO()
    book.save(buffer)
    http = TestClient(app)
    for _ in range(2):
        page = http.post("/import", auth=AUTH, files={"plik": ("k.xlsx", buffer.getvalue())})
        assert "Wiersz 3" in page.text and "Wiersz 4" in page.text
    (client,) = rows(app, Client)
    assert client.phone == "48600100200" and client.due == date(2027, 1, 15)


def test_import_polish_excel_csv(app):
    content = "Nazwa;Telefon;Przegląd;Ostatni przegląd\nŻółć;+48 600-100-200;Gaz;2026-01-15\n".encode("cp1250")
    with app.state.sessions() as session:
        importer.import_clients(session, "k.csv", content, NOW.date())
        assert session.scalars(select(Client)).one().name == "Żółć"


def test_template_can_be_imported_back(app):
    with app.state.sessions() as session:
        result = importer.import_clients(session, "s.xlsx", importer.template_xlsx(), NOW.date())
    assert result == {"added": 1, "updated": 0, "errors": []}


def test_old_file_does_not_undo_finished_inspection(app):
    add(app, last_done=date(2026, 12, 1))
    with app.state.sessions() as session:
        data = importer.parse_client({"name": "Jan", "phone": "600100200", "service": "Przegląd kominiarski",
                                      "last_done": "01.12.2025"}, NOW.date())
        assert importer.save_client(session, data) is False
        session.commit()
    assert rows(app, Client)[0].last_done == date(2026, 12, 1)


@pytest.mark.parametrize("name,content", [("a.pdf", b"x"), ("a.xlsx", b"nie excel"), ("a.csv", b""), ("a.csv", b"foo;bar\n1;2")])
def test_unusable_file_gives_message(app, name, content):
    assert TestClient(app).post("/import", auth=AUTH, files={"plik": (name, content)}).status_code == 400


# --- przypomnienia ---------------------------------------------------------------


@pytest.mark.parametrize("due,stage", [
    (date(2027, 1, 22), None), (date(2027, 1, 21), 30), (date(2026, 12, 30), 30),
    (date(2026, 12, 29), 7), (date(2026, 12, 22), 7), (date(2026, 12, 21), -1), (date(2020, 1, 1), -1),
])
def test_stage(due, stage):
    assert reminders.current_stage(due, NOW.date()) == stage


def test_each_stage_goes_out_once(make_app, monkeypatch):
    sent = []
    monkeypatch.setattr(reminders, "send_sms", lambda s, to, body: sent.append((to, body)))
    app = live(make_app)
    client = add(app)
    for _ in range(2):
        reminders.run(app.state.sessions, app.state.settings)
    assert len(sent) == 1
    assert sent[0][1].isascii() and len(sent[0][1]) <= 160
    assert f"https://firma.example/t/{client.token}" in sent[0][1]
    monkeypatch.setattr(reminders, "now", lambda: datetime(2027, 1, 5, 10))
    reminders.run(app.state.sessions, app.state.settings)
    assert len(sent) == 2


def test_preview_sends_nothing_and_does_not_block_live(make_app, monkeypatch):
    sent = []
    monkeypatch.setattr(reminders, "send_sms", lambda *a: sent.append(a))
    app = make_app()
    add(app)
    assert TestClient(app).post("/wyslij", auth=AUTH).status_code == 200
    assert sent == [] and rows(app, Reminder)[0].status == "preview"
    app = live(make_app)
    reminders.run(app.state.sessions, app.state.settings)
    assert len(sent) == 1


def test_failure_is_retried_three_times_and_does_not_stop_others(make_app, monkeypatch):
    calls = []

    def flaky(settings, to, body):
        calls.append(to)
        if to == "48600100200":
            raise RuntimeError("zły numer")

    monkeypatch.setattr(reminders, "send_sms", flaky)
    app = live(make_app)
    add(app)
    add(app, phone="48600100201", due=date(2027, 1, 12))
    for _ in range(5):
        reminders.run(app.state.sessions, app.state.settings)
    assert calls.count("48600100200") == 3 and calls.count("48600100201") == 1


def test_booked_and_opted_out_are_skipped(app):
    booked = add(app)
    add(app, phone="48600100201", opted_out=True)
    with app.state.sessions() as session:
        session.add(Booking(client_id=booked.id, starts_at=datetime(2026, 12, 28, 8)))
        session.commit()
        assert reminders.pending(session, False, NOW.date()) == []


def test_live_mode_refuses_localhost_link(make_app):
    app = make_app(tryb="na_zywo", sms_token="x")
    add(app)
    page = TestClient(app).post("/wyslij", auth=AUTH)
    assert page.status_code == 400 and rows(app, Reminder) == []


# --- wizyty ----------------------------------------------------------------------


def test_slots_skip_weekends_holidays_and_blocked_days(app):
    http = TestClient(app)
    http.post("/blokada", auth=AUTH, data={"day": "2026-12-28"})
    with app.state.sessions() as session:
        days = list(free_slots(session, app.state.settings.godziny, NOW))
    # 24-27.12 to Wigilia, swieta i weekend, 28.12 zablokowany recznie.
    assert days[:2] == [date(2026, 12, 23), date(2026, 12, 29)]


def test_booking_flow(app):
    one, two = add(app), add(app, phone="48600100201", name="Ewa")
    http = TestClient(app)
    slot = "2026-12-23T10:00:00"
    assert "Twoja wizyta" in http.post(f"/t/{one.token}", data={"slot": slot}).text
    assert http.post(f"/t/{two.token}", data={"slot": slot}).status_code == 409
    # Zmiana terminu zwalnia poprzednia godzine.
    http.post(f"/t/{one.token}", data={"slot": "2026-12-23T12:00:00"})
    assert http.post(f"/t/{two.token}", data={"slot": slot}).status_code == 200
    http.post(f"/t/{two.token}/odwolaj")
    assert sorted(b.status for b in rows(app, Booking)) == ["booked", "cancelled"]


def test_race_for_one_slot_is_stopped_by_database(app, monkeypatch):
    one, two = add(app), add(app, phone="48600100201")
    slot = datetime(2026, 12, 23, 10)
    monkeypatch.setattr(main, "free_slots", lambda *a: {slot.date(): [slot]})
    http = TestClient(app)
    codes = [http.post(f"/t/{c.token}", data={"slot": slot.isoformat()}).status_code for c in (one, two)]
    assert codes == [200, 409] and len(rows(app, Booking)) == 1


@pytest.mark.parametrize("slot", ["2026-12-25T10:00:00", "2026-12-23T03:00:00", "2026-12-22T14:00:00", "2026-12-23T10:00:00Z"])
def test_made_up_slot_is_rejected(app, slot):
    assert TestClient(app).post(f"/t/{add(app).token}", data={"slot": slot}).status_code == 409


def test_done_visit_starts_next_cycle(app, monkeypatch):
    client = add(app)
    http = TestClient(app)
    http.post(f"/t/{client.token}", data={"slot": "2026-12-23T10:00:00"})
    booking = rows(app, Booking)[0]
    assert http.post(f"/wizyta/{booking.id}/wykonana", auth=AUTH).status_code == 400
    monkeypatch.setattr(main, "now", lambda: datetime(2026, 12, 23, 15))
    http.post(f"/wizyta/{booking.id}/wykonana", auth=AUTH)
    assert rows(app, Client)[0].due == date(2027, 12, 23)


# --- dostep ----------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/", "/kalendarz", "/wiadomosci", "/szablon.xlsx"])
def test_panel_needs_password(app, path):
    http = TestClient(app)
    assert http.get(path).status_code == 401
    assert http.get(path, auth=("firma", "złe")).status_code == 401
    assert http.get(path, auth=AUTH).status_code == 200


def test_foreign_form_is_rejected(app):
    response = TestClient(app).post("/wyslij", auth=AUTH, headers={"Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 403


def test_no_password_no_start(tmp_path):
    with pytest.raises(RuntimeError):
        main.create_app(Settings(_env_file=None, haslo="", data_dir=tmp_path))


def test_client_page_hides_personal_data_and_unknown_link_is_404(app):
    client = add(app, name="Jan Tajny", address="ul. Ukryta 1", email="jan@example.com")
    http = TestClient(app)
    page = http.get(f"/t/{client.token}").text
    assert not any(x in page for x in ("Tajny", "Ukryta", "600", "jan@"))
    assert http.get("/t/zgaduje").status_code == 404


def test_delete_removes_history(app):
    client = add(app)
    reminders.run(app.state.sessions, app.state.settings)
    TestClient(app).post(f"/klient/{client.id}/usun", auth=AUTH)
    assert rows(app, Client) == [] and rows(app, Reminder) == []
