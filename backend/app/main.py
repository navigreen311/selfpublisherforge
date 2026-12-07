import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.requests import HTTPConnection

from app.config import get_settings
from app.core import tier_guard
from app.core.error_handler import register_error_handlers
from app.core.logging import setup_logging
from app.core.middleware import (
    CorrelationIDMiddleware,
    RequestLoggingMiddleware,
    RequestTimingMiddleware,
    SecurityHeadersMiddleware,
    build_security_headers,
)
from app.core.observability import register_observability
from app.core.openapi import custom_openapi_schema
from app.core.rate_limit import RateLimitMiddleware, RuleSet
from app.core.tenant import TenantContextMiddleware
from app.database import init_db

logger = logging.getLogger(__name__)

settings = get_settings()


def _log_startup_config_warnings() -> None:
    """Log warnings/info about service configuration at startup."""
    s = get_settings()

    # --- Critical service credentials still using placeholders ---
    if s.AWS_ACCESS_KEY_ID == "YOUR_AWS_ACCESS_KEY_HERE" or s.AWS_SECRET_ACCESS_KEY == "YOUR_AWS_SECRET_KEY_HERE":  # noqa: S105  # not a secret: placeholder sentinel or OAuth endpoint URL
        logger.warning("S3/AWS credentials are still using placeholder values — file storage will not work")

    if s.STRIPE_SECRET_KEY == "YOUR_STRIPE_SECRET_KEY_HERE":  # noqa: S105  # not a secret: placeholder sentinel or OAuth endpoint URL
        logger.warning("Stripe secret key is a placeholder — billing will not work")

    if s.STRIPE_WEBHOOK_SECRET == "YOUR_STRIPE_WEBHOOK_SECRET_HERE":  # noqa: S105  # not a secret: placeholder sentinel or OAuth endpoint URL
        logger.warning("Stripe webhook secret is a placeholder — webhook verification will fail")

    # --- Email provider ---
    sendgrid_configured = s.SENDGRID_API_KEY != "YOUR_SENDGRID_API_KEY_HERE"
    smtp_configured = bool(s.SMTP_HOST and s.SMTP_USER)
    if not sendgrid_configured and not smtp_configured:
        logger.warning(
            "No email provider configured (neither SendGrid nor SMTP) — " "transactional emails will not be sent"
        )
    elif sendgrid_configured:
        logger.info("Email provider: SendGrid")
    else:
        logger.info("Email provider: SMTP (%s)", s.SMTP_HOST)

    # --- Rate limiting behind a load balancer ---
    if s.ENVIRONMENT == "production" and s.rate_limit_enabled and s.RATE_LIMIT_TRUSTED_PROXY_HOPS == 0:
        logger.warning(
            "RATE_LIMIT_TRUSTED_PROXY_HOPS=0: anonymous callers are keyed by the socket peer. "
            "Behind a load balancer that is the balancer, so they all share one bucket "
            "(login: 5 per 5 minutes for everyone). Set it to the number of proxies (ALB = 1)."
        )

    # --- Optional integrations: configured vs not ---
    integrations = {
        "Google OAuth": bool(s.GOOGLE_CLIENT_ID and s.GOOGLE_CLIENT_SECRET),
        "GitHub OAuth": bool(s.GITHUB_CLIENT_ID and s.GITHUB_CLIENT_SECRET),
        "Stripe billing tiers": all(
            [
                s.STRIPE_PRICE_STARTER,
                s.STRIPE_PRICE_PRO,
                s.STRIPE_PRICE_BUSINESS,
                s.STRIPE_PRICE_ENTERPRISE,
            ]
        ),
        "Amazon Ads": bool(s.AMAZON_ADS_CLIENT_ID and s.AMAZON_ADS_CLIENT_SECRET),
        "Anthropic LLM": s.ANTHROPIC_API_KEY != "YOUR_ANTHROPIC_API_KEY_HERE",
        "OpenAI LLM": s.OPENAI_API_KEY != "YOUR_OPENAI_API_KEY_HERE",
    }

    configured = [name for name, ready in integrations.items() if ready]
    not_configured = [name for name, ready in integrations.items() if not ready]

    if configured:
        logger.info("Integrations configured: %s", ", ".join(configured))
    if not_configured:
        logger.info("Integrations NOT configured: %s", ", ".join(not_configured))


