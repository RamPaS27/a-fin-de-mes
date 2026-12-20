import io
import json
import stat
import sys
import urllib.error
import urllib.request

import pytest

from afm.ai import config
from afm.ai.categorize import SuggestResult, suggest_categories, test_connection
from afm.ai.providers import PROVIDERS, AIError, GitHubModelsProvider
from afm.db import services
from afm.db.connection import connect
from afm.db.models import NewTransaction
from afm.db.transactions import get_transaction, insert_transaction, update_transaction


class FakeProvider:
    name = "fake"

    def __init__(self, answer=None, *, before=None):
        self.answer = answer  # callable(payload) -> texto, o None: todo null
        self.before = before
        self.calls: list[tuple[str, str]] = []

    def complete(self, system, user):
        self.calls.append((system, user))
        if self.before:
            self.before()
        payload = json.loads(user)
        if self.answer is None:
            return json.dumps([{"id": i["id"], "category": None} for i in payload["items"]])
        return self.answer(payload)


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "afm.sqlite")
    yield c
    c.close()


@pytest.fixture
def env(conn):
    acc = services.create_account(conn, "Cuenta")
    imp = services.create_import(conn, account_id=acc.id, filename="a.csv", file_sha256="x")
    return conn, acc, imp


def _add(env, key, concept, cents=-1234, date="2026-03-17"):
    conn, acc, imp = env
    return insert_transaction(conn, NewTransaction(acc.id, imp.id, date, cents, concept, "{}", key))


def _by_item(mapping):
    """Respuesta que asigna por concepto: {concepto: categoría}."""
    def answer(payload):
        return json.dumps([{"id": i["id"], "category": mapping.get(i["concept"])}
                           for i in payload["items"]])
    return answer


def _cat(conn, name):
    return services.get_category_by_name(conn, name).id


def test_prompt_has_no_amounts_dates_or_ids(env):
    conn = env[0]
    _add(env, "1", "COMPRA MERCADONA", cents=-98765, date="2026-03-17")
    _add(env, "2", "NOMINA EMPRESA", cents=123456, date="2026-03-28")
    prov = FakeProvider()
    res = suggest_categories(conn, provider=prov)
    assert res.error is None and res.candidates == 2
    sent = "\n".join(s + u for s, u in prov.calls)
    for forbidden in ("987", "1234", "2026", "03-17", "Cuenta", "a.csv"):
        assert forbidden not in sent
    payload = json.loads(prov.calls[0][1])
    assert {i["type"] for i in payload["items"]} == {"gasto", "ingreso"}
    assert {i["concept"] for i in payload["items"]} == {"COMPRA MERCADONA", "NOMINA EMPRESA"}
    assert all(set(c) == {"name", "nature"} for c in payload["categories"])


def test_archived_categories_not_sent(env):
    conn = env[0]
    _add(env, "1", "X")
    cat = services.get_category_by_name(conn, "Ocio")
    cat.archived = True
    services.update_category(conn, cat)
    prov = FakeProvider()
    suggest_categories(conn, provider=prov)
    names = [c["name"] for c in json.loads(prov.calls[0][1])["categories"]]
    assert "Ocio" not in names and names


def test_repeated_concepts_asked_once(env):
    conn = env[0]
    ids = [_add(env, str(i), c) for i, c in enumerate(
        ["COMPRA MERCADONA", "compra  mercadona", "COMPRA MERCADONA", "OTRO"])]
    prov = FakeProvider(_by_item({"COMPRA MERCADONA": "supermercado"}))
    res = suggest_categories(conn, provider=prov)
    items = json.loads(prov.calls[0][1])["items"]
    assert len(prov.calls) == 1 and len(items) == 2
    assert res == SuggestResult(4, 3, 1, None)
    sup = _cat(conn, "Supermercado")
    got = [get_transaction(conn, i) for i in ids]
    assert [(t.category_id, t.category_source) for t in got] == [
        (sup, "ai"), (sup, "ai"), (sup, "ai"), (None, "none")]


def test_same_concept_income_and_expense_asked_separately(env):
    conn = env[0]
    _add(env, "1", "BIZUM", cents=-500)
    _add(env, "2", "BIZUM", cents=500)
    prov = FakeProvider()
    suggest_categories(conn, provider=prov)
    assert sorted(i["type"] for i in json.loads(prov.calls[0][1])["items"]) == ["gasto", "ingreso"]


@pytest.mark.parametrize("wrap", [
    "Claro, aquí tienes:\n```json\n{}\n```\nEspero que ayude.",
    "Resultado: {} fin.",
    '{{"results": {}}}',
])
def test_json_with_surrounding_text(env, wrap):
    conn = env[0]
    t = _add(env, "1", "CINES YELMO")
    body = json.dumps([{"id": 1, "category": "  ocio ".strip().upper()}])
    prov = FakeProvider(lambda p: wrap.format(body))
    res = suggest_categories(conn, provider=prov)
    assert (res.assigned, res.unmatched, res.error) == (1, 0, None)
    assert get_transaction(conn, t).category_id == _cat(conn, "Ocio")


