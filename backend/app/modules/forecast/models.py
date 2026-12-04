"""The forecast module has no tables (P-05, roadmap P-24).

Forecasts are computed on read from ``royalty_records`` (see
``app/modules/forecast/service.py``); storing them would only create numbers
that go stale without saying so. This file stays because
``app/models/__init__.py`` imports it.
"""
