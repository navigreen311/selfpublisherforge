"""P-19 — unauthenticated review widget surface.

An empty router, already mounted by ``main.py`` at ``/api/v1/public/reviews`` with tag
``reviews-public``. It exists so that building P-19 does not require editing
``main.py``: every package that adds a route to a shared file collides with
every other package that does the same, and on a run this size that is a
guaranteed merge conflict on a file nobody owns.

Add routes here. Do not add an ``include_router`` call anywhere else — the
registration block in ``main.py`` is frozen and guarded by
``tests/unit/test_main_router_registration_is_frozen.py``.

A router with no routes contributes nothing to the OpenAPI schema, so leaving
this unbuilt is harmless.
"""

from fastapi import APIRouter

router = APIRouter()