async def _tier_enforcement(connection: HTTPConnection) -> None:
    """App-wide dependency: every route passes through tier_guard.enforce.

    A no-op until P-19 fills ``tier_guard.enforce``; mounted now so that
    plan-limit enforcement never needs another edit to this file. Declared
    on ``HTTPConnection`` so it also resolves for WebSocket routes.
    """
    await tier_guard.enforce(connection)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Structured JSON logging for the running server. Not under pytest:
    # setup_logging replaces the root handlers, which would remove caplog's.
    if settings.ENVIRONMENT != "test":
        setup_logging()
    await init_db()
    _log_startup_config_warnings()
    yield
    # Shut down the WebSocket connection manager (cancels background tasks, closes Redis).
    from app.modules.realtime.router import manager as ws_manager

    await ws_manager.shutdown()


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.APP_NAME,
        description="AI-powered self-publishing platform API for market research, writing, production, and growth.",
        version=settings.APP_VERSION,
        docs_url=f"{settings.API_V1_PREFIX}/docs",
        redoc_url=f"{settings.API_V1_PREFIX}/redoc",
        openapi_url=f"{settings.API_V1_PREFIX}/openapi.json",
        lifespan=lifespan,
        dependencies=[Depends(_tier_enforcement)],
    )

    # ------------------------------------------------------------------
    # Middleware. Starlette runs the LAST one added OUTERMOST, so the calls
    # below go innermost-first. A request passes, outer to inner:
    #
    #   CorrelationID   -> X-Request-ID set first, so every layer and log line
    #                      below has it, and it is echoed on every response
    #                      (429s and CORS preflight answers included).
    #   RequestLogging  -> one line per request with the FINAL status (sees
    #                      429s and preflights too).
    #   RequestTiming   -> X-Response-Time.
    #   SecurityHeaders -> outside CORS and the limiter, so preflight answers
    #                      and 429s carry the headers as well.
    #   Metrics         -> (register_observability) counts 429s.
    #   CORS            -> answers preflights itself (never rate-limited) and
    #                      adds Access-Control-* to every response from below,
    #                      429s included, so the browser can read them.
    #   RateLimit       -> only real requests reach it; a 429 is returned
    #                      before routing or auth runs.
    #   TenantContext   -> innermost: clears the tenant context/bypass so each
    #                      request starts unscoped (app/core/tenant.py).
    #
    # Exception: an unhandled error becomes a 500 in Starlette's
    # ServerErrorMiddleware, which sits outside all of these, so a 500 has
    # none of the headers above. Handled errors (AppException, 404, 422) do.
    # ------------------------------------------------------------------
    # Innermost of all: each request starts with no tenant context and no
    # bypass; get_current_user then scopes it to the caller's org (D-6).
    app.add_middleware(TenantContextMiddleware)
    app.add_middleware(
        RateLimitMiddleware,
        enabled=settings.rate_limit_enabled,
        trusted_proxy_hops=settings.RATE_LIMIT_TRUSTED_PROXY_HOPS,
        rules=RuleSet(overrides=settings.RATE_LIMIT_OVERRIDES, multiplier=settings.RATE_LIMIT_MULTIPLIER),
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        # Cross-origin JS can only read headers listed here.
        expose_headers=[
            "X-Request-ID",
            "Retry-After",
            "X-RateLimit-Limit",
            "X-RateLimit-Remaining",
            "X-RateLimit-Reset",
            # Downloads: the browser needs the server's filename.
            "Content-Disposition",
            # bulk_ops export: how many projects were exported / skipped.
            "X-Bulk-Exported",
            "X-Bulk-Failed",
            "X-Bulk-Failed-Ids",
        ],
    )

    # /metrics and error tracking (adds MetricsMiddleware here in the stack)
    register_observability(app)

    prefix = settings.API_V1_PREFIX
    app.add_middleware(
        SecurityHeadersMiddleware,
        headers=build_security_headers(hsts=settings.hsts_enabled, hsts_max_age=settings.SECURITY_HSTS_MAX_AGE),
        docs_paths=(f"{prefix}/docs", f"{prefix}/docs/oauth2-redirect", f"{prefix}/redoc"),
    )
    app.add_middleware(RequestTimingMiddleware)
    app.add_middleware(RequestLoggingMiddleware)
    app.add_middleware(CorrelationIDMiddleware)

    # Error handlers
    register_error_handlers(app)

    # Health check
    @app.get("/health", summary="Health check", tags=["health"])
    @app.get(f"{settings.API_V1_PREFIX}/health", summary="Health check (prefixed)", tags=["health"])
    async def health():
        """Return service health status and version."""
        return {"status": "healthy", "version": settings.APP_VERSION}

    # Readiness: DB, Redis and the Celery broker, each with a timeout
    # (app/api/v1/health.py). /health above stays the liveness probe.
    from app.api.v1.health import health_ready

    app.add_api_route("/health/ready", health_ready, methods=["GET"], summary="Readiness check", tags=["health"])
    app.add_api_route(
        f"{settings.API_V1_PREFIX}/health/ready",
        health_ready,
        methods=["GET"],
        summary="Readiness check (prefixed)",
        tags=["health"],
    )

    # Register module routers
    _register_routers(app)

    # Custom OpenAPI schema -- provides enhanced API documentation with:
    #   - Structured tag descriptions for all 22 module groups
    #   - BearerAuth security scheme applied globally
    #   - Rich API overview with tier-based module table
    app.openapi = custom_openapi_schema(app)  # type: ignore[method-assign]  # FastAPI's documented override point

    return app


