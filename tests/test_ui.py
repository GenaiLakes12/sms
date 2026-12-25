def test_root_redirects_to_the_page(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code in (302, 307)
    assert response.headers["location"] == "/ui/"


def test_page_and_assets_are_served_without_api_key(client):
    del client.headers["X-API-Key"]
    page = client.get("/ui/")
    assert page.status_code == 200
    assert "Send a message" in page.text
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["x-content-type-options"] == "nosniff"
    for asset in ("/ui/app.js", "/ui/style.css"):
        assert client.get(asset).status_code == 200


def test_favicon_is_served(client):
    redirect = client.get("/favicon.ico", follow_redirects=False)
    assert redirect.status_code in (302, 307)
    assert redirect.headers["location"] == "/ui/favicon.svg"
    icon = client.get("/ui/favicon.svg")
    assert icon.status_code == 200
    assert icon.headers["content-type"].startswith("image/svg+xml")


def test_page_security_headers_do_not_affect_the_api(client):
    assert "content-security-policy" not in client.get("/health").headers
