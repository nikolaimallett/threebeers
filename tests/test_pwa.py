"""PWA shell: the manifest and installability meta (design.md §8) and the
service worker (design.md §6)."""

import json
import re
from pathlib import Path


def test_manifest_route(client):
    response = client.get("/manifest.webmanifest")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/manifest+json")
    manifest = json.loads(response.text)
    assert manifest["name"] == "threebeers"
    assert manifest["start_url"] == "/"
    assert manifest["scope"] == "/"
    assert manifest["display"] == "standalone"
    assert manifest["theme_color"]
    sizes = {icon["sizes"] for icon in manifest["icons"]}
    assert {"192x192", "512x512"} <= sizes
    assert any("maskable" in icon.get("purpose", "") for icon in manifest["icons"])


def test_manifest_icons_resolve_and_are_pngs(client):
    manifest = json.loads(client.get("/manifest.webmanifest").text)
    for icon in manifest["icons"]:
        response = client.get(icon["src"])
        assert response.status_code == 200
        assert response.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_pages_wire_the_manifest(client):
    html = client.get("/login").text
    assert '<link rel="manifest" href="/manifest.webmanifest">' in html
    assert '<meta name="theme-color"' in html
    assert '<link rel="apple-touch-icon"' in html


def test_service_worker_route(client):
    response = client.get("/sw.js")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/javascript")
    # An updated sw.js is how shell updates land: the browser must never
    # serve a stale copy from its own cache.
    assert response.headers["cache-control"] == "no-cache"


def test_precached_urls_resolve(client):
    """A precache entry that 404s fails the SW install atomically
    (cache.addAll), so the list is checked against the running app."""
    sw = client.get("/sw.js").text
    block = sw.split("const PRECACHE = [", 1)[1].split("];", 1)[0]
    urls = re.findall(r'"(/[^"]+)"', block)
    assert "/manifest.webmanifest" in urls
    assert "/static/offline.html" in urls
    # The offline stack (design.md §6): the catalog, its worker, the outbox,
    # and the vendored SQLite-WASM build must be on hand when the connection
    # drops. The worker and the nested OPFS proxy worker are listed at the
    # exact URLs they are fetched at — cache keys carry the query string.
    for url in (
        "/static/js/offline/idb.js",
        "/static/js/offline/catalog.js",
        "/static/js/offline/catalog.worker.js?sqlite3.dir=/static/vendor/sqlite/",
        "/static/js/offline/offline_sync.js",
        "/static/js/offline/outbox.js",
        "/static/vendor/sqlite/sqlite3.js",
        "/static/vendor/sqlite/sqlite3.wasm",
        "/static/vendor/sqlite/sqlite3-opfs-async-proxy.js?vfs=opfs",
    ):
        assert url in urls, url
    for url in urls:
        assert client.get(url).status_code == 200


def test_every_page_script_is_precached(client):
    """A page script missing from the precache is a shell gap: it loads online
    and fails offline (design.md §6). Every static script a template
    references must be in the precache list."""
    templates_dir = Path(__file__).resolve().parent.parent / "app" / "templates"
    sw = client.get("/sw.js").text
    block = sw.split("const PRECACHE = [", 1)[1].split("];", 1)[0]
    urls = set(re.findall(r'"(/[^"]+)"', block))
    for template in sorted(templates_dir.rglob("*.html")):
        for src in re.findall(r'<script src="(/static/[^"]+)"', template.read_text()):
            assert src in urls, f"{template.name} references {src}, which is not precached"


def test_precache_holds_the_url_the_worker_is_spawned_at(client):
    """The precache must hold the exact URL catalog.js spawns its worker at:
    a cache miss on that URL means no offline catalog, silently. The worker
    is spawned with ?sqlite3.dir= (the build's mechanism for locating the
    nested OPFS proxy worker), so the query is part of the URL."""
    sw = client.get("/sw.js").text
    block = sw.split("const PRECACHE = [", 1)[1].split("];", 1)[0]
    urls = re.findall(r'"(/[^"]+)"', block)
    catalog_js = client.get("/static/js/offline/catalog.js").text
    spawned = re.search(r'var WORKER_URL =\s*"([^"]+)"', catalog_js)
    assert spawned, "catalog.js no longer names its worker URL"
    assert spawned.group(1) in urls


def test_offline_page(client):
    response = client.get("/static/offline.html")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")


def test_pages_load_the_pwa_glue(client):
    html = client.get("/login").text
    assert '<script src="/static/js/pwa.js" defer></script>' in html


def test_pages_carry_the_offline_banner(client):
    """The connection-state bar lives in the shell (design.md §6): pwa.js shows
    it only while the device is offline, so every page carries it hidden."""
    html = client.get("/login").text
    assert (
        '<div class="offline-banner" id="offline-banner" role="status" hidden>' in html
    )


def test_pages_load_the_offline_glue(signed_up_client):
    """The offline outbox glue loads where offline check-ins and deletes
    happen (design.md §6): the timeline shows the queued/stuck surface, the
    check-in form queues offline submissions. The sync core and the form
    wiring are two files; both must load."""
    for path in ("/", "/checkins/new"):
        html = signed_up_client.get(path).text
        assert '<script src="/static/js/offline/idb.js" defer></script>' in html, path
        assert (
            '<script src="/static/js/offline/offline_sync.js" defer></script>' in html
        ), path
        assert (
            '<script src="/static/js/offline/offline_forms.js" defer></script>' in html
        ), path


def test_checkin_and_creation_forms_load_the_offline_stack(signed_up_client):
    """The local catalog and the offline modules load where offline creation
    and local search happen (design.md §6): the check-in form (local-first
    picker) and the drink/producer creation forms (offline creation). The
    SQLite engine is deliberately NOT among them — it runs in the catalog
    worker, which importScripts its own copy; the main thread loading it was
    440K of dead weight on every one of these forms."""
    for path in ("/checkins/new", "/drinks/new", "/producers/new"):
        html = signed_up_client.get(path).text
        assert '<script src="/static/js/offline/catalog.js" defer></script>' in html, path
        assert '<script src="/static/js/offline/offline_sync.js" defer></script>' in html, path
        assert '<script src="/static/js/offline/offline_forms.js" defer></script>' in html, path
        assert '<script src="/static/vendor/sqlite/sqlite3.js" defer></script>' not in html, path


def test_offline_glue_scripts_resolve(client):
    """Every offline module the pages reference must actually be served — a
    missing one breaks the offline features silently."""
    for path in (
        "/static/js/offline/idb.js",
        "/static/js/offline/catalog.js",
        "/static/js/offline/catalog.worker.js",
        "/static/js/offline/offline_sync.js",
        "/static/js/offline/offline_forms.js",
        "/static/js/offline/outbox.js",
    ):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers["content-type"].startswith("text/javascript"), path


def test_responses_are_cross_origin_isolated(client):
    """SQLite-WASM's OPFS VFS blocks on Atomics.wait(), which a browser only
    allows on a cross-origin-isolated page (design.md §2/§6). Every response
    carries COOP/COEP so the offline catalog can use OPFS; every resource the
    app loads is same-origin, so require-corp blocks nothing."""
    for path in ("/login", "/static/css/app.css", "/manifest.webmanifest"):
        response = client.get(path)
        assert response.headers["cross-origin-opener-policy"] == "same-origin", path
        assert response.headers["cross-origin-embedder-policy"] == "require-corp", path
