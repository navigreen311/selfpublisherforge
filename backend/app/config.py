import os
import warnings
from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # App
    APP_NAME: str = "SelfPublisherForge"
    APP_VERSION: str = "0.1.0"
    DEBUG: bool = False
    ENVIRONMENT: str = "development"  # "development", "staging", "production"

    # Observability. Metrics are always served; error tracking activates only
    # when a DSN is present, so a developer without one gets no network calls
    # and no behaviour change.
    SENTRY_DSN: str | None = None
    SENTRY_TRACES_SAMPLE_RATE: float = 0.0
    API_V1_PREFIX: str = "/api/v1"
    FRONTEND_URL: str = os.environ.get("FRONTEND_URL", "http://localhost:3000")

    # Auth
    SECRET_KEY: str = "YOUR_SECRET_KEY_HERE"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # Database
    DATABASE_URL: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/selfpublisherforge"
    DATABASE_ECHO: bool = False

    # Redis
    REDIS_URL: str = "redis://localhost:6379/0"

    # Elasticsearch
    ELASTICSEARCH_URL: str = "http://localhost:9200"

    # Storage
    S3_BUCKET: str = "selfpublisherforge-assets"
    S3_REGION: str = "us-east-1"
    AWS_ACCESS_KEY_ID: str = "YOUR_AWS_ACCESS_KEY_HERE"
    AWS_SECRET_ACCESS_KEY: str = "YOUR_AWS_SECRET_KEY_HERE"

    # AI/LLM
    ANTHROPIC_API_KEY: str = "YOUR_ANTHROPIC_API_KEY_HERE"
    OPENAI_API_KEY: str = "YOUR_OPENAI_API_KEY_HERE"
    DEFAULT_LLM_MODEL: str = "claude-sonnet-5-5"
    AI_WORD_COUNT_MULTIPLIER: float = float(os.environ.get("AI_WORD_COUNT_MULTIPLIER", "0.5"))

    # Stripe
    STRIPE_SECRET_KEY: str = "YOUR_STRIPE_SECRET_KEY_HERE"
    STRIPE_WEBHOOK_SECRET: str = "YOUR_STRIPE_WEBHOOK_SECRET_HERE"
    STRIPE_PRICE_STARTER: str = ""
    STRIPE_PRICE_PRO: str = ""
    STRIPE_PRICE_BUSINESS: str = ""
    STRIPE_PRICE_ENTERPRISE: str = ""

    # Email — SendGrid
    SENDGRID_API_KEY: str = "YOUR_SENDGRID_API_KEY_HERE"
    FROM_EMAIL: str = "noreply@selfpublisherforge.com"

    # Email — SMTP (fallback / alternative to SendGrid)
    SMTP_HOST: str | None = None
    SMTP_PORT: int = 587
    SMTP_USER: str | None = None
    SMTP_PASS: str | None = None
    SMTP_FROM: str = "noreply@selfpublisherforge.com"

    # Celery
    CELERY_BROKER_URL: str = "redis://localhost:6379/1"
    CELERY_RESULT_BACKEND: str = "redis://localhost:6379/2"

    # Google OAuth
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    GOOGLE_REDIRECT_URI: str = ""

    # GitHub OAuth
    GITHUB_CLIENT_ID: str = ""
    GITHUB_CLIENT_SECRET: str = ""
    GITHUB_REDIRECT_URI: str = ""

    # Amazon Ads
    AMAZON_ADS_CLIENT_ID: str = ""
    AMAZON_ADS_CLIENT_SECRET: str = ""
    AMAZON_ADS_REFRESH_TOKEN: str = ""
    AMAZON_ADS_PROFILE_ID: str = ""
    AMAZON_ADS_REGION: str = "NA"
    DEFAULT_BID_AMOUNT: float = float(os.environ.get("DEFAULT_BID_AMOUNT", "0.75"))

    # Facebook Ads
    FACEBOOK_APP_ID: str = ""
    FACEBOOK_APP_SECRET: str = ""
    FACEBOOK_ACCESS_TOKEN: str = ""
    FACEBOOK_AD_ACCOUNT_ID: str = ""
    FACEBOOK_ADS_API_VERSION: str = os.environ.get("FACEBOOK_ADS_API_VERSION", "v18.0")

    # Amazon Product Advertising API (PA-API)
    AMAZON_PAAPI_ACCESS_KEY: str = ""
    AMAZON_PAAPI_SECRET_KEY: str = ""
    AMAZON_PAAPI_PARTNER_TAG: str = ""

    # Chrome Extension
    CHROME_EXTENSION_ID: str = os.environ.get("CHROME_EXTENSION_ID", "")

    # Market intelligence scoring midpoints (sigmoid scaling)
    MI_DEMAND_MIDPOINT: int = int(os.environ.get("MI_DEMAND_MIDPOINT", "5000"))
    MI_COMPETITION_MIDPOINT: int = int(os.environ.get("MI_COMPETITION_MIDPOINT", "50000"))
    MI_OPPORTUNITY_MIDPOINT: int = int(os.environ.get("MI_OPPORTUNITY_MIDPOINT", "500"))

    # ------------------------------------------------------------------
    # VoiceForge — TTS Providers
    # ------------------------------------------------------------------
    COQUI_XTTS_ENDPOINT: str = "http://localhost:8501"
    PIPER_ENDPOINT: str = "http://localhost:8502"
    ELEVENLABS_API_KEY: str = ""

    # VoiceForge — ASR Providers
    FASTER_WHISPER_ENDPOINT: str = "http://localhost:8503"
    FASTER_WHISPER_MODEL: str = "large-v3"
    DEEPGRAM_API_KEY: str = ""

    # CORS
    CORS_ORIGINS: list[str] = ["http://localhost:3000", "http://localhost:3001"]

    # Rate limiting (app/core/rate_limit.py). RATE_LIMIT_ENABLED left unset
    # means "on everywhere except ENVIRONMENT=test", so the pytest suite and
    # the CI E2E job (both ENVIRONMENT=test) are never throttled. Read it via
    # ``rate_limit_enabled``, not directly.
    RATE_LIMIT_ENABLED: bool | None = None
    # Scales every limit (e.g. 2.0 doubles them). Per-rule overrides below win.
    RATE_LIMIT_MULTIPLIER: float = 1.0
    # Extra/replacement rules: {"POST /api/v1/auth/login": "5/300"} means
    # 5 requests per 300 seconds. Patterns use the same * wildcard as
    # app/core/rate_limits_config.py. Set as JSON in the environment.
    RATE_LIMIT_OVERRIDES: dict[str, str] = {}
    # Number of proxies in front of the app that APPEND to X-Forwarded-For
    # (the ALB = 1). 0 ignores the header. The client IP is the entry that
    # many places from the right; anything further left is client-supplied
    # and spoofable. Behind the ALB with 0, every caller shares the ALB's IP
    # and therefore one bucket.
    RATE_LIMIT_TRUSTED_PROXY_HOPS: int = 0
    # Socket timeouts for the limiter's Redis client. A Redis that is down or
    # black-holed must not add more than this to every request (fail open).
    RATE_LIMIT_REDIS_TIMEOUT_SECONDS: float = 0.5

    # Security headers (app/core/middleware.py). HSTS left unset means "on
    # except in development/test" (a browser that sees HSTS on localhost
    # refuses plain http to it for the max-age).
    SECURITY_HSTS_ENABLED: bool | None = None
    SECURITY_HSTS_MAX_AGE: int = 63072000  # two years

    # ------------------------------------------------------------------
    # Platform sprint (P-00). Every package reads these; none edits them.
    # A setting a package needs that is missing here is an escalation.
    # ------------------------------------------------------------------
    # app/core/safe_fetch.py: allow requests to loopback/private addresses.
    # Local development only; never true in production.
    SAFE_FETCH_ALLOW_PRIVATE: bool = False
    # Webhooks (P-06): delivery attempts before a delivery is dead-lettered,
    # and the per-attempt timeout passed to safe_post.
    WEBHOOK_MAX_ATTEMPTS: int = 8
    WEBHOOK_TIMEOUT_SECONDS: float = 10.0
    # Public review widget (P-07), per client IP, "<requests>/<seconds>".
    PUBLIC_WIDGET_RATE_LIMIT: str = "60/60"
    # Notifications (P-08): timezone for quiet hours when a user has none.
    QUIET_HOURS_DEFAULT_TZ: str = "UTC"
    # Proof orders (P-11): which print vendor adapter to use. The only real
    # one is "lulu". "mock" (the default) means proof ordering is OFF: there is
    # no mock vendor, and ordering answers 503 PROOF_VENDOR_NOT_CONFIGURED
    # rather than report orders nobody prints.
    PROOF_VENDOR: str = "mock"
    # Lulu Print API (used when PROOF_VENDOR=lulu). Empty key/secret = not
    # configured. The base URL defaults to Lulu's SANDBOX; production is
    # https://api.lulu.com, and only after a real sandbox order has passed.
    LULU_CLIENT_KEY: str = ""
    LULU_CLIENT_SECRET: str = ""
    LULU_API_BASE_URL: str = "https://api.sandbox.lulu.com"
    # Privacy (P-12): how long a data-export download link stays valid.
    PRIVACY_EXPORT_TTL_HOURS: int = 48
    # Illustrations (P-13): image generation provider ("openai" or "none").
    IMAGE_PROVIDER: str = "openai"
    # Feature flags (P-19): "db" (admin-managed table) or "env".
    FEATURE_FLAGS_SOURCE: str = "db"
    # Tier gating (P-19): the app-wide tier dependency enforces plan limits.
    # Left unset it means "on everywhere except ENVIRONMENT=test", like the
    # rate limiter; a test that exercises gating enables it explicitly.
    # Read it via ``tier_enforcement_enabled``.
    TIER_ENFORCEMENT: bool | None = None

    @property
    def tier_enforcement_enabled(self) -> bool:
        if self.TIER_ENFORCEMENT is not None:
            return self.TIER_ENFORCEMENT
        return self.ENVIRONMENT != "test"

    @property
    def rate_limit_enabled(self) -> bool:
        if self.RATE_LIMIT_ENABLED is not None:
            return self.RATE_LIMIT_ENABLED
        return self.ENVIRONMENT != "test"

    @property
    def hsts_enabled(self) -> bool:
        if self.SECURITY_HSTS_ENABLED is not None:
            return self.SECURITY_HSTS_ENABLED
        return self.ENVIRONMENT not in ("development", "test")

    # ------------------------------------------------------------------
    # Validators
    # ------------------------------------------------------------------
    _PLACEHOLDER_SECRETS: dict[str, str] = {
        "SECRET_KEY": "YOUR_SECRET_KEY_HERE",
        "AWS_ACCESS_KEY_ID": "YOUR_AWS_ACCESS_KEY_HERE",
        "AWS_SECRET_ACCESS_KEY": "YOUR_AWS_SECRET_KEY_HERE",
        "ANTHROPIC_API_KEY": "YOUR_ANTHROPIC_API_KEY_HERE",
        "OPENAI_API_KEY": "YOUR_OPENAI_API_KEY_HERE",
        "STRIPE_SECRET_KEY": "YOUR_STRIPE_SECRET_KEY_HERE",
        "STRIPE_WEBHOOK_SECRET": "YOUR_STRIPE_WEBHOOK_SECRET_HERE",
        "SENDGRID_API_KEY": "YOUR_SENDGRID_API_KEY_HERE",
    }

    @model_validator(mode="after")
    def _validate_production_secrets(self) -> "Settings":
        """Ensure no placeholder secrets remain when running in production."""
        # Dynamically include FRONTEND_URL in CORS origins
        if self.FRONTEND_URL and self.FRONTEND_URL not in self.CORS_ORIGINS:
            self.CORS_ORIGINS = [*self.CORS_ORIGINS, self.FRONTEND_URL]

        if self.ENVIRONMENT != "production":
            return self

        missing: list[str] = [
            name for name, placeholder in self._PLACEHOLDER_SECRETS.items() if getattr(self, name) == placeholder
        ]
        if missing:
            raise ValueError(
                "Production mode (ENVIRONMENT=production) requires real values for the "
                "following environment variables that still contain placeholder "
                "defaults:\n  - " + "\n  - ".join(missing)
            )
        return self

    # Optional-but-recommended fields that default to empty strings.
    # These power optional integrations (OAuth, Stripe tiers, Amazon Ads)
    # and should be configured in production for full functionality.
    _OPTIONAL_RECOMMENDED_FIELDS: list[str] = [
        # OAuth — Google
        "GOOGLE_CLIENT_ID",
        "GOOGLE_CLIENT_SECRET",
        # OAuth — GitHub
        "GITHUB_CLIENT_ID",
        "GITHUB_CLIENT_SECRET",
        # Stripe price IDs (billing tiers)
        "STRIPE_PRICE_STARTER",
        "STRIPE_PRICE_PRO",
        "STRIPE_PRICE_BUSINESS",
        "STRIPE_PRICE_ENTERPRISE",
        # Amazon Ads
        "AMAZON_ADS_CLIENT_ID",
        "AMAZON_ADS_CLIENT_SECRET",
        # Facebook Ads
        "FACEBOOK_APP_ID",
        "FACEBOOK_APP_SECRET",
        "FACEBOOK_ACCESS_TOKEN",
        "FACEBOOK_AD_ACCOUNT_ID",
        # Amazon PA-API
        "AMAZON_PAAPI_ACCESS_KEY",
        "AMAZON_PAAPI_SECRET_KEY",
        "AMAZON_PAAPI_PARTNER_TAG",
    ]

    @model_validator(mode="after")
    def _warn_empty_optional_secrets(self) -> "Settings":
        """Warn about empty optional integration credentials in production."""
        if self.ENVIRONMENT != "production":
            return self

        empty: list[str] = [name for name in self._OPTIONAL_RECOMMENDED_FIELDS if not getattr(self, name, "")]
        if empty:
            warnings.warn(
                "Production mode: the following optional integration credentials are "
                "empty. Related features (OAuth login, Stripe billing tiers, "
                "Amazon Ads, Facebook Ads, Amazon PA-API) will be unavailable "
                "until configured:\n  - " + "\n  - ".join(empty),
                UserWarning,
                stacklevel=2,
            )
        return self

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}


@lru_cache
def get_settings() -> Settings:
    return Settings()
