"""SQLAlchemy models for the series_analytics module.

Created empty by the coordinator (P-00) and already imported by
`app/models/__init__.py`, so the owning package (P-10) adds its models
here without touching the shared model barrel. Tenant-scoped tables should
derive from `app.database.TenantModel` so the tenant guard (D-6) covers them.
"""
