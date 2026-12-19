"""Compatibility entry point. The UI and scheduler share one coordinator."""
from scheduler.runner import Options, run_pipeline_cycle


class AgentOrchestrator:
    def __init__(self, db):
        self.db = db

    def run_pipeline_cycle(self):
        return run_pipeline_cycle(self.db, options=Options(continuous=False))
