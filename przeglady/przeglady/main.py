from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Iterator
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload, sessionmaker

from przeglady import importer, reminders
from przeglady.config import Settings, now
from przeglady.models import Base, BlockedDay, Booking, Client, Reminder
from przeglady.slots import free_slots

log = logging.getLogger(__name__)
BASE_DIR = Path(__file__).parent
MAX_UPLOAD = 5 * 1024 * 1024
AUTO_EVERY_S = 15 * 60

DAYS = ["poniedziałek", "wtorek", "środa", "czwartek", "piątek", "sobota", "niedziela"]
MONTHS = ["stycznia", "lutego", "marca", "kwietnia", "maja", "czerwca", "lipca", "sierpnia",
          "września", "października", "listopada", "grudnia"]
NOTICES = {
    "podglad": "Przygotowane podglądy: {n}. Nic nie zostało wysłane.",
    "wyslane": "Wysłane przypomnienia: {n}.",
    "dodany": "Klient zapisany.",
    "usuniety": "Klient i jego historia zostały usunięte.",
    "wykonana": "Przegląd odhaczony. Następny termin policzony.",
    "odwolana": "Wizyta odwołana, godzina znów jest wolna. Daj znać klientowi.",
    "blokada": "Zapisane. Klienci widzą już aktualne terminy.",
}

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
templates.env.filters["dzien"] = lambda d: f"{DAYS[d.weekday()]}, {d.day} {MONTHS[d.month - 1]}"
templates.env.filters["data"] = lambda d: f"{d:%d.%m.%Y}"
templates.env.filters["tel"] = lambda p: f"{p[2:5]} {p[5:8]} {p[8:]}" if p else ""

admin = APIRouter()
public = APIRouter()
basic = HTTPBasic(realm="Panel firmy")


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_session(request: Request) -> Iterator[Session]:
    with request.app.state.sessions() as session:
        yield session


Config = Annotated[Settings, Depends(get_settings)]
Db = Annotated[Session, Depends(get_session)]


def require_admin(
    request: Request, settings: Config, credentials: Annotated[HTTPBasicCredentials, Depends(basic)]
) -> None:
    user_ok = secrets.compare_digest(credentials.username.encode(), b"firma")
    password_ok = secrets.compare_digest(credentials.password.encode(), settings.haslo.encode())
    if not (user_ok and password_ok):
        raise HTTPException(401, "Zły login lub hasło.", {"WWW-Authenticate": "Basic"})
    # Przegladarka dokleja haslo takze do formularzy z obcych stron - te odrzucamy.
    if request.method == "POST" and request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        raise HTTPException(403, "Żądanie z obcej strony.")


def back(path: str, notice: str, n: int = 0) -> RedirectResponse:
    return RedirectResponse(f"{path}?info={notice}&n={n}", status_code=303)


def notice_text(info: str, n: int) -> str:
    return NOTICES.get(info, "").format(n=n)


def status_of(client: Client, today: date) -> tuple[str, str]:
    if client.booking:
        return "booked", f"umówiony {client.booking.starts_at:%d.%m, %H:%M}"
    if client.opted_out:
        return "muted", "bez przypomnień"
    left = (client.due - today).days
    if left < 0:
        return "overdue", f"{-left} dni po terminie" if left < -1 else "1 dzień po terminie"
    if left <= reminders.STAGES[0]:
        return "soon", "dzisiaj" if left == 0 else "jutro" if left == 1 else f"za {left} dni"
    return "ok", "na bieżąco"


# --- Panel firmy ---------------------------------------------------------------


def render_index(
    request: Request, session: Session, settings: Settings,
    q: str = "", stan: str = "", notice: str = "", error: str = "",
    imported: dict[str, Any] | None = None, status_code: int = 200,
) -> HTMLResponse:
    today = now().date()
    clients = sorted(
        session.scalars(select(Client).options(selectinload(Client.bookings))), key=lambda c: c.due
    )
    rows = [(c, *status_of(c, today)) for c in clients]
    counts = {key: sum(r[1] == key for r in rows) for key in ("overdue", "soon", "booked", "ok", "muted")}
    needle = q.strip().lower()
    visible = [
        r for r in rows
        if (not stan or r[1] == stan)
        and needle in f"{r[0].name} {r[0].address} {r[0].phone} {r[0].email} {r[0].service}".lower()
    ]
    waiting = [
        c for c in reminders.pending(session, settings.live, today)
        if reminders.pick_channel(c, settings)
    ]
    sample = None
    if waiting:
        channel, _ = reminders.pick_channel(waiting[0], settings)
        sample = reminders.compose(waiting[0], settings, today, channel)
    return templates.TemplateResponse(request, "index.html", {
        "s": settings, "rows": visible, "total": len(rows), "counts": counts, "q": q, "stan": stan,
        "waiting": waiting, "sample": sample, "notice": notice, "error": error, "imported": imported,
        "today": today,
    }, status_code=status_code)