def _register_routers(app: FastAPI):
    """Register all module API routers."""
    prefix = settings.API_V1_PREFIX

    # Tier 0: Foundation
    from app.modules.auth.router import router as auth_router

    app.include_router(auth_router, prefix=f"{prefix}/auth", tags=["auth"])

    from app.modules.users.router import router as users_router

    app.include_router(users_router, prefix=prefix, tags=["users"])

    from app.modules.organization.router import router as organization_router

    app.include_router(organization_router, prefix=f"{prefix}/orgs", tags=["organization"])

    from app.modules.projects.router import router as projects_router

    app.include_router(projects_router, prefix=f"{prefix}/projects", tags=["projects"])

    from app.modules.dashboard.router import router as dashboard_router

    app.include_router(dashboard_router, prefix=f"{prefix}/dashboard", tags=["dashboard"])

    from app.modules.search.router import router as search_router

    app.include_router(search_router, prefix=f"{prefix}/search", tags=["search"])

    from app.modules.billing.router import router as billing_router

    app.include_router(billing_router, prefix=f"{prefix}/billing", tags=["billing"])

    from app.modules.storage.router import router as storage_router

    app.include_router(storage_router, prefix=f"{prefix}/storage", tags=["storage"])

    from app.modules.notifications.router import router as notifications_router

    app.include_router(notifications_router, prefix=f"{prefix}/notifications", tags=["notifications"])

    from app.modules.activity.router import router as activity_router

    app.include_router(activity_router, prefix=f"{prefix}/activity", tags=["activity"])

    from app.modules.realtime.router import router as realtime_router

    app.include_router(realtime_router, tags=["realtime"])

    from app.modules.admin.router import router as admin_router

    app.include_router(admin_router, prefix=f"{prefix}/admin", tags=["admin"])

    from app.modules.settings.router import router as settings_router

    app.include_router(settings_router, prefix=f"{prefix}/settings", tags=["settings"])

    # Tier 1-2: Data & Creation
    from app.modules.llm_orchestration import router as llm_router

    app.include_router(llm_router, prefix=f"{prefix}/llm", tags=["llm"])

    from app.modules.market_intelligence.router import router as market_router

    app.include_router(market_router, prefix=f"{prefix}/market", tags=["market"])

    from app.modules.knowledge_vault.router import router as knowledge_router

    app.include_router(knowledge_router, prefix=f"{prefix}/knowledge", tags=["knowledge"])

    from app.modules.ai_writing.router import router as writing_router

    app.include_router(writing_router, prefix=prefix, tags=["writing"])

    from app.modules.style_cloning.router import router as style_router

    app.include_router(style_router, prefix=f"{prefix}/style-profiles", tags=["style"])

    # Tier 3: Production
    from app.modules.production_pipeline.router import router as pipeline_router

    app.include_router(pipeline_router, prefix=f"{prefix}/pipelines", tags=["pipelines"])

    from app.modules.publishing_ops.router import metadata_router as publishing_metadata_router
    from app.modules.publishing_ops.router import router as publishing_router

    app.include_router(publishing_router, prefix=f"{prefix}/publishing", tags=["publishing"])
    app.include_router(publishing_metadata_router, prefix=prefix, tags=["publishing"])

    from app.modules.kdp_validation.router import router as kdp_router

    app.include_router(kdp_router, prefix=prefix, tags=["kdp-validation"])

    # Tier 4: Optimization
    from app.modules.product_page_lab.router import router as product_page_router

    app.include_router(product_page_router, prefix=f"{prefix}/product-page", tags=["product-page"])

    from app.modules.pricing_automation.router import router as pricing_router

    app.include_router(pricing_router, prefix=prefix, tags=["pricing"])

    from app.modules.competitor_finder.router import router as competitor_router

    app.include_router(competitor_router, prefix=f"{prefix}/competitors", tags=["competitors"])

    # Tier 5: Growth
    from app.modules.marketing.router import router as marketing_router

    app.include_router(marketing_router, prefix=f"{prefix}/marketing", tags=["marketing"])

    from app.modules.advertising.router import router as advertising_router

    app.include_router(advertising_router, prefix=f"{prefix}/ads", tags=["advertising"])

    from app.modules.review_intelligence.router import router as review_router

    app.include_router(review_router, prefix=f"{prefix}/reviews", tags=["reviews"])

    from app.modules.analytics.router import router as analytics_router

    app.include_router(analytics_router, prefix=f"{prefix}/analytics", tags=["analytics"])

    # Tier 6-8: Intelligence & Scale
    from app.modules.agent_system.router import router as agent_router

    app.include_router(agent_router, prefix=f"{prefix}/agents", tags=["agents"])

    from app.modules.portfolio_economics.router import audience_router, portfolio_router, seasonal_router

    app.include_router(portfolio_router, prefix=prefix, tags=["portfolio"])
    app.include_router(audience_router, prefix=prefix, tags=["audience"])
    app.include_router(seasonal_router, prefix=prefix, tags=["seasonal"])

    from app.modules.cover_design.router import router as cover_router

    app.include_router(cover_router, prefix=prefix, tags=["covers"])

    from app.modules.chrome_extension.router import router as extension_router

    app.include_router(extension_router, prefix=prefix, tags=["chrome-extension"])

    # VoiceForge Integration
    from app.modules.audiobook.router import router as audiobook_router

    app.include_router(audiobook_router, prefix=f"{prefix}/audiobooks", tags=["audiobooks"])

    from app.modules.audiobook.router_generation import router as audiobook_gen_router

    app.include_router(audiobook_gen_router, prefix=f"{prefix}/audiobooks", tags=["audiobooks"])

    from app.modules.audiobook.router_crud import router as audiobook_crud_router

    app.include_router(audiobook_crud_router, prefix=f"{prefix}/audiobooks/projects", tags=["audiobooks"])

    from app.modules.audiobook.router_voices import router as audiobook_voices_router

    app.include_router(audiobook_voices_router, prefix=f"{prefix}/audiobooks", tags=["audiobooks"])

    from app.modules.audiobook.router_mastering import router as audiobook_mastering_router

    app.include_router(audiobook_mastering_router, prefix=f"{prefix}/audiobooks/projects", tags=["audiobooks"])

    from app.modules.audiobook.router_export import router as audiobook_export_router

    app.include_router(audiobook_export_router, prefix=f"{prefix}/audiobooks/projects", tags=["audiobooks"])

    from app.modules.audiobook.websocket import router as audiobook_ws_router

    app.include_router(audiobook_ws_router, prefix=f"{prefix}", tags=["audiobooks-ws"])

    from app.modules.dictation.router import router as dictation_router

    app.include_router(dictation_router, prefix=f"{prefix}/dictation", tags=["dictation"])

    from app.modules.dictation.websocket import router as dictation_ws_router

    app.include_router(dictation_ws_router, prefix=f"{prefix}", tags=["dictation-ws"])

    # --- Specialty Books Module ---
    from app.modules.specialty.childrens.router import router as childrens_router

    app.include_router(childrens_router, prefix=prefix, tags=["specialty-childrens"])

    from app.modules.specialty.coloring.router import router as coloring_router

    app.include_router(coloring_router, prefix=prefix, tags=["specialty-coloring"])

    from app.modules.specialty.puzzles.router import router as puzzles_router

    app.include_router(puzzles_router, prefix=prefix, tags=["specialty-puzzles"])

    from app.modules.specialty.shared.router import router as specialty_shared_router

    app.include_router(specialty_shared_router, prefix=prefix, tags=["specialty-shared"])

    from app.modules.specialty.style_clone.router import router as style_clone_router

    app.include_router(style_clone_router, prefix=prefix, tags=["specialty-style-clone"])

    from app.modules.specialty.comic.router import router as comic_router

    app.include_router(comic_router, prefix=prefix, tags=["specialty-comic"])

    from app.modules.specialty.cookbook.router import router as cookbook_router

    app.include_router(cookbook_router, prefix=prefix, tags=["specialty-cookbook"])

    from app.modules.specialty.photo.router import router as photo_router

    app.include_router(photo_router, prefix=prefix, tags=["specialty-photo"])

    # --- Parallel-build slots -------------------------------------------
    #
    # Every router below is an empty skeleton, mounted now so that the package
    # that builds it never has to edit this file. This whole function is
    # frozen for the duration of the parallel run: a package adds routes to
    # its own module, not a registration here.
    #
    # The reason is merge mechanics, not tidiness. A shared file that every
    # package appends to produces a conflict for every package after the
    # first, on a file none of them own, discovered at merge time. The April
    # backlog hit exactly this — twelve PRs, every one of them editing
    # main.py.
    #
    # Guarded by tests/unit/test_main_router_registration_is_frozen.py, which
    # fails if the set of registered prefixes changes.

    from app.modules.privacy.router import router as privacy_router  # P-13

    app.include_router(privacy_router, prefix=f"{prefix}/privacy", tags=["privacy"])

    from app.modules.preferences.router import router as preferences_router  # P-13

    app.include_router(preferences_router, prefix=f"{prefix}/preferences", tags=["preferences"])

    from app.modules.webhooks.router import router as webhooks_router  # P-18

    app.include_router(webhooks_router, prefix=f"{prefix}/webhooks", tags=["webhooks"])

    from app.modules.reviews_public.router import router as reviews_public_router  # P-19

    app.include_router(reviews_public_router, prefix=f"{prefix}/public/reviews", tags=["reviews-public"])

    from app.modules.pen_names.router import router as pen_names_router  # P-20

    app.include_router(pen_names_router, prefix=f"{prefix}/pen-names", tags=["pen-names"])

    from app.modules.team.router import router as team_router  # P-21

    app.include_router(team_router, prefix=f"{prefix}/team", tags=["team"])

    from app.modules.royalties.router import router as royalties_router  # P-22

    app.include_router(royalties_router, prefix=f"{prefix}/royalties", tags=["royalties"])

    from app.modules.tax.router import router as tax_router  # P-22

    app.include_router(tax_router, prefix=f"{prefix}/tax", tags=["tax"])

    from app.modules.proof_orders.router import router as proof_orders_router  # P-23

    app.include_router(proof_orders_router, prefix=f"{prefix}/proof-orders", tags=["proof-orders"])

    from app.modules.forecast.router import router as forecast_router  # P-24

    app.include_router(forecast_router, prefix=f"{prefix}/forecast", tags=["forecast"])

    from app.modules.series_analytics.router import router as series_analytics_router  # P-25

    app.include_router(series_analytics_router, prefix=f"{prefix}/series", tags=["series-analytics"])

    from app.modules.bulk_ops.router import router as bulk_ops_router  # P-26

    app.include_router(bulk_ops_router, prefix=f"{prefix}/bulk", tags=["bulk-ops"])


app = create_app()
