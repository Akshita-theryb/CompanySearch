"""Settings screen backend: masking, .env rewriting, validation, live apply, API rules. No network."""

import json

import pytest
from fastapi.testclient import TestClient

import api
from src import settings
from src.config import Config
from src.CompanySearchAgent import agent
from src.CompanySearchAgent.Tools import web_search

SERPER_KEY = "serper-secret-key-1234"
TAVILY_KEY = "tvly-secret-key-9876"
ENV_TEXT = f"""# Ollama
OLLAMA_URL=http://localhost:11434
OLLAMA_MODEL=old-model

# Search provider: serper or tavily
SEARCH_PROVIDER=serper
SERPER_API_KEY={SERPER_KEY}
TAVILY_API_KEY={TAVILY_KEY}
LOG_LEVEL=INFO
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A temporary .env, loaded into the environment and Config; everything restored afterwards."""
    path = tmp_path / ".env"
    path.write_text(ENV_TEXT, encoding="utf-8")
    monkeypatch.setattr(settings, "ENV_FILE", path)
    for key in settings.FIELDS:
        monkeypatch.delenv(key, raising=False)
    for line in ENV_TEXT.splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            monkeypatch.setenv(k, v)
    saved = {k: v for k, v in vars(Config).items() if k.isupper()}
    Config.load()
    yield path
    for k, v in saved.items():
        setattr(Config, k, v)


def test_keys_are_never_sent_in_full(env):
    body = json.dumps(settings.get_settings())
    assert SERPER_KEY not in body and TAVILY_KEY not in body
    fields = {f["key"]: f for g in settings.get_settings()["groups"] for f in g["fields"]}
    assert fields["SERPER_API_KEY"] == {**fields["SERPER_API_KEY"], "is_set": True, "hint": "••••1234"}
    assert "value" not in fields["SERPER_API_KEY"]
    assert fields["OLLAMA_MODEL"]["value"] == "old-model"


def test_save_rewrites_only_changed_lines_and_applies_now(env):
    assert settings.save_settings({"OLLAMA_MODEL": "new-model", "MAX_CYCLES": "5", "SERPER_API_KEY": ""}) == {}
    text = env.read_text(encoding="utf-8")
    assert "OLLAMA_MODEL=new-model" in text and "old-model" not in text
    assert "# Search provider: serper or tavily" in text and "LOG_LEVEL=INFO" in text  # rest untouched
    assert f"SERPER_API_KEY={SERPER_KEY}" in text  # empty key = keep
    assert text.rstrip().endswith("MAX_CYCLES=5")  # missing key appended
    assert Config.OLLAMA_MODEL == "new-model" and Config.MAX_CYCLES == 5


def test_empty_value_means_default(env):
    assert settings.save_settings({"MAX_CYCLES": "7"}) == {}
    assert settings.save_settings({"MAX_CYCLES": ""}) == {}
    assert "MAX_CYCLES=\n" in env.read_text(encoding="utf-8")
    assert Config.MAX_CYCLES == 3


def test_values_that_need_quotes_survive(env):
    assert settings.save_settings({"OLLAMA_MODEL": 'my model #2 "q"'}) == {}
    from dotenv import dotenv_values
    assert dotenv_values(env)["OLLAMA_MODEL"] == 'my model #2 "q"'


@pytest.mark.parametrize("changes, field", [
    ({"MAX_TOOL_ROUNDS": "0"}, "MAX_TOOL_ROUNDS"),
    ({"MAX_CYCLES": "abc"}, "MAX_CYCLES"),
    ({"SEARCH_PROVIDER": "bing"}, "SEARCH_PROVIDER"),
    ({"SERPER_COUNTRY": "india"}, "SERPER_COUNTRY"),
    ({"OLLAMA_URL": "localhost:11434"}, "OLLAMA_URL"),
    ({"OLLAMA_MODEL": "a\nEVIL=1"}, "OLLAMA_MODEL"),
    ({"SOMETHING_ELSE": "x"}, "SOMETHING_ELSE"),
])
def test_invalid_values_are_refused_and_nothing_is_written(env, changes, field):
    errors = settings.save_settings(changes)
    assert field in errors
    assert env.read_text(encoding="utf-8") == ENV_TEXT


def test_provider_needs_its_key(env, monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY")
    assert "TAVILY_API_KEY" in settings.save_settings({"SEARCH_PROVIDER": "tavily"})
    assert settings.save_settings({"SEARCH_PROVIDER": "tavily", "TAVILY_API_KEY": "tvly-new-key"}) == {}


def test_provider_switch_changes_the_next_runs_tools(env):
    assert "country" in web_search.web_search_tool()["function"]["parameters"]["properties"]
    assert settings.save_settings({"SEARCH_PROVIDER": "tavily"}) == {}
    assert web_search.provider() == "tavily"
    schema = agent.tool_schemas()[0]["function"]["parameters"]["properties"]
    assert "country" not in schema and schema["topic"]["enum"] == ["general", "news", "finance"]


class FakeManager:
    def __init__(self, active=None):
        self.active = active

    def active_run_id(self):
        return self.active

    def close(self):
        pass


def test_api_refuses_to_save_during_a_search(env):
    with TestClient(api.create_app(FakeManager(active="run-1"))) as client:
        r = client.put("/api/settings", json={"OLLAMA_MODEL": "x"})
        assert r.status_code == 409
    assert env.read_text(encoding="utf-8") == ENV_TEXT


def test_api_save_and_errors(env):
    with TestClient(api.create_app(FakeManager())) as client:
        assert SERPER_KEY not in client.get("/api/settings").text
        r = client.put("/api/settings", json={"MAX_TOOL_ROUNDS": "-1"})
        assert r.status_code == 422 and "MAX_TOOL_ROUNDS" in r.json()["errors"]
        r = client.put("/api/settings", json={"MAX_TOOL_ROUNDS": "150"})
        assert r.status_code == 200 and SERPER_KEY not in r.text
        assert client.get("/api/form").json()["max_rounds"] == 150
