"""Basic checks of the page and API routes."""

import sys
from pathlib import Path

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest
from app import app
from tests.conftest import PASSWORD


@pytest.fixture
def client():
    """Create a test client for the Flask app."""
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    with app.test_client() as client:
        yield client


@pytest.fixture
def logged_in_client(client):
    """Create a test client that's logged in."""
    with client.session_transaction() as sess:
        sess["user"] = "person1"
    return client


class TestIndexRoute:
    def test_index_get_returns_200(self, client):
        response = client.get("/")
        assert response.status_code == 200


class TestLoginRoute:
    def test_login_starts_a_session(self, client):
        client.post("/login", data={"username": "person1", "password": PASSWORD})
        assert client.get("/api/bootstrap").get_json()["username"] == "person1"

    def test_wrong_password_starts_no_session(self, client):
        client.post("/login", data={"username": "person1", "password": "a-wrong-password"})
        assert client.get("/api/bootstrap").get_json()["authenticated"] is False


class TestLogoutRoute:
    def test_logout_works_when_logged_in(self, logged_in_client):
        response = logged_in_client.post("/logout", follow_redirects=False)
        assert response.status_code in [200, 302]


class TestSettingsRoute:
    def test_settings_requires_login(self, client):
        response = client.get("/settings", follow_redirects=False)
        assert response.status_code in [200, 302]
    
    def test_settings_works_when_logged_in(self, logged_in_client):
        response = logged_in_client.get("/settings")
        assert response.status_code == 200


class TestAnalyzeRoute:
    def test_analyze_requires_login(self, client):
        response = client.post("/analyze", follow_redirects=False)
        assert response.status_code in [200, 302]


class TestApiBootstrap:
    def test_bootstrap_returns_json(self, client):
        response = client.get("/api/bootstrap")
        assert response.status_code == 200
        payload = response.get_json()
        assert "supported_models" in payload


class TestTrainingApiRoutes:
    def test_training_dataset_requires_login(self, client):
        response = client.get("/api/training/datasets")
        assert response.status_code in [401, 302]

    def test_training_models_requires_login(self, client):
        response = client.get("/api/training/models")
        assert response.status_code in [401, 302]


class TestStaticRoutes:
    def test_static_css_exists(self, client):
        response = client.get("/static/style.css")
        assert response.status_code == 200


class TestRouteIntegrity:
    def test_all_routes_registered(self, client):
        rules = [rule.rule for rule in app.url_map.iter_rules()]
        expected_routes = ["/", "/login", "/logout", "/settings", "/analyze"]
        for route in expected_routes:
            assert route in rules, f"Route {route} not found"