def test_unknown_or_null_category_is_unmatched(env):
    conn = env[0]
    a = _add(env, "1", "A")
    b = _add(env, "2", "B")
    c = _add(env, "3", "C")
    prov = FakeProvider(_by_item({"A": "Inventada", "B": None, "C": "Ocio"}))
    res = suggest_categories(conn, provider=prov)
    assert (res.candidates, res.assigned, res.unmatched) == (3, 1, 2)
    assert get_transaction(conn, a).category_id is None
    assert get_transaction(conn, b).category_source == "none"
    assert get_transaction(conn, c).category_source == "ai"


def test_accents_and_case_ignored(env):
    conn = env[0]
    services.create_category(conn, "Educación")
    t = _add(env, "1", "COLEGIO")
    prov = FakeProvider(_by_item({"COLEGIO": "EDUCACION"}))
    assert suggest_categories(conn, provider=prov).assigned == 1
    assert get_transaction(conn, t).category_id == _cat(conn, "Educación")


def test_does_not_overwrite_category_set_meanwhile(env):
    conn = env[0]
    a = _add(env, "1", "A")
    b = _add(env, "2", "B")
    sup = _cat(conn, "Supermercado")
    prov = FakeProvider(_by_item({"A": "Ocio", "B": "Ocio"}),
                        before=lambda: update_transaction(conn, a, category_id=sup))
    res = suggest_categories(conn, provider=prov)
    assert res.assigned == 1
    ta, tb = get_transaction(conn, a), get_transaction(conn, b)
    assert (ta.category_id, ta.category_source) == (sup, "manual")
    assert (tb.category_id, tb.category_source) == (_cat(conn, "Ocio"), "ai")


def test_no_transaction_open_during_call(env):
    conn = env[0]
    _add(env, "1", "A")
    seen = []
    prov = FakeProvider(before=lambda: seen.append(conn.in_transaction))
    suggest_categories(conn, provider=prov)
    assert seen == [False]


def test_scope_by_ids_and_import_and_skips_already_categorized(env):
    conn, acc, imp = env
    imp2 = services.create_import(conn, account_id=acc.id, filename="b.csv", file_sha256="y")
    a = _add(env, "1", "A")
    _add(env, "2", "B")
    done = _add(env, "3", "DONE")
    update_transaction(conn, done, category_id=_cat(conn, "Ocio"))
    c = insert_transaction(conn, NewTransaction(acc.id, imp2.id, "2026-03-01", -100, "C", "{}", "4"))
    prov = FakeProvider()
    assert suggest_categories(conn, tx_ids=[a, done], provider=prov).candidates == 1
    assert suggest_categories(conn, tx_ids=[], provider=prov).candidates == 0
    assert suggest_categories(conn, import_id=imp2.id, provider=prov).candidates == 1
    assert suggest_categories(conn, import_id=imp.id, tx_ids=[a, c], provider=prov).candidates == 1
    assert suggest_categories(conn, provider=prov).candidates == 3  # a, b, c


def test_batches_and_error_keeps_previous(env):
    conn = env[0]
    ids = [_add(env, str(i), f"CONCEPTO {i}") for i in range(5)]
    state = {"n": 0}

    def answer(payload):
        state["n"] += 1
        if state["n"] == 2:
            raise AIError("límite")
        return json.dumps([{"id": i["id"], "category": "Ocio"} for i in payload["items"]])

    res = suggest_categories(conn, provider=FakeProvider(answer), batch_size=2)
    assert (res.candidates, res.assigned, res.error) == (5, 2, "límite")
    sources = [get_transaction(conn, i).category_source for i in ids]
    assert sources == ["ai", "ai", "none", "none", "none"]


def test_garbage_answer_is_error(env):
    conn = env[0]
    t = _add(env, "1", "A")
    res = suggest_categories(conn, provider=FakeProvider(lambda p: "no sé"))
    assert res.error and res.assigned == 0
    assert get_transaction(conn, t).category_source == "none"


def test_nothing_to_do_makes_no_call(env):
    prov = FakeProvider()
    assert suggest_categories(env[0], provider=prov) == SuggestResult(0, 0, 0, None)
    assert prov.calls == []


class _Echo:
    name = "echo"

    def __init__(self, reply):
        self.reply = reply

    def complete(self, system, user):
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def test_test_connection():
    test_connection(_Echo("OK"))
    for bad in (_Echo(AIError("no")), _Echo("  ")):
        with pytest.raises(AIError):
            test_connection(bad)


# ------------------------------------------------------------- GitHubModelsProvider
class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _http_error(code, body=b"{}"):
    return urllib.error.HTTPError("https://x", code, "err", {}, io.BytesIO(body))


def _raise(exc):
    def fake(req, timeout=None):
        raise exc
    return fake


