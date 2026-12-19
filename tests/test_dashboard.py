"""Exercise dashboard button paths without starting services or submitting forms."""
from pathlib import Path
from streamlit.testing.v1 import AppTest


def test_recommended_expands_and_builds(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "dashboard"))
    import api_client as api

    monkeypatch.setattr(api, "llm_status", lambda: {"active_provider": "local"})
    monkeypatch.setattr(api, "get_recommended", lambda **kwargs: [{
        "id": 88, "title": "Test", "company": "Example", "source": "manual", "location": "India",
        "fit_score": 85, "url": "https://example.org", "status": "queued", "score_details": {"gaps": ["SQL"]},
    }])
    monkeypatch.setattr(api, "get_job", lambda _: {"description_raw": "Test role details"})
    monkeypatch.setattr(api, "_req", lambda *a, **kw: {"resume_version_id": 2, "cover_letter": "Sample letter"})
    page = AppTest.from_file("dashboard/pages/1_Recommended.py").run()
    assert not page.exception
    next(b for b in page.button if b.label == "Show JD").click().run()
    assert not page.exception and page.text[0].value == "Test role details"
    next(b for b in page.button if b.label == "Tailor CV").click().run()
    assert not page.exception and page.text[0].value == "Sample letter"
