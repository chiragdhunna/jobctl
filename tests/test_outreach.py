"""All provider and delivery edges are fake. These tests never use a personal mailbox."""

import base64
from email import message_from_bytes, policy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from backend.db import crud
from backend.db.models import Base, Job, JobStatus
from backend.db.session import get_db
from backend.outreach import gmail, message_drafter as writer, profile_kit
from backend.outreach.contact_finder import candidates, find_contact, page_candidates
from backend.routers.outreach import router


FACTS = {
    "name": "Alex Cruz", "email": "never-share@example.org", "phone": "000",
    "skills": {"lang": ["Python", "Kotlin"]},
    "experience": [{"highlights": ["Built a Kotlin app", "Wrote Python APIs"]}],
    "answers": {"Private": "SECRET"}, "preferences": {"salary": "SECRET"},
}


def job():
    return Job(source="lever", title="Python Engineer", company="Example", url="https://jobs.lever.co/t",
               status=JobStatus.QUEUED, description_raw="Python APIs\nRecruiter: Ada Doe\njobs@example.org.")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'postings.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(job())
        db.commit()

    def sessions():
        with Session(engine, expire_on_commit=False) as db:
            yield db

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = sessions
    monkeypatch.setattr(writer, "public_facts", lambda: profile_kit.select_facts(FACTS))
    monkeypatch.setattr(gmail, "access_token", lambda sender: "example-access-token")
    monkeypatch.setattr(gmail, "_account", Mock(side_effect=AssertionError("No keyring access")))
    monkeypatch.setattr(requests, "post", Mock(side_effect=AssertionError("No external calls")))
    monkeypatch.delenv("GMAIL_ALLOW_SEND", raising=False)
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 5000)) as local:
        yield local, engine
    engine.dispose()


def email_draft(client):
    result = client.post("/outreach/1/regenerate").json()
    email = next(d for d in result["drafts"] if d["channel"] == "email")
    payload = dict(sender="me@example.org", recipient="jobs@example.org", subject=email["subject"],
                   body=email["draft_text"], confirm="CREATE GMAIL DRAFT")
    return f"/outreach/1/draft/{email['id']}", payload


def test_literal_contact_evidence_and_ambiguity():
    contact = find_contact(job())
    assert contact["email"] == "jobs@example.org"
    assert contact["name"] == "Ada Doe"
    text = "privacy@corp.net apply@corp.net prof@corp.net https://www.linkedin.com/in/test-1/"
    found = candidates(text)
    assert found["emails"] == ["apply@corp.net", "prof@corp.net"]
    assert found["linkedin"] == ["https://www.linkedin.com/in/test-1/"]
    assert find_contact(SimpleNamespace(description_raw=text))["email"] is None


@pytest.mark.parametrize("url", ["http://localhost", "https://jobs.lever.co@example.org", "https://127.0.0.1"])
def test_no_arbitrary_listing_fetch(url, monkeypatch):
    monkeypatch.setattr(requests, "get", Mock(side_effect=AssertionError))
    with pytest.raises(ValueError):
        page_candidates(url)


def test_profile_copy_is_local_targeted_and_private():
    kit = profile_kit.profile_kit(list(profile_kit.BOARDS), "Kotlin engineer", FACTS)
    assert set(kit) == set(profile_kit.BOARDS)
    assert "Kotlin app" in kit["LinkedIn"]["fields"]["Post draft"]
    assert "never-share" not in str(kit) and "SECRET" not in str(kit)


def test_ai_failure_falls_back_without_sharing_answers(monkeypatch):
    model = Mock(side_effect=writer.LLMError("unavailable"))
    monkeypatch.setattr(writer, "generate", model)
    result = writer.draft_messages(job(), base_resume_data=FACTS, use_ai=True)
    assert result["method"] == "template_fallback"
    assert "Wrote Python APIs" in result["email"]["text"]
    assert "never-share" not in str(model.call_args) and "SECRET" not in str(model.call_args)


def test_manual_contact_persists_and_overview_is_one_query(client):
    local, engine = client
    saved = local.put("/outreach/1/contact", json={"name": "Jan Lee", "email": "jan@example.org"})
    assert saved.status_code == 200
    payload = dict(template="Hi {first_name}. {context} {proof}", notes="Your team's work")
    result = local.post("/outreach/1/regenerate", json=payload).json()
    assert result["contact"]["email"] == "jan@example.org"
    assert result["drafts"][0]["draft_text"] == "Hi Jan. Your team's work Wrote Python APIs"
    assert len(result["drafts"]) == 3
    with Session(engine) as db:
        db.add_all([job() for _ in range(30)])
        db.commit()
    queries = []
    event.listen(engine, "before_cursor_execute", lambda *args: queries.append(args[2]))
    overview = local.get("/outreach").json()
    assert len(queries) == 1 and len(overview) == 31
    assert sum(row["drafts"] for row in overview) == 3
    assert sum(row["contact_found"] for row in overview) == 1
    assert local.put("/outreach/1/contact", json={"email": None}).json()["email"] is None


