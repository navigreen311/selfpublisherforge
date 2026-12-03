"""FX-02 sweep: by-id endpoints outside publishing_ops are org-scoped.

Same shape for every family: seed in org A, then org B's owner gets 404 and
the row is unchanged, while org A's owner still succeeds. Real tokens from the
`org_a` / `org_b` fixtures in tests/conftest.py, so the app's own auth runs.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# Tenant guard (D-6): these tests call services and query the DB directly, with
# no request to set an org context; they pass explicit org ids and test the
# services' own filters, so the test body runs inside an explicit bypass.
pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("tenant_bypass")]

API = "/api/v1"


async def _reload(db: AsyncSession, model, row_id):
    db.expire_all()
    return (await db.execute(select(model).where(model.id == row_id))).scalar_one()


async def _seed_book(db: AsyncSession, org_id: uuid.UUID, **book_kw):
    from app.models.project import Book, Project, ProjectType

    project = Project(id=uuid.uuid4(), org_id=org_id, title="P", type=ProjectType.BOOK)
    db.add(project)
    await db.flush()
    book = Book(id=uuid.uuid4(), project_id=project.id, title=book_kw.pop("title", "A's book"), **book_kw)
    db.add(book)
    await db.flush()
    return book


# ---------------------------------------------------------------------------
# advertising: campaign children (search terms, daily metrics)
# ---------------------------------------------------------------------------


async def _seed_campaign_with_children(db: AsyncSession, org_id: uuid.UUID):
    from app.modules.advertising.models import AdDailyMetric, AdSearchTerm, Campaign

    campaign = Campaign(id=uuid.uuid4(), org_id=org_id, name="A camp", platform="amazon", campaign_type="sp")
    db.add(campaign)
    await db.flush()
    term = AdSearchTerm(id=uuid.uuid4(), campaign_id=campaign.id, search_term="secret term of A", impressions=10)
    metric = AdDailyMetric(id=uuid.uuid4(), campaign_id=campaign.id, date=datetime.now(UTC), impressions=5)
    db.add_all([term, metric])
    await db.flush()
    await db.commit()
    return campaign, term


async def test_ads_campaign_children_other_org_404(client: AsyncClient, db_session: AsyncSession, org_a, org_b):
    from app.modules.advertising.models import AdSearchTerm, KeywordBid

    campaign, term = await _seed_campaign_with_children(db_session, org_a.org_id)
    campaign_id = campaign.id
    base = f"{API}/ads/campaigns/{campaign_id}"

    assert (await client.get(f"{base}/search-terms", headers=org_b.headers)).status_code == 404
    assert (await client.get(f"{base}/daily-metrics", headers=org_b.headers)).status_code == 404
    r = await client.post(f"{base}/search-terms/{term.id}/add-as-keyword", headers=org_b.headers)
    assert r.status_code == 404
    r = await client.post(f"{base}/search-terms/{term.id}/negate", headers=org_b.headers)
    assert r.status_code == 404

    row = await _reload(db_session, AdSearchTerm, term.id)
    assert row.action_taken is None
    bids = (await db_session.execute(select(KeywordBid).where(KeywordBid.campaign_id == campaign_id))).scalars().all()
    assert bids == []


async def test_ads_campaign_children_own_org_ok(client: AsyncClient, db_session: AsyncSession, org_a):
    campaign, term = await _seed_campaign_with_children(db_session, org_a.org_id)
    base = f"{API}/ads/campaigns/{campaign.id}"

    r = await client.get(f"{base}/search-terms", headers=org_a.headers)
    assert r.status_code == 200
    assert [t["search_term"] for t in r.json()["data"]] == ["secret term of A"]
    assert (await client.get(f"{base}/daily-metrics", headers=org_a.headers)).status_code == 200
    r = await client.post(f"{base}/search-terms/{term.id}/negate", headers=org_a.headers)
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# audiobook: chapter SSML (via project), mastering/generation project lookup
# ---------------------------------------------------------------------------


async def _seed_audiobook(db: AsyncSession, org_id: uuid.UUID):
    from app.models.audiobook import AudiobookChapter, AudiobookProject

    book = await _seed_book(db, org_id)
    project = AudiobookProject(id=uuid.uuid4(), org_id=org_id, book_id=book.id, title="A's audiobook")
    db.add(project)
    await db.flush()
    chapter = AudiobookChapter(
        id=uuid.uuid4(),
        audiobook_project_id=project.id,
        chapter_number=1,
        source_text="Once upon a time.",
        ssml_text="<speak>original</speak>",
    )
    db.add(chapter)
    await db.flush()
    await db.commit()
    return project, chapter


async def test_audiobook_other_org_404(client: AsyncClient, db_session: AsyncSession, org_a, org_b):
    from app.models.audiobook import AudiobookChapter

    project, chapter = await _seed_audiobook(db_session, org_a.org_id)

    r = await client.patch(
        f"{API}/audiobooks/{project.id}/chapters/{chapter.id}/ssml",
        json={"ssml_text": "<speak>hijacked</speak>"},
        headers=org_b.headers,
    )
    assert r.status_code == 404
    # Was 403 "Access denied" before: the difference revealed the id existed.
    r = await client.get(f"{API}/audiobooks/projects/{project.id}/master/status", headers=org_b.headers)
    assert r.status_code == 404
    assert "Audiobook project" in r.text
    r = await client.get(f"{API}/audiobooks/{project.id}/chapters/{chapter.id}/audio", headers=org_b.headers)
    assert r.status_code == 404

    row = await _reload(db_session, AudiobookChapter, chapter.id)
    assert row.ssml_text == "<speak>original</speak>"


async def test_audiobook_own_org_ok(client: AsyncClient, db_session: AsyncSession, org_a):
    project, chapter = await _seed_audiobook(db_session, org_a.org_id)

    r = await client.patch(
        f"{API}/audiobooks/{project.id}/chapters/{chapter.id}/ssml",
        json={"ssml_text": "<speak>edited</speak>"},
        headers=org_a.headers,
    )
    assert r.status_code == 200
    # Past the project check: the 404 is about the (absent) mastering job.
    r = await client.get(f"{API}/audiobooks/projects/{project.id}/master/status", headers=org_a.headers)
    assert "Audiobook project" not in r.text
    assert "Mastering job" in r.text


# ---------------------------------------------------------------------------
# marketing: an email inside a sequence
# ---------------------------------------------------------------------------


async def _seed_email(db: AsyncSession, org_a):
    from app.models.marketing import EmailSequence, EmailTemplate, EmailTemplateType

    seq = EmailSequence(id=uuid.uuid4(), org_id=org_a.org_id, name="A seq", created_by=org_a.user_id)
    db.add(seq)
    await db.flush()
    email = EmailTemplate(
        id=uuid.uuid4(),
        sequence_id=seq.id,
        template_type=next(iter(EmailTemplateType)),
        subject="A's subject",
    )
    db.add(email)
    await db.flush()
    await db.commit()
    return seq, email


async def test_marketing_email_other_org_404(client: AsyncClient, db_session: AsyncSession, org_a, org_b):
    from app.models.marketing import EmailTemplate

    seq, email = await _seed_email(db_session, org_a)
    r = await client.patch(
        f"{API}/marketing/email-sequences/{seq.id}/emails/{email.id}",
        params={"subject": "hijacked"},
        headers=org_b.headers,
    )
    assert r.status_code == 404
    assert (await _reload(db_session, EmailTemplate, email.id)).subject == "A's subject"


async def test_marketing_email_own_org_ok(client: AsyncClient, db_session: AsyncSession, org_a):
    seq, email = await _seed_email(db_session, org_a)
    r = await client.patch(
        f"{API}/marketing/email-sequences/{seq.id}/emails/{email.id}",
        params={"subject": "renamed"},
        headers=org_a.headers,
    )
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# product_page_lab: blurb A/B tests, scores, saved analyses, listing analysis
# ---------------------------------------------------------------------------


async def _seed_ab_test(db: AsyncSession, org_id: uuid.UUID, book_id: uuid.UUID | None = None, **kw):
    from app.modules.product_page_lab.models import ABTest

    ab = ABTest(
        id=uuid.uuid4(),
        org_id=org_id,
        book_id=book_id or uuid.uuid4(),
        name="A's test",
        status=kw.pop("status", "draft"),
        variant_a_content="a",
        variant_b_content="b",
        **kw,
    )
    db.add(ab)
    await db.flush()
    await db.commit()
    return ab


async def test_ab_tests_other_org_404(client: AsyncClient, db_session: AsyncSession, org_a, org_b):
    from app.modules.product_page_lab.models import ABTest

    ab = await _seed_ab_test(db_session, org_a.org_id)
    base = f"{API}/product-page/blurb/ab-test/{ab.id}"

    assert (await client.get(base, headers=org_b.headers)).status_code == 404
    assert (await client.patch(base, json={"name": "hijacked"}, headers=org_b.headers)).status_code == 404
    assert (await client.post(f"{base}/start", headers=org_b.headers)).status_code == 404
    assert (await client.get(f"{base}/results", headers=org_b.headers)).status_code == 404

    row = await _reload(db_session, ABTest, ab.id)
    assert (row.name, row.status) == ("A's test", "draft")


async def test_ab_tests_require_auth(client: AsyncClient, db_session: AsyncSession, org_a):
    ab = await _seed_ab_test(db_session, org_a.org_id)
    assert (await client.get(f"{API}/product-page/blurb/ab-test/{ab.id}")).status_code == 401


async def test_ab_tests_own_org_ok(client: AsyncClient, db_session: AsyncSession, org_a):
    ab = await _seed_ab_test(db_session, org_a.org_id)
    base = f"{API}/product-page/blurb/ab-test/{ab.id}"

    assert (await client.get(base, headers=org_a.headers)).status_code == 200
    r = await client.patch(base, json={"name": "renamed"}, headers=org_a.headers)
    assert r.status_code == 200
    assert r.json()["data"]["name"] == "renamed"
    assert (await client.get(f"{base}/results", headers=org_a.headers)).status_code == 200
    assert (await client.post(f"{base}/start", headers=org_a.headers)).status_code == 200


async def test_conversion_scores_ignore_other_orgs_tests(client: AsyncClient, db_session: AsyncSession, org_a, org_b):
    book_id = uuid.uuid4()
    await _seed_ab_test(
        db_session,
        org_a.org_id,
        book_id=book_id,
        status="completed",
        variant_a_impressions=100,
        variant_a_clicks=8,
        completed_at=datetime.now(UTC),
    )

    r = await client.get(f"{API}/product-page/scores/{book_id}", headers=org_b.headers)
    assert r.status_code == 200
    assert r.json()["data"]["blurb_score"] is None

    r = await client.get(f"{API}/product-page/scores/{book_id}", headers=org_a.headers)
    assert r.json()["data"]["blurb_score"] == 80.0


async def test_saved_analysis_other_org_404(client: AsyncClient, db_session: AsyncSession, org_a, org_b):
    from app.modules.product_page_lab.models import ListingAnalysisRecord

    rec = ListingAnalysisRecord(id=uuid.uuid4(), org_id=org_a.org_id, asin="B000000001", overall_score=70)
    db_session.add(rec)
    await db_session.flush()
    await db_session.commit()

    assert (await client.get(f"{API}/product-page/analyses/{rec.id}", headers=org_b.headers)).status_code == 404
    r = await client.get(f"{API}/product-page/analyses/{rec.id}", headers=org_a.headers)
    assert r.status_code == 200
    assert r.json()["data"]["asin"] == "B000000001"


async def test_listing_analysis_other_orgs_book_404(client: AsyncClient, db_session: AsyncSession, org_a, org_b):
    book = await _seed_book(db_session, org_a.org_id, asin="B0SECRETAA", metadata_={"description": "x"})
    await db_session.commit()

    body = {"asin": "B0SECRETAA", "book_id": str(book.id)}
    r = await client.post(f"{API}/product-page/analyze", json=body, headers=org_b.headers)
    assert r.status_code == 404
    # By ASIN alone, org B finds no book of its own: refused, not served A's.
    r = await client.post(f"{API}/product-page/analyze", json={"asin": "B0SECRETAA"}, headers=org_b.headers)
    assert r.status_code in (400, 422)
    assert "A's book" not in r.text

    r = await client.post(f"{API}/product-page/analyze", json=body, headers=org_a.headers)
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# production_pipeline: children fetched by id under a pipeline the caller owns
# ---------------------------------------------------------------------------


async def _seed_pipeline(db: AsyncSession, org_id: uuid.UUID):
    from app.modules.production_pipeline.models import Pipeline, PipelineAutomation, PipelineStage, PipelineTask

    pipeline = Pipeline(id=uuid.uuid4(), org_id=org_id, book_id=uuid.uuid4(), name="P")
    db.add(pipeline)
    await db.flush()
    stage = PipelineStage(id=uuid.uuid4(), org_id=org_id, pipeline_id=pipeline.id, name="A stage")
    task = PipelineTask(id=uuid.uuid4(), org_id=org_id, pipeline_id=pipeline.id, title="A task", checklist=[])
    auto = PipelineAutomation(
        id=uuid.uuid4(),
        pipeline_id=pipeline.id,
        trigger_type="task_completed",
        trigger_config={},
        action_type="notify",
        action_config={},
    )
    db.add_all([stage, task, auto])
    await db.flush()
    await db.commit()
    return pipeline, stage, task, auto


async def test_pipeline_children_via_own_pipeline_other_orgs_ids_404(
    client: AsyncClient, db_session: AsyncSession, org_a, org_b
):
    """Org B names its OWN pipeline in the URL but org A's child ids."""
    from app.modules.production_pipeline.models import PipelineAutomation, PipelineStage, PipelineTask

    _, stage, task, auto = await _seed_pipeline(db_session, org_a.org_id)
    pipe_b, *_ = await _seed_pipeline(db_session, org_b.org_id)
    stage_id, task_id, auto_id = stage.id, task.id, auto.id
    base = f"{API}/pipelines/{pipe_b.id}"
    h = org_b.headers

    assert (await client.patch(f"{base}/stages/{stage.id}", json={"name": "x"}, headers=h)).status_code == 404
    assert (await client.delete(f"{base}/stages/{stage.id}", headers=h)).status_code == 404
    r = await client.post(f"{base}/tasks/{task.id}/checklist", json={"label": "x"}, headers=h)
    assert r.status_code == 404
    r = await client.patch(f"{base}/automations/{auto.id}", json={"action_type": "x"}, headers=h)
    assert r.status_code == 404
    assert (await client.delete(f"{base}/automations/{auto.id}", headers=h)).status_code == 404

    s = await _reload(db_session, PipelineStage, stage_id)
    assert (s.name, s.deleted_at) == ("A stage", None)
    assert (await _reload(db_session, PipelineTask, task_id)).checklist == []
    assert (await _reload(db_session, PipelineAutomation, auto_id)).action_type == "notify"


