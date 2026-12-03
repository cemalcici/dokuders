"""Girişsiz ziyaretçinin ulaşabildiği rotaları uygulamanın rota listesinden sınar."""

import re

import httpx
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from test_repo import conn as conn
from test_repo import curriculum as curriculum
from test_repo import make_course, make_lesson
from test_repo import test_schema as test_schema

from dokuders.api import showcase
from dokuders.api.main import create_api
from dokuders.db import repo

# Buraya eklenen rota internete açılır. Kişisel veri döndürmemeli ve model çağırmamalı.
PUBLIC = {
    ("GET", "/health"), ("GET", "/llms"), ("GET", "/sources"),
    ("GET", "/showcase"), ("GET", "/showcase/{course_id}"), ("GET", "/showcase/{course_id}/lessons/{lesson_id}"),
}


def block_outbound(monkeypatch):
    """Model, embedding ve MCP istemcilerinin ortak HTTP katmanını kapatır, denemeleri kaydeder."""
    calls = []

    def refuse(transport, request):
        """Ağa çıkmadan çağrıyı kaydedip durdurur."""
        calls.append(str(request.url))
        raise httpx.ConnectError("Testte dış ağ kapalı.")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse)
    return calls


def test_every_route_outside_public_list_requires_owner(owner_key, monkeypatch):
    """Listede olmayan her rota girişsiz 401 verir, yeni eklenen rota da kendiliğinden sınanır."""
    calls = block_outbound(monkeypatch)
    # Canlıdaki gibi API belgeleri kapalı olsun.
    monkeypatch.setenv("DOKUDERS_SECURE_COOKIE", "1")
    api = create_api()
    routes = {(method, route.path) for route in iter_route_contexts(api.routes) for method in route.methods}
    assert PUBLIC < routes
    client = TestClient(api)
    opened = {
        (method, path) for method, path in routes - PUBLIC
        if client.request(method, re.sub(r"{\w+}", "1", path)).status_code != 401
    }
    assert not opened and not calls


def test_public_routes_work_without_outbound_calls(conn, curriculum, monkeypatch):
    """Açık rotalar gerçek vitrin verisiyle yanıt verir ve dış servise istek göndermez."""
    owner = repo.get_owner_id(conn)
    course = make_course(conn, owner, curriculum)
    lesson = make_lesson(conn, owner, course)
    repo.set_showcase(conn, owner, course, True)
    conn.commit()
    monkeypatch.setattr(showcase, "_public_cache", {})
    calls = block_outbound(monkeypatch)
    client = TestClient(create_api())
    for method, path in PUBLIC:
        url = path.format(course_id=course, lesson_id=lesson)
        assert client.request(method, url).status_code == 200, url
    assert not calls
