"""main.ROUTES is the only place routes are registered: every route defined in a
module under app/routers must appear in it exactly once, and every entry in it
must name a route its router defines."""

import importlib
import pkgutil

from fastapi import APIRouter
from fastapi.routing import APIRoute

import app.main as api
import app.routers


def _router_routes():
    """(router, method, path) for every APIRoute of every APIRouter in app/routers."""
    found = []
    for info in pkgutil.iter_modules(app.routers.__path__):
        module = importlib.import_module(f"app.routers.{info.name}")
        for router in {id(v): v for v in vars(module).values() if isinstance(v, APIRouter)}.values():
            for route in router.routes:
                if isinstance(route, APIRoute):
                    for method in route.methods:
                        found.append((router, method, route.path))
    return found


def _key(entry):
    router, method, path = entry
    return (id(router), method, path)


def test_every_router_route_is_registered_exactly_once():
    registered = [_key(entry) for entry in api.ROUTES]
    routes = _router_routes()
    assert routes
    for entry in routes:
        assert registered.count(_key(entry)) == 1, f"{entry[1]} {entry[2]} appears {registered.count(_key(entry))} times in ROUTES"


def test_every_routes_entry_matches_a_router_route():
    defined = {_key(entry) for entry in _router_routes()}
    for entry in api.ROUTES:
        assert _key(entry) in defined, f"ROUTES has {entry[1]} {entry[2]}, which its router does not define"
