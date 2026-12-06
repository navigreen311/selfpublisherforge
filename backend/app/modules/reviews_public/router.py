"""P-19 -- unauthenticated review widget surface (built by P-07).

Mounted by ``main.py`` at ``/api/v1/public/reviews`` (tag ``reviews-public``).
Do not add an ``include_router`` call anywhere else -- the registration block
in ``main.py`` is frozen and guarded by
``tests/unit/test_main_router_registration_is_frozen.py``.

Security boundary
-----------------
* **No authentication, no org scoping.** The only capability is the widget's
  random ``public_token``. Unknown, malformed or disabled tokens are 404.
* **Rate limited by client IP**: ``core/rate_limit.py`` keys every request
  under this prefix by IP at ``PUBLIC_WIDGET_RATE_LIMIT`` (P-00), even when a
  bearer token is present.
* **Opt-in, sanitised output** (see ``service.load_public_widget``): only
  reviews the author published to the widget, only display fields.
* **XSS**: the snippet builds DOM nodes and assigns ``textContent``; it never
  writes HTML. The data is embedded as JSON with ``<``, ``>``, ``&``, U+2028
  and U+2029 escaped, so no review text can close a script context either.
* **Embedding**: ``Access-Control-Allow-Origin: *`` (no credentials are ever
  read here), short public caching.

The author-side endpoints that create and configure widgets are
authenticated and live in the review_intelligence router
(``/api/v1/reviews/widgets``), outside this prefix.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.modules.reviews_public.service import load_public_widget

router = APIRouter()

CACHE_SECONDS = 300
_PUBLIC_HEADERS = {
    "Cache-Control": f"public, max-age={CACHE_SECONDS}",
    "Access-Control-Allow-Origin": "*",
}


def js_json(data: Any) -> str:
    """Serialise *data* as JSON that is safe inside a script (and HTML)."""
    text = json.dumps(data, ensure_ascii=True, separators=(",", ":"))
    # ensure_ascii already escapes U+2028/U+2029; these three stop any
    # "</script>", "<!--" or entity trick if the output is ever inlined.
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


_WIDGET_JS = """/* SelfPublisherForge review widget */
(function () {
  "use strict";
  var DATA = __DATA__;
  var script = document.currentScript;
  function el(tag, style, text) {
    var node = document.createElement(tag);
    if (style) node.setAttribute("style", style);
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }
  function stars(rating) {
    var full = Math.max(0, Math.min(5, Math.round(Number(rating) || 0)));
    var s = "";
    for (var i = 0; i < 5; i++) s += i < full ? "\\u2605" : "\\u2606";
    return s;
  }
  var root = el("div", "font-family:system-ui,sans-serif;max-width:640px;border:1px solid #e5e7eb;" +
    "border-radius:8px;padding:16px;color:#111827;background:#fff;");
  root.setAttribute("data-spf-review-widget", "");
  root.appendChild(el("div", "font-size:18px;font-weight:600;", DATA.title));
  if (DATA.book_title) root.appendChild(el("div", "font-size:14px;color:#6b7280;", DATA.book_title));
  if (DATA.average_rating !== null) {
    root.appendChild(el("div", "margin:8px 0;color:#f59e0b;font-size:16px;",
      stars(DATA.average_rating) + " " + DATA.average_rating + " (" + DATA.review_count + ")"));
  }
  for (var i = 0; i < DATA.reviews.length; i++) {
    var r = DATA.reviews[i];
    var item = el("div", "border-top:1px solid #f3f4f6;padding:12px 0;");
    item.appendChild(el("div", "color:#f59e0b;", stars(r.rating)));
    if (r.title) item.appendChild(el("div", "font-weight:600;margin-top:4px;", r.title));
    if (r.body) item.appendChild(el("p", "margin:4px 0;white-space:pre-line;", r.body));
    var meta = [];
    if (r.reviewer_name) meta.push(r.reviewer_name);
    if (r.date) meta.push(r.date);
    if (r.verified_purchase) meta.push("Verified purchase");
    if (meta.length) item.appendChild(el("div", "font-size:12px;color:#6b7280;", meta.join(" \\u00b7 ")));
    root.appendChild(item);
  }
  if (script && script.parentNode) {
    script.parentNode.insertBefore(root, script.nextSibling);
  } else if (document.body) {
    document.body.appendChild(root);
  }
})();
"""


def render_widget_js(data: dict[str, Any]) -> str:
    return _WIDGET_JS.replace("__DATA__", js_json(data), 1)


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Widget not found")


@router.get(
    "/widgets/{token}.js",
    summary="Review widget script",
    description="Embeddable script that renders the published reviews of one book. Public; rate limited by IP.",
    response_class=Response,
)
async def widget_script(token: str, db: AsyncSession = Depends(get_db)) -> Response:
    widget = await load_public_widget(db, token)
    if widget is None:
        raise _not_found()
    return Response(
        content=render_widget_js(widget.as_dict()),
        media_type="application/javascript; charset=utf-8",
        headers=_PUBLIC_HEADERS,
    )


@router.get(
    "/widgets/{token}",
    summary="Review widget data",
    description="The published reviews of one book as JSON. Public; rate limited by IP.",
)
async def widget_data(token: str, db: AsyncSession = Depends(get_db)) -> JSONResponse:
    widget = await load_public_widget(db, token)
    if widget is None:
        raise _not_found()
    return JSONResponse(content=widget.as_dict(), headers=_PUBLIC_HEADERS)
