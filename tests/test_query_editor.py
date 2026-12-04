"""The "Run or edit the query" link opens the editor admins choose, by default the MatGUI page served here."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from sparql_llm.agent import main
from sparql_llm.config import Settings, query_editor_url_error
from sparql_llm.project import reload_projects

ADMIN = SimpleNamespace(id=1, email="admin@example.org", is_superuser=True, is_curator=False, is_active=True)
USER = SimpleNamespace(id=2, email="user@example.org", is_superuser=False, is_curator=False, is_active=True)
KEY = "query_editor_url"
SWISS = {"id": "swiss", "label": "Swiss Elites", "endpoint_url": "https://s.example/sparql", "method": "GET"}
POSTED = {"id": "posted", "label": "Posted", "endpoint_url": "https://p.example/sparql", "method": "POST"}
DRAFT = {"id": "draft", "label": "Draft", "endpoint_url": "https://d.example/sparql"}


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    main.app.dependency_overrides.clear()


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(main.settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(main.settings, KEY, "/matgui/")
    monkeypatch.delenv(KEY.upper(), raising=False)
    main.app.dependency_overrides[main.current_active_user] = lambda: ADMIN
    return TestClient(main.app)


def test_the_default_is_the_page_served_here():
    assert Settings.model_fields[KEY].default == "/matgui/"


@pytest.mark.parametrize(
    "url", ["/matgui/", "/editor?theme=dark", "https://matgui.example.org/", "http://localhost:8080/"]
)
def test_a_path_or_web_address_is_accepted(url: str):
    assert query_editor_url_error(url) == ""


@pytest.mark.parametrize(
    "url",
    ["", "javascript:alert(1)", "//evil.example/", "matgui/", "ftp://x.example/", "https://", "/a b", "/" + "x" * 2001],
)
def test_anything_else_is_refused(url: str):
    assert query_editor_url_error(url)


def test_admin_saves_the_editor_url(client, tmp_path: Path):
    response = client.post("/admin/settings", json={KEY: "  https://matgui.example.org/  "})

    assert response.status_code == 200
    assert response.json()[KEY] == "https://matgui.example.org/"
    assert (
        json.loads((tmp_path / "settings.runtime.json").read_text(encoding="utf-8"))[KEY]
        == "https://matgui.example.org/"
    )
    assert main.settings.query_editor_url == "https://matgui.example.org/"
    assert client.get("/admin/settings").json()[KEY] == "https://matgui.example.org/"


def test_a_refused_url_is_not_saved(client, tmp_path: Path):
    response = client.post("/admin/settings", json={KEY: "javascript:alert(1)"})

    assert response.status_code == 422
    assert main.settings.query_editor_url == "/matgui/"
    assert not (tmp_path / "settings.runtime.json").exists()


def test_one_bad_value_saves_neither(client, tmp_path: Path):
    response = client.post("/admin/settings", json={KEY: "https://ok.example/", "default_number_of_retrieved_docs": 0})

    assert response.status_code == 422
    assert main.settings.query_editor_url == "/matgui/"
    assert not (tmp_path / "settings.runtime.json").exists()


def test_env_pins_the_editor_url(client, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(KEY.upper(), "https://pinned.example/")

    response = client.post("/admin/settings", json={KEY: "https://saved.example/"})

    assert response.json()["pinned"][KEY] is True
    assert main.settings.query_editor_url == "/matgui/"


def test_plain_users_cannot_change_it(client):
    main.app.dependency_overrides[main.current_active_user] = lambda: USER

    assert client.post("/admin/settings", json={KEY: "https://x.example/"}).status_code == 403
    assert main.settings.query_editor_url == "/matgui/"


@pytest.fixture
def datasets(use_projects, tmp_path: Path):
    """swiss and posted published, draft not."""
    use_projects(SWISS, POSTED, DRAFT)
    (tmp_path / "datasets.json").write_text(
        json.dumps([{"id": d["id"], "published": d is not DRAFT} for d in (SWISS, POSTED, DRAFT)]), encoding="utf-8"
    )
    reload_projects()


def _endpoints(page: str) -> list[dict]:
    marker = '<script id="matgui-endpoints" type="application/json">'
    return json.loads(page.split(marker, 1)[1].split("</script>", 1)[0])


def test_matgui_page_offers_the_published_datasets_with_their_method(datasets):
    response = TestClient(main.app).get("/matgui/")

    assert response.status_code == 200
    assert _endpoints(response.text) == [
        {"label": "Swiss Elites", "endpoint": "https://s.example/sparql", "method": "GET"},
        {"label": "Posted", "endpoint": "https://p.example/sparql", "method": "POST"},
    ]


def test_matgui_page_and_its_script_need_no_login(datasets):
    client = TestClient(main.app)

    assert client.get("/matgui/", follow_redirects=False).status_code == 200
    script = client.get("/matgui/static/main.js")
    assert script.status_code == 200
    assert "populateFromUrl" in script.text
    assert client.get("/matgui/static/main.css").status_code == 200


def test_matgui_page_pins_the_matgui_version(datasets):
    page = TestClient(main.app).get("/matgui/").text

    assert "@matdata/yasgui@6.15.0/build/yasgui.min.js" in page
    assert "shorter.matdata.eu" not in TestClient(main.app).get("/matgui/static/main.js").text


def test_chat_page_passes_the_editor_url_to_the_widget(datasets, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(main.settings, KEY, "https://matgui.example.org/")
    main.app.dependency_overrides[main.current_active_user] = lambda: ADMIN

    page = TestClient(main.app).get("/").text

    assert 'editor-url="https://matgui.example.org/"' in page
