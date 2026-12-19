"""Compatibility API for the shared, deterministic evidence matcher."""
from backend.db.models import Job
from backend.scoring.matching import Matcher
from backend.routers.settings import effective_settings


def evaluate_job_fit(db, job_data):
    job = Job(title=job_data.get("title", ""), company=job_data.get("company", ""),
              location=job_data.get("location"), source=job_data.get("source", "manual"),
              description_raw=job_data.get("description_raw") or job_data.get("description"))
    verdict = Matcher().evaluate(job)
    queue = verdict["eligible"] and verdict["score"] >= effective_settings(db)["score_threshold"]
    return {**verdict, "fit_score": verdict["score"], "missing_skills": verdict["gaps"],
            "recommended_action": "tailor_apply" if queue else "manual_review"}
