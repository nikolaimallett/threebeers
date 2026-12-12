from fastapi.testclient import TestClient


def test_404_renders_an_html_page(client):
    response = client.get("/drinks/nope")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert "404" in response.text
    assert "Traceback" not in response.text


def test_403_renders_an_html_page(client, existing_user, log_in):
    log_in("tester", "password123")
    response = client.get("/admin")
    assert response.status_code == 403
    assert response.headers["content-type"].startswith("text/html")


def test_unhandled_error_renders_a_friendly_page(app):
    @app.get("/boom")
    def boom():
        raise RuntimeError("boom")

    # raise_server_exceptions=False lets the registered 500 handler answer,
    # the way a real server would.
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/boom")

    assert response.status_code == 500
    assert response.headers["content-type"].startswith("text/html")
    assert "Something went wrong" in response.text
    # No internal detail leaks to the page.
    assert "Traceback" not in response.text
    assert "boom" not in response.text
