"""P-12 — personal data export and account erasure (T-032).

``registry.py`` is the data inventory and the erasure policy; ``service.py``
does the work; ``router.py`` exposes it at ``/api/v1/privacy``; the Celery
tasks ``privacy.export`` and ``privacy.erase`` live in ``app/tasks/privacy.py``.
"""