def test_gmail_draft_is_a_single_plain_message(client, monkeypatch):
    local, _ = client
    endpoint, payload = email_draft(local)
    post = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: {"id": "draft_1"}))
    monkeypatch.setattr(requests, "post", post)
    response = local.post(endpoint + "/gmail", json=payload)
    assert response.json()["status"] == "gmail_drafted"
    assert response.json()["sent_at"] is None
    assert post.call_args.args[0].endswith("/drafts")
    raw = post.call_args.kwargs["json"]["message"]["raw"]
    parsed = message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)
    assert parsed["To"] == payload["recipient"]
    assert parsed["From"] == payload["sender"]
    assert parsed["Subject"] == payload["subject"]
    assert parsed.get_content().replace("\r\n", "\n").strip() == payload["body"]
    assert local.post(endpoint + "/gmail", json=payload).status_code == 409
    assert local.put(endpoint + "/mark-sent").json()["status"] == "sent"
    assert post.call_count == 1


def test_gmail_send_gated_and_atomic(client, monkeypatch):
    local, _ = client
    endpoint, payload = email_draft(local)
    endpoint += "/gmail"
    payload["confirm"] = "SEND EMAIL"
    assert local.post(endpoint, json=payload).status_code == 403
    monkeypatch.setenv("GMAIL_ALLOW_SEND", "true")
    assert local.post(endpoint, json=payload, headers={"Origin": "https://another.test"}).status_code == 403
    assert local.post(endpoint, json={**payload, "confirm": "yes"}).status_code == 422
    for field in ("subject", "recipient", "body"):
        assert local.post(endpoint, json={**payload, field: "altered"}).status_code == 409
    post = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: {"id": "message_1"}))
    monkeypatch.setattr(requests, "post", post)
    sent = local.post(endpoint, json=payload).json()
    assert sent["status"] == "sent" and sent["sent_at"]
    assert local.post(endpoint, json=payload).status_code == 409
    assert post.call_count == 1 and post.call_args.args[0].endswith("/messages/send")


def test_ambiguous_delivery_cannot_retry(client, monkeypatch):
    local, _ = client
    endpoint, payload = email_draft(local)
    monkeypatch.setattr(requests, "post", Mock(side_effect=requests.Timeout))
    assert local.post(endpoint + "/gmail", json=payload).status_code == 502
    assert local.post(endpoint + "/gmail", json=payload).status_code == 409
    assert local.put(endpoint, json={"draft_text": "new text"}).status_code == 409
    assert requests.post.call_count == 1
    assert "delivery_uncertain" in local.get("/outreach").json()[0]["draft_statuses"]


def test_email_header_injection_rejected():
    with pytest.raises(ValueError):
        gmail.encode_message("me@test.org", "a@test.org, b@test.org", "Hello", "Test")
    with pytest.raises(ValueError):
        gmail.encode_message("me@test.org", "a@test.org", "Hello\nBcc: b@test.org", "Test")


def test_dashboard_drafts_without_network(client, monkeypatch):
    from pathlib import Path

    from streamlit.testing.v1 import AppTest

    local, _ = client
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "dashboard"))
    import api_client

    def request(method, path, timeout=30, **kwargs):
        if path == "/settings/llm-status":
            return {"active_provider": "test"}
        if path == "/outreach/gmail/status":
            return {"connected": True, "sender": "alex@example.org", "allow_send": True}
        response = local.request(method, path, **kwargs)
        response.raise_for_status()
        return response.json()

    monkeypatch.setattr(api_client, "_req", request)
    monkeypatch.setattr(profile_kit, "public_facts", lambda: FACTS)
    app = AppTest.from_file("dashboard/pages/5_Outreach.py").run()
    assert not app.exception
    next(button for button in app.button if button.label == "Prepare drafts").click().run()
    assert not app.exception
    assert len(app.tabs) == 3
    assert next(button for button in app.button if button.label == "Send this email now").disabled
    boards = AppTest.from_file("dashboard/pages/9_Board_Profiles.py").run()
    assert not boards.exception
    boards.button[0].click().run()
    assert not boards.exception and len(boards.tabs) == 1


def test_template_persists_for_future_jobs_and_rejects_bad_fields(client):
    local, _ = client
    route = "/outreach/templates/default"
    assert local.put(route, json={"template": "{name.__class__}"}).status_code == 422
    assert local.put(route, json={"template": "{company} | {role} | {proof}"}).status_code == 200
    _, payload = email_draft(local)
    assert payload["body"] == "Example | Python Engineer | Wrote Python APIs"
