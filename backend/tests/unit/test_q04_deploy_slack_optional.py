"""Q-04: the deploy workflows' Slack notification is optional.

Fails on main: the "Validate secrets" step listed SLACK_WEBHOOK_URL as
REQUIRED (a deploy without it stopped before building), and the "Send Slack
notification" step ran unconditionally, erroring when the secret was unset.
Now the notify job exposes the secret as a job-level env var (a step's own
``env`` is not visible to that step's ``if``) and the Slack step runs only
when it is non-empty.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github" / "workflows"
FILES = ["deploy-staging.yml", "deploy-production.yml"]


def _wf(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", FILES)
def test_slack_webhook_is_not_a_required_secret(name):
    validate = _wf(name)["jobs"]["validate-secrets"]
    script = "\n".join(step.get("run", "") or "" for step in validate["steps"])
    assert not re.search(r'MISSING="\$MISSING[^"]*SLACK_WEBHOOK_URL', script), "SLACK_WEBHOOK_URL must be optional"
    # The other secrets are still required (only the Slack one changed).
    assert 'MISSING="$MISSING' in script
    assert "exit 1" in script


@pytest.mark.parametrize("name", FILES)
def test_slack_step_runs_only_when_the_secret_is_set(name):
    notify = _wf(name)["jobs"]["notify"]
    assert notify["env"]["SLACK_WEBHOOK_URL"] == "${{ secrets.SLACK_WEBHOOK_URL }}"
    slack = [s for s in notify["steps"] if "slack-github-action" in (s.get("uses") or "")]
    assert len(slack) == 1
    condition = str(slack[0].get("if", "")).replace(" ", "")
    assert "env.SLACK_WEBHOOK_URL!=''" in condition
    # The status step still runs: it has no condition of its own.
    assert "if" not in notify["steps"][0]