async def test_pipeline_children_own_org_ok(client: AsyncClient, db_session: AsyncSession, org_a):
    pipe, stage, task, auto = await _seed_pipeline(db_session, org_a.org_id)
    base = f"{API}/pipelines/{pipe.id}"
    h = org_a.headers

    assert (await client.patch(f"{base}/stages/{stage.id}", json={"name": "y"}, headers=h)).status_code == 200
    assert (await client.post(f"{base}/tasks/{task.id}/checklist", json={"label": "y"}, headers=h)).status_code in (
        200,
        201,
    )
    r = await client.patch(f"{base}/automations/{auto.id}", json={"action_type": "email"}, headers=h)
    assert r.status_code == 200
    assert (await client.delete(f"{base}/automations/{auto.id}", headers=h)).status_code in (200, 204)
    assert (await client.delete(f"{base}/stages/{stage.id}", headers=h)).status_code in (200, 204)


async def test_pipeline_private_template_of_other_org_not_applied(
    client: AsyncClient, db_session: AsyncSession, org_a, org_b
):
    from app.modules.production_pipeline.models import PipelineTemplate

    tpl = PipelineTemplate(
        id=uuid.uuid4(),
        org_id=org_a.org_id,
        name="A's private template",
        task_definitions=[{"title": "A's secret step", "type": "writing"}],
        is_public=False,
    )
    db_session.add(tpl)
    await db_session.flush()
    await db_session.commit()

    body = {"book_id": str(uuid.uuid4()), "name": "B pipe", "template_id": str(tpl.id)}
    r = await client.post(f"{API}/pipelines", json=body, headers=org_b.headers)
    assert r.status_code == 201
    assert "A's secret step" not in r.text

    r = await client.post(f"{API}/pipelines", json=body, headers=org_a.headers)
    assert r.status_code == 201
    assert "A's secret step" in r.text
