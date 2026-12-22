"""Bot na Telegramie: link do rolki wchodzi, przepis wychodzi.

Cienka warstwa nad tym samym pipeline'em, co web i konsola. Wiadomosci
pobieramy przez long polling, a nie webhook - dzieki temu bot dziala na
domowym komputerze, bez publicznego adresu i otwartych portow.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from concurrent.futures import Executor, ThreadPoolExecutor
from html import escape
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

from app.config import Settings
from app.db import session_scope
from app.models import Recipe
from app.pipeline.downloader import parse_shortcode
from app.pipeline.orchestrator import Pipeline, RecipeRejected

logger = logging.getLogger(__name__)

POLL_TIMEOUT_S = 50
RETRY_DELAY_S = 5
MAX_MESSAGE_CHARS = 4096
MAX_RESULTS = 15

_REEL_RE = re.compile(
    r"instagram\.com/(?:reels?|p|tv)/[A-Za-z0-9_-]+", re.IGNORECASE
)
_RECIPE_COMMAND_RE = re.compile(r"/p(\d{1,9})")

HELP = (
    "Wyślij mi link do rolki z Instagrama, a odeślę gotowy przepis po polsku.\n\n"
    "Możesz też napisać, czego szukasz, np. <i>kurczak ryż</i>. Przejrzę zapisane "
    "przepisy.\n\n"
    "/lista – ostatnio dodane przepisy\n"
    "/pomoc – ta wiadomość"
)


class TelegramError(RuntimeError):
    def __init__(self, code: int, description: str) -> None:
        super().__init__(f"Telegram: {description} ({code})")
        self.code = code


class TelegramClient:
    def __init__(
        self,
        token: str,
        base_url: str = "https://api.telegram.org",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        # httpx loguje pelne adresy, a w adresie Telegrama siedzi token bota.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        self._http = httpx.Client(
            base_url=f"{base_url}/bot{token}/",
            timeout=httpx.Timeout(20, read=POLL_TIMEOUT_S + 15),
            transport=transport,
        )

    def call(
        self, method: str, files: dict[str, Any] | None = None, **params: Any
    ) -> Any:
        for attempt in range(3):
            if files:
                response = self._http.post(method, data=params, files=files)
            else:
                response = self._http.post(method, json=params)
            try:
                body = response.json()
            except ValueError:
                raise TelegramError(
                    response.status_code, "nieczytelna odpowiedz serwera"
                ) from None
            if body.get("ok"):
                return body["result"]

            code = body.get("error_code", response.status_code)
            if code == 429 and attempt < 2:
                time.sleep(body.get("parameters", {}).get("retry_after", 1))
                continue
            raise TelegramError(code, body.get("description", "nieznany blad"))

    def send(self, chat_id: int, html: str) -> int:
        """Wysyla tekst, w razie potrzeby w kilku czesciach. Zwraca id ostatniej."""
        message_id = 0
        for part in split_message(html):
            message_id = self.call(
                "sendMessage",
                chat_id=chat_id,
                text=part,
                parse_mode="HTML",
                link_preview_options={"is_disabled": True},
            )["message_id"]
        return message_id


def split_message(text: str, limit: int = MAX_MESSAGE_CHARS) -> list[str]:
    """Dzieli na granicach linii. Kazdy znacznik HTML zamykamy w tej samej linii,
    w ktorej go otwieramy, wiec podzial nigdy go nie rozerwie."""
    parts: list[str] = []
    current = ""
    for line in text.split("\n"):
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit and current:
            parts.append(current)
            candidate = line
        current = candidate
    if current.strip():
        parts.append(current)
    return parts


def find_reels(text: str) -> list[str]:
    """Linki do rolek z wiadomosci, bez powtorzen i bez parametrow sledzacych."""
    links = (f"https://www.{match}/" for match in _REEL_RE.findall(text))
    return list(dict.fromkeys(links))


def format_recipe(recipe: Recipe) -> str:
    lines = [f"<b>{escape(recipe.title_pl)}</b>"]
    if recipe.summary_pl:
        # Podzial wiadomosci zaklada, ze znacznik miesci sie w jednej linii.
        lines.append(f"<i>{escape(' '.join(recipe.summary_pl.split()))}</i>")

    facts = []
    if recipe.servings:
        facts.append(f"Porcje: {recipe.servings}")
    if recipe.prep_time_min:
        facts.append(f"Przygotowanie: {recipe.prep_time_min} min")
    if recipe.cook_time_min:
        facts.append(f"Gotowanie: {recipe.cook_time_min} min")
    if facts:
        lines += ["", " · ".join(facts)]

    if recipe.ingredients:
        lines += ["", "<b>Składniki</b>"]
        for item in recipe.ingredients:
            amount = " ".join(filter(None, [item.get("quantity"), item.get("unit")]))
            line = f"• {item['name_pl']}"
            if amount:
                line += f" – {amount}"
            if item.get("note"):
                line += f" ({item['note']})"
            lines.append(escape(line))

    if recipe.steps:
        lines += ["", "<b>Przygotowanie</b>"]
        lines += [escape(f"{s['number']}. {s['text_pl']}") for s in recipe.steps]

    if recipe.tips_pl:
        lines += ["", "<b>Wskazówki</b>"]
        lines += [escape(f"• {tip}") for tip in recipe.tips_pl]

    macros = [
        f"{label} {value:.0f}{unit}"
        for label, value, unit in (
            ("", recipe.kcal, " kcal"),
            ("białko", recipe.protein_g, " g"),
            ("tłuszcz", recipe.fat_g, " g"),
            ("węglowodany", recipe.carbs_g, " g"),
        )
        if value is not None
    ]
    if macros:
        basis = {"per_100g": "w 100 g", "total": "w całości"}.get(
            recipe.macros_basis or "", "w porcji"
        )
        estimated = ", szacunkowo" if recipe.macros_estimated else ""
        lines += [
            "",
            f"<b>Wartości odżywcze</b> ({basis}{estimated})",
            ", ".join(m.strip() for m in macros),
        ]

    lines += ["", f'<a href="{escape(recipe.url)}">Oryginalna rolka</a>']
    return "\n".join(lines)


def search_recipes(query: str) -> list[Recipe]:
    """Przepisy zawierajace wszystkie slowa zapytania, od najnowszych.

    Filtrujemy w Pythonie, bo LIKE w SQLite nie zrownuje wielkosci polskich
    liter ("żurek" nie znalazlby "Żurek"). Przy domowej bazie to bez roznicy.
    """
    words = query.casefold().split()

    def matches(recipe: Recipe) -> bool:
        haystack = " ".join(
            [
                recipe.title_pl,
                recipe.summary_pl or "",
                *(recipe.tags_pl or []),
                *(item["name_pl"] for item in recipe.ingredients or []),
            ]
        ).casefold()
        return all(word in haystack for word in words)

    with session_scope() as session:
        recipes = session.scalars(select(Recipe).order_by(Recipe.created_at.desc()))
        return [recipe for recipe in recipes if matches(recipe)]


def _format_list(recipes: list[Recipe]) -> str:
    lines = [f"/p{r.id} {escape(r.title_pl)}" for r in recipes[:MAX_RESULTS]]
    if len(recipes) > MAX_RESULTS:
        lines += ["", f"Pokazuję {MAX_RESULTS} z {len(recipes)}. Dopisz słowo, żeby zawęzić."]
    return "\n".join(lines)


class Bot:
    def __init__(
        self,
        client: TelegramClient,
        settings: Settings,
        pipeline: Pipeline | None = None,
        executor: Executor | None = None,
    ) -> None:
        self.client = client
        self.settings = settings
        self.allowed = settings.telegram_user_ids
        self.pipeline = pipeline or Pipeline(settings)
        # Jeden watek: rolki ida po kolei, wiec ten sam link wyslany dwa razy
        # nie pobiera sie rownolegle do tego samego katalogu.
        self.executor = executor or ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="telegram"
        )

    def handle_update(self, update: dict[str, Any]) -> None:
        message = update.get("message") or {}
        user_id = message.get("from", {}).get("id")
        text = (message.get("text") or message.get("caption") or "").strip()
        if user_id is None:
            return
        chat_id = message["chat"]["id"]

        if user_id not in self.allowed:
            # W grupach milczymy, zeby nie odpowiadac kazdemu na wszystko.
            if message["chat"].get("type") == "private":
                self.client.send(
                    chat_id,
                    "Nie masz jeszcze dostępu do tego bota.\n"
                    f"Twój numer ID: <code>{user_id}</code>\n\n"
                    "Właściciel bota musi dopisać go do TELEGRAM_ALLOWED_USERS "
                    "w pliku .env i uruchomić bota ponownie.",
                )
            return

        if reels := find_reels(text):
            for url in reels:
                self._start(chat_id, url)
            return

        # W grupie komendy przychodza jako /lista@nazwa_bota.
        command = text.split()[0].split("@")[0].lower() if text else ""
        if match := _RECIPE_COMMAND_RE.fullmatch(command):
            self._send_by_id(chat_id, int(match.group(1)))
        elif command == "/lista":
            recipes = search_recipes("")
            self.client.send(
                chat_id,
                _format_list(recipes)
                if recipes
                else "Nie ma jeszcze żadnych przepisów. Wyślij link do rolki.",
            )
        elif not text or command.startswith("/"):
            self.client.send(chat_id, HELP)
        elif "://" in text:
            self.client.send(
                chat_id,
                "Tego linku nie obsłużę. Potrzebuję adresu w postaci "
                "https://www.instagram.com/reel/…",
            )
        else:
            recipes = search_recipes(text)
            self.client.send(
                chat_id,
                _format_list(recipes)
                if recipes
                else f"Nie mam przepisu pasującego do „{escape(text[:100])}”.",
            )

    def _send_by_id(self, chat_id: int, recipe_id: int) -> None:
        with session_scope() as session:
            recipe = session.get(Recipe, recipe_id)
        if recipe is None:
            self.client.send(chat_id, "Nie ma takiego przepisu.")
        else:
            self._send_recipe(chat_id, recipe)

    def _start(self, chat_id: int, url: str) -> None:
        # Znany przepis oddajemy od razu - pipeline najpierw pobralby film.
        with session_scope() as session:
            recipe = session.scalar(
                select(Recipe).where(Recipe.shortcode == parse_shortcode(url))
            )
        if recipe is not None:
            self._send_recipe(chat_id, recipe)
            return
        status_id = self.client.send(chat_id, "Przyjęte, czekam na swoją kolej…")
        self.executor.submit(self._process, chat_id, status_id, url)

    def _process(self, chat_id: int, status_id: int, url: str) -> None:
        def show(text: str) -> None:
            # Nieudana aktualizacja statusu nie moze przerwac robienia przepisu.
            try:
                self.client.call(
                    "editMessageText",
                    chat_id=chat_id,
                    message_id=status_id,
                    text=text[:MAX_MESSAGE_CHARS],
                )
            except (TelegramError, httpx.HTTPError) as exc:
                logger.warning("Nie udalo sie zmienic statusu: %s", exc)

        try:
            with session_scope() as session:
                recipe = self.pipeline.run(
                    url, session, progress=lambda _status, message: show(message)
                ).recipe
        except RecipeRejected as exc:
            show(f"Pominięte: {exc.reason}")
            return
        except Exception as exc:
            logger.exception("Rolka %s nie powiodla sie", url)
            show(f"Nie udało się: {exc}")
            return

        show("Gotowe.")
        try:
            self._send_recipe(chat_id, recipe)
        except (TelegramError, httpx.HTTPError) as exc:
            logger.error("Nie udalo sie wyslac przepisu %s: %s", recipe.id, exc)
            show(f"Przepis jest zapisany, ale nie udało się go wysłać. Spróbuj: /p{recipe.id}")

    def _send_recipe(self, chat_id: int, recipe: Recipe) -> None:
        if recipe.thumbnail_path:
            photo = Path(self.settings.data_dir) / recipe.thumbnail_path
            # Zdjecie jest dodatkiem - bez niego przepis i tak ma dojsc.
            try:
                self.client.call(
                    "sendPhoto",
                    files={"photo": (photo.name, photo.read_bytes())},
                    chat_id=chat_id,
                )
            except (OSError, TelegramError, httpx.HTTPError) as exc:
                logger.warning("Nie udalo sie wyslac zdjecia: %s", exc)
        self.client.send(chat_id, format_recipe(recipe))

    def poll_once(self, offset: int) -> int:
        """Obsluguje jedna porcje wiadomosci i zwraca offset dla nastepnej."""
        updates = self.client.call(
            "getUpdates",
            offset=offset,
            timeout=POLL_TIMEOUT_S,
            allowed_updates=["message"],
        )
        for update in updates:
            offset = update["update_id"] + 1
            try:
                self.handle_update(update)
            except Exception:
                # Jedna zla wiadomosc nie moze polozyc bota.
                logger.exception("Nie udalo sie obsluzyc wiadomosci")
        return offset

    def run(self, sleep: Callable[[float], None] = time.sleep) -> None:
        offset = 0
        try:
            while True:
                try:
                    offset = self.poll_once(offset)
                except TelegramError as exc:
                    if exc.code in (401, 404):
                        raise
                    logger.warning("%s - ponawiam za %s s", exc, RETRY_DELAY_S)
                    sleep(RETRY_DELAY_S)
                except httpx.HTTPError as exc:
                    logger.warning("Brak polaczenia z Telegramem: %s", exc)
                    sleep(RETRY_DELAY_S)
        finally:
            self.executor.shutdown(wait=False, cancel_futures=True)


def run_bot(settings: Settings) -> None:
    if not settings.telegram_bot_token:
        raise ValueError(
            "Brak TELEGRAM_BOT_TOKEN w pliku .env. Token dostaniesz od @BotFather."
        )
    client = TelegramClient(settings.telegram_bot_token)
    bot = Bot(client, settings)
    try:
        me = client.call("getMe")
    except TelegramError as exc:
        if exc.code in (401, 404):
            raise ValueError("Telegram odrzucil token. Sprawdz TELEGRAM_BOT_TOKEN.") from exc
        raise
    except httpx.HTTPError as exc:
        raise ValueError(f"Brak polaczenia z Telegramem: {exc}") from exc

    logger.info("Bot dziala: https://t.me/%s (Ctrl+C konczy)", me["username"])
    if not bot.allowed:
        logger.warning(
            "TELEGRAM_ALLOWED_USERS jest puste. Napisz do bota /start, zeby poznac swoj numer ID."
        )
    bot.run()