@pytest.mark.parametrize("code", [401, 403])
def test_http_auth_errors(monkeypatch, code):
    monkeypatch.setattr(urllib.request, "urlopen", _raise(_http_error(code)))
    with pytest.raises(AIError) as e:
        GitHubModelsProvider("tok", "m").complete("s", "u")
    assert "token" in str(e.value).lower() and "models:read" in str(e.value)


def test_http_429(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", _raise(_http_error(429)))
    with pytest.raises(AIError, match="límite de uso"):
        GitHubModelsProvider("tok", "m").complete("s", "u")


def test_http_other_error_has_code(monkeypatch):
    body = json.dumps({"error": {"message": "modelo desconocido"}}).encode()
    monkeypatch.setattr(urllib.request, "urlopen", _raise(_http_error(400, body)))
    with pytest.raises(AIError, match="400.*modelo desconocido"):
        GitHubModelsProvider("tok", "m").complete("s", "u")


@pytest.mark.parametrize("exc", [
    urllib.error.URLError(OSError("sin red")),
    TimeoutError(),
    ConnectionResetError(),
])
def test_network_errors(monkeypatch, exc):
    monkeypatch.setattr(urllib.request, "urlopen", _raise(exc))
    with pytest.raises(AIError):
        GitHubModelsProvider("tok", "m").complete("s", "u")


def test_ssl_error(monkeypatch):
    import ssl
    monkeypatch.setattr(urllib.request, "urlopen",
                        _raise(urllib.error.URLError(ssl.SSLCertVerificationError("cert"))))
    with pytest.raises(AIError, match="SSL"):
        GitHubModelsProvider("tok", "m").complete("s", "u")


@pytest.mark.parametrize("raw", [b"no es json", b"{}", b'{"choices": []}',
                                 b'{"choices": [{"message": {"content": null}}]}'])
def test_bad_json(monkeypatch, raw):
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _Resp(raw))
    with pytest.raises(AIError, match="formato"):
        GitHubModelsProvider("tok", "m").complete("s", "u")


def test_request_and_response(monkeypatch):
    seen = {}

    def fake(req, timeout=None):
        seen["req"], seen["timeout"] = req, timeout
        return _Resp(json.dumps({"choices": [{"message": {"content": "hola"}}]}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    prov = GitHubModelsProvider(" tok \n", "openai/gpt-4.1-mini", timeout=7)
    assert prov.complete("sis", "usu") == "hola"
    req = seen["req"]
    assert req.full_url == "https://models.github.ai/inference/chat/completions"
    assert req.get_header("Authorization") == "Bearer tok"
    assert req.get_header("X-github-api-version")
    assert req.get_header("Accept") == "application/vnd.github+json"
    assert seen["timeout"] == 7
    body = json.loads(req.data)
    assert body["model"] == "openai/gpt-4.1-mini" and body["temperature"] <= 0.3
    assert [m["role"] for m in body["messages"]] == ["system", "user"]


def test_invalid_token_rejected():
    for bad in ("", "  ", "a\nb"):
        with pytest.raises(AIError):
            GitHubModelsProvider(bad, "m")


# ------------------------------------------------------------------------ config
def test_token_save_load_and_env_fallback(monkeypatch):
    assert config.load_token() is None
    monkeypatch.setenv("GITHUB_TOKEN", " envtok ")
    assert config.load_token() == "envtok"
    config.save_token("  filetok\n")
    assert config.load_token() == "filetok"  # el archivo manda sobre la variable
    assert config.token_path().read_text() == "filetok"
    if sys.platform != "win32":
        assert stat.S_IMODE(config.token_path().stat().st_mode) == 0o600
    config.save_token("otro")
    assert config.load_token() == "otro"
    config.save_token(None)
    assert not config.token_path().exists()
    assert config.load_token() == "envtok"
    monkeypatch.delenv("GITHUB_TOKEN")
    config.save_token(None)  # sin archivo: no falla
    assert config.load_token() is None


def test_token_not_in_database(conn):
    config.save_token("secreto")
    config.set_enabled(conn, True)
    dump = "\n".join(conn.iterdump())
    assert "secreto" not in dump


def test_settings_defaults_and_make_provider(conn, monkeypatch):
    assert config.is_enabled(conn) is False
    assert config.get_provider_name(conn) == "github"
    assert config.get_model(conn) == GitHubModelsProvider.default_model
    assert config.make_provider(conn) is None  # desactivada
    config.set_enabled(conn, True)
    assert config.make_provider(conn) is None  # sin token
    config.save_token("tok")
    prov = config.make_provider(conn)
    assert isinstance(prov, GitHubModelsProvider) and prov.model == config.get_model(conn)
    config.set_model(conn, "otro/modelo")
    assert config.make_provider(conn).model == "otro/modelo"
    config.set_model(conn, "")
    assert config.get_model(conn) == GitHubModelsProvider.default_model
    config.set_provider_name(conn, "desconocido")
    assert config.make_provider(conn) is None
    assert "github" in PROVIDERS


def test_no_real_network_in_tests():
    with pytest.raises(AssertionError):
        urllib.request.urlopen("https://models.github.ai")
