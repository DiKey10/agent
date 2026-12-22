import json
from concurrent.futures import Executor, Future
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.telegram as tg
from app.config import Settings
from app.models import Base, Recipe
from app.pipeline.orchestrator import RecipeRejected

OWNER = 11
REEL = "https://www.instagram.com/reel/AbC123/"


class InlineExecutor(Executor):
    def submit(self, fn, /, *args, **kwargs):
        future = Future()
        future.set_result(fn(*args, **kwargs))
        return future


class FakeTelegram:
    """Udaje serwer Telegrama i zapamietuje, co bot wyslal."""

    def __init__(self):
        self.calls = []
        self.queued = {}  # metoda -> lista odpowiedzi do oddania w kolejnosci

    def __call__(self, request):
        method = request.url.path.rsplit("/", 1)[-1]
        is_json = request.headers["content-type"] == "application/json"
        self.calls.append((method, json.loads(request.content) if is_json else {}))
        if self.queued.get(method):
            status, body = self.queued[method].pop(0)
            return httpx.Response(status, json=body)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

    def texts(self, method="sendMessage"):
        return [params["text"] for name, params in self.calls if name == method]


class FakePipeline:
    def __init__(self, error=None):
        self.error = error
        self.urls = []

    def run(self, url, session, progress):
        self.urls.append(url)
        progress("downloading", "Pobieram rolke...")
        if self.error:
            raise self.error
        recipe = make_recipe()
        session.add(recipe)
        session.flush()
        return SimpleNamespace(recipe=recipe)


def make_recipe(**overrides):
    values = {
        "shortcode": "AbC123",
        "url": REEL,
        "title_pl": "Żurek <domowy>",
        "ingredients": [{"name_pl": "Kiełbasa", "quantity": "200", "unit": "g"}],
        "steps": [{"number": 1, "text_pl": "Zagotuj wodę."}],
        "tags_pl": ["zupa"],
        "kcal": 350.0,
    }
    return Recipe(**(values | overrides))


@pytest.fixture
def session_scope(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    @contextmanager
    def scope():
        with factory.begin() as session:
            yield session

    monkeypatch.setattr(tg, "session_scope", scope)
    return scope


@pytest.fixture
def server():
    return FakeTelegram()


@pytest.fixture
def make_bot(session_scope, server, tmp_path):
    def make(pipeline=None, allowed=str(OWNER)):
        return tg.Bot(
            tg.TelegramClient("123:sekret", transport=httpx.MockTransport(server)),
            Settings(_env_file=None, telegram_allowed_users=allowed, data_dir=tmp_path),
            pipeline=pipeline or FakePipeline(),
            executor=InlineExecutor(),
        )

    return make


def update(text, user=OWNER, chat_type="private"):
    return {
        "update_id": 100,
        "message": {"from": {"id": user}, "chat": {"id": user, "type": chat_type}, "text": text},
    }


def test_link_returns_recipe(make_bot, server):
    pipeline = FakePipeline()
    make_bot(pipeline).handle_update(update(f"Zobacz! {REEL}?igsh=abc== super"))

    assert pipeline.urls == [REEL]
    assert server.texts("editMessageText") == ["Pobieram rolke...", "Gotowe."]
    recipe = server.texts()[-1]
    assert "<b>Żurek &lt;domowy&gt;</b>" in recipe
    assert "Kiełbasa – 200 g" in recipe


def test_known_link_skips_pipeline(make_bot, server, session_scope):
    with session_scope() as session:
        session.add(make_recipe())
    pipeline = FakePipeline()
    make_bot(pipeline).handle_update(update(REEL))

    assert pipeline.urls == []
    assert "Żurek" in server.texts()[-1]


@pytest.mark.parametrize("allowed", ["", "999"])
def test_stranger_only_learns_own_id(make_bot, server, allowed):
    pipeline = FakePipeline()
    make_bot(pipeline, allowed=allowed).handle_update(update(REEL))

    assert pipeline.urls == []
    assert len(server.calls) == 1
    assert str(OWNER) in server.texts()[0]


def test_stranger_in_group_is_ignored(make_bot, server):
    make_bot(allowed="999").handle_update(update(REEL, chat_type="group"))
    assert server.calls == []


@pytest.mark.parametrize(
    "error,expected",
    [
        (RecipeRejected("To recenzja lokalu."), "Pominięte: To recenzja lokalu."),
        (RuntimeError("film niedostepny"), "Nie udało się: film niedostepny"),
    ],
)
def test_failure_is_reported(make_bot, server, error, expected):
    make_bot(FakePipeline(error)).handle_update(update(REEL))
    assert server.texts("editMessageText")[-1] == expected


@pytest.mark.parametrize("query,found", [("żurek", True), ("KIEŁBASA zupa", True), ("pizza", False)])
def test_search(make_bot, server, session_scope, query, found):
    with session_scope() as session:
        session.add(make_recipe())
    make_bot().handle_update(update(query))
    assert ("/p1 Żurek" in server.texts()[-1]) is found


@pytest.mark.parametrize("command", ["/p1", "/p1@moj_bot"])
def test_recipe_by_command(make_bot, server, session_scope, command):
    with session_scope() as session:
        session.add(make_recipe())
    make_bot().handle_update(update(command))
    assert "Zagotuj wodę." in server.texts()[-1]


def test_photo_problem_does_not_block_recipe(make_bot, server, session_scope, tmp_path):
    (tmp_path / "foto.jpg").write_bytes(b"x")
    with session_scope() as session:
        session.add(make_recipe(thumbnail_path="foto.jpg"))
    server.queued["sendPhoto"] = [(400, {"ok": False, "error_code": 400, "description": "bad"})]
    make_bot().handle_update(update("/p1"))

    assert [name for name, _ in server.calls] == ["sendPhoto", "sendMessage"]


def test_rate_limit_is_retried(make_bot, server, monkeypatch):
    waits = []
    monkeypatch.setattr(tg.time, "sleep", waits.append)
    server.queued["sendMessage"] = [
        (429, {"ok": False, "error_code": 429, "parameters": {"retry_after": 4}})
    ]
    make_bot().handle_update(update("/pomoc"))

    assert waits == [4]
    assert len(server.texts()) == 2


def test_bad_message_does_not_stop_polling(make_bot, server):
    broken = {"update_id": 5, "message": {"from": {"id": OWNER}}}
    ok = update("/pomoc") | {"update_id": 6}
    server.queued["getUpdates"] = [(200, {"ok": True, "result": [broken, ok]})]

    assert make_bot().poll_once(0) == 7
    assert len(server.texts()) == 1


def test_run_retries_after_outage_and_stops_on_bad_token(make_bot, server):
    server.queued["getUpdates"] = [
        (502, {"ok": False, "error_code": 502, "description": "Bad Gateway"}),
        (401, {"ok": False, "error_code": 401, "description": "Unauthorized"}),
    ]
    waits = []
    with pytest.raises(tg.TelegramError, match="Unauthorized"):
        make_bot().run(sleep=waits.append)
    assert waits == [tg.RETRY_DELAY_S]


def test_split_message_keeps_lines_whole():
    text = "\n".join(f"{i}. " + "x" * 90 for i in range(100))
    parts = tg.split_message(text)

    assert len(parts) > 1
    assert all(len(part) <= tg.MAX_MESSAGE_CHARS for part in parts)
    assert "\n".join(parts) == text