@admin.get("/", response_class=HTMLResponse)
def index(request: Request, session: Db, settings: Config,
          q: str = "", stan: str = "", info: str = "", n: int = 0) -> HTMLResponse:
    return render_index(request, session, settings, q, stan, notice_text(info, n))


@admin.get("/szablon.xlsx")
def template() -> Response:
    return Response(
        importer.template_xlsx(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="klienci-szablon.xlsx"'},
    )


@admin.post("/import", response_class=HTMLResponse)
def import_file(request: Request, plik: UploadFile, session: Db, settings: Config) -> HTMLResponse:
    content = plik.file.read(MAX_UPLOAD + 1)
    try:
        if len(content) > MAX_UPLOAD:
            raise ValueError("Plik jest za duży (limit 5 MB).")
        imported = importer.import_clients(session, plik.filename or "", content, now().date())
    except ValueError as exc:
        return render_index(request, session, settings, error=str(exc), status_code=400)
    session.commit()
    return render_index(request, session, settings, imported=imported)


@admin.post("/klient")
def add_client(
    request: Request, session: Db, settings: Config,
    name: Annotated[str, Form()], service: Annotated[str, Form()], last_done: Annotated[str, Form()],
    phone: Annotated[str, Form()] = "", email: Annotated[str, Form()] = "",
    address: Annotated[str, Form()] = "", interval_months: Annotated[str, Form()] = "12",
) -> Response:
    raw = {"name": name, "service": service, "last_done": last_done, "phone": phone,
           "email": email, "address": address, "interval_months": interval_months}
    try:
        importer.save_client(session, importer.parse_client(raw, now().date()))
    except ValueError as exc:
        return render_index(request, session, settings, error=f"Nie zapisano: {exc}.", status_code=400)
    session.commit()
    return back("/", "dodany")


@admin.post("/klient/{client_id}/usun")
def delete_client(client_id: int, session: Db) -> RedirectResponse:
    client = session.get(Client, client_id)
    if client:
        session.delete(client)
        session.commit()
    return back("/", "usuniety")


@admin.post("/wyslij")
def send_now(request: Request, session: Db, settings: Config) -> Response:
    try:
        result = reminders.run(request.app.state.sessions, settings)
    except reminders.ConfigError as exc:
        return render_index(request, session, settings, error=str(exc), status_code=400)
    if result["failed"]:
        return RedirectResponse("/wiadomosci", status_code=303)
    return back("/wiadomosci", "wyslane" if settings.live else "podglad", result["sent"])


@admin.get("/wiadomosci", response_class=HTMLResponse)
def messages(request: Request, session: Db, settings: Config, info: str = "", n: int = 0) -> HTMLResponse:
    items = session.scalars(
        select(Reminder).options(selectinload(Reminder.client)).order_by(Reminder.id.desc()).limit(200)
    ).all()
    return templates.TemplateResponse(request, "messages.html", {
        "s": settings, "items": items, "notice": notice_text(info, n),
    })


@admin.get("/kalendarz", response_class=HTMLResponse)
def calendar_page(request: Request, session: Db, settings: Config, info: str = "", n: int = 0) -> HTMLResponse:
    today = now().date()
    bookings = session.scalars(
        select(Booking).where(Booking.status == "booked")
        .options(selectinload(Booking.client)).order_by(Booking.starts_at)
    ).all()
    days: dict[date, list[Booking]] = {}
    for booking in bookings:
        days.setdefault(booking.starts_at.date(), []).append(booking)
    blocked = session.scalars(
        select(BlockedDay.day).where(BlockedDay.day >= today).order_by(BlockedDay.day)
    ).all()
    return templates.TemplateResponse(request, "calendar.html", {
        "s": settings, "days": days, "blocked": blocked, "today": today, "notice": notice_text(info, n),
    })


@admin.post("/wizyta/{booking_id}/{action}")
def close_booking(booking_id: int, action: str, session: Db) -> RedirectResponse:
    booking = session.get(Booking, booking_id)
    if booking is None or booking.status != "booked" or action not in ("wykonana", "odwolana"):
        raise HTTPException(404, "Nie ma takiej wizyty.")
    if action == "wykonana":
        if booking.starts_at.date() > now().date():
            raise HTTPException(400, "Ta wizyta jeszcze się nie odbyła.")
        booking.status = "done"
        booking.client.last_done = max(booking.client.last_done, booking.starts_at.date())
    else:
        booking.status = "cancelled"
    session.commit()
    return back("/kalendarz", action)


@admin.post("/blokada")
def toggle_blocked(day: Annotated[date, Form()], session: Db) -> RedirectResponse:
    existing = session.get(BlockedDay, day)
    if existing:
        session.delete(existing)
    else:
        session.add(BlockedDay(day=day))
    session.commit()
    return back("/kalendarz", "blokada")


# --- Strona klienta ------------------------------------------------------------


def find_client(session: Session, token: str) -> Client:
    client = session.scalars(select(Client).where(Client.token == token)).first()
    if client is None:
        raise HTTPException(404, "Ten link jest nieaktywny. Zadzwoń do firmy.")
    return client


def render_visit(request: Request, session: Session, settings: Settings, client: Client,
                 error: str = "", status_code: int = 200) -> HTMLResponse:
    moment = now()
    return templates.TemplateResponse(request, "visit.html", {
        "s": settings, "client": client, "booking": client.booking, "moment": moment,
        "days": free_slots(session, settings.godziny, moment), "error": error,
    }, status_code=status_code, headers={"X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer"})


@public.get("/t/{token}", response_class=HTMLResponse)
def visit(request: Request, token: str, session: Db, settings: Config) -> HTMLResponse:
    return render_visit(request, session, settings, find_client(session, token))


@public.post("/t/{token}")
def book(request: Request, token: str, slot: Annotated[datetime, Form()],
         session: Db, settings: Config) -> Response:
    client = find_client(session, token)
    booking = client.booking
    if booking and booking.starts_at <= now():
        return render_visit(request, session, settings, client, "Ta wizyta już się zaczęła.", 409)
    taken = "Ktoś właśnie zajął tę godzinę. Wybierz inną."
    if slot not in free_slots(session, settings.godziny, now()).get(slot.date(), []):
        return render_visit(request, session, settings, client, taken, 409)
    if booking:
        booking.starts_at = slot
    else:
        session.add(Booking(client_id=client.id, starts_at=slot))
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        return render_visit(request, session, settings, find_client(session, token), taken, 409)
    return RedirectResponse(f"/t/{token}", status_code=303)


@public.post("/t/{token}/odwolaj")
def cancel(token: str, session: Db) -> RedirectResponse:
    booking = find_client(session, token).booking
    if booking and booking.starts_at > now():
        booking.status = "cancelled"
        session.commit()
    return RedirectResponse(f"/t/{token}", status_code=303)


@public.post("/t/{token}/przypomnienia")
def toggle_reminders(token: str, session: Db) -> RedirectResponse:
    client = find_client(session, token)
    client.opted_out = not client.opted_out
    session.commit()
    return RedirectResponse(f"/t/{token}", status_code=303)


# --- Start ---------------------------------------------------------------------


async def auto_send(app: FastAPI) -> None:
    while True:
        if 9 <= now().hour < 18:
            try:
                result = await asyncio.to_thread(reminders.run, app.state.sessions, app.state.settings)
                log.info("Automatyczna wysylka: %s", result)
            except Exception:
                log.exception("Automatyczna wysylka nie powiodla sie")
        await asyncio.sleep(AUTO_EVERY_S)


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(auto_send(app)) if app.state.settings.auto else None
    yield
    if task:
        task.cancel()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    if not settings.haslo:
        raise RuntimeError("Ustaw PRZEGLADY_HASLO w pliku .env - panel zawiera dane klientów.")
    if settings.auto:
        reminders.check_config(settings)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{settings.data_dir / 'przeglady.db'}")
    Base.metadata.create_all(engine)

    app = FastAPI(title="Przeglądy", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.sessions = sessionmaker(bind=engine, expire_on_commit=False)
    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
    app.include_router(public)
    app.include_router(admin, dependencies=[Depends(require_admin)])
    return app
