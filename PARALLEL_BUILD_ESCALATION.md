# P-08 escalation — Celery worker `include` for the deferred-delivery task

**What:** add `"app.modules.notifications.tasks"` to the Celery worker's
`include` list in `backend/app/tasks/__init__.py` (or import it from
`app/tasks/notifications.py`), and optionally a route in
`backend/app/tasks/config.py`:

```python
"notifications.deliver_deferred": {"queue": "email_queue", "routing_key": "email"},
```

**Why:** quiet hours (T-026) defer a non-urgent notification's live push and
email with `deliver_deferred_task.apply_async(eta=<end of quiet hours>)`.
The task is defined in `app/modules/notifications/tasks.py` (P-08's files) as
`name="notifications.deliver_deferred"`. A worker registers a task only when it
imports the defining module. Today that happens indirectly:
`app.modules.notifications.service` imports the task module at import time, and
`app.tasks.advertising` (in `include`) imports that service at module level.
It works, but it hangs on an import in another package's file. An explicit
`include` entry makes it independent of that. `tasks/__init__.py`,
`tasks/config.py` and `tasks/notifications.py` are outside P-08's card, so this
is left to the coordinator / P-23.

Without a route the task goes to the default queue, which works.
