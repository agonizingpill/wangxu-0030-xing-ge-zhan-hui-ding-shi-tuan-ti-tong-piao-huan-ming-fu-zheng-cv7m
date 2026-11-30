"""Queue entry points for the group-limited linkage model."""
from core.errors import DomainError
from domain import inquiries
from domain.comparisons import evaluate


def run(conn, kind, payload):
    if kind == "candidate_compare":
        return evaluate(conn, payload["group"], payload["identity"])
    if kind == "inquiry_recompute":
        return inquiries.recompute(conn, payload["inquiry"], payload["generation"])
    raise DomainError(422, "Unknown admission task")
