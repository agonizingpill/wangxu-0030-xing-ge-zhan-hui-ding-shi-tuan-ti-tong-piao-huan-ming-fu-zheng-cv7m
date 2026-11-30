"""Produce durable group-scoped candidate comparisons from the worker."""
from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain import record_linkage, rosters
from domain.comparison_fields import ClaimIdentity
from domain.inquiries import COLLECTING


def evaluate(conn, group_code, identity):
    rosters.group(conn, group_code)
    evidence = ClaimIdentity.model_validate(identity)
    candidates = conn.execute(
        "SELECT code, name, origin, contact_suffix FROM attendees WHERE show_group=%s AND eligible ORDER BY code",
        (group_code,),
    ).fetchall()
    history = conn.execute("SELECT * FROM linkage_history ORDER BY code").fetchall()
    ranking, fingerprint = record_linkage.select(evidence, candidates, history)
    return conn.execute(
        "INSERT INTO admission_comparisons(show_group,submitted_evidence,candidates,sample_count,source_digest) "
        "VALUES (%s,%s,%s,%s,%s) RETURNING id,show_group,candidates,sample_count,source_digest",
        (group_code, Jsonb({"agreement_field_count": 3}), Jsonb(ranking), len(history), fingerprint),
    ).fetchone()


def detail(conn, ident):
    row = conn.execute(
        "SELECT id,show_group,submitted_evidence,candidates,sample_count,source_digest,"
        "inquiry,generation,lifecycle,superseded_by FROM admission_comparisons WHERE id=%s",
        (ident,),
    ).fetchone()
    if row is None:
        raise DomainError(404, "Group comparison not found")
    return row


def require_candidate(conn, comparison, group_code, replacement):
    data = detail(conn, comparison)
    if data["show_group"] != group_code or not any(x["code"] == replacement for x in data["candidates"]):
        raise DomainError(409, "Replacement is absent from this group's confirmed identity candidates")


def authorize_transfer(conn, comparison_id, group_code, replacement):
    """Gate a name change on the current identity conclusion.

    Returns the linked fax inquiry (or ``None`` for a legacy full-evidence
    comparison). Superseded or off-generation conclusions are always refused;
    a manual adjudication may authorise exactly the attendee it confirmed.
    """
    data = detail(conn, comparison_id)
    if data["inquiry"] is None:
        if data["lifecycle"] != "active":
            raise DomainError(409, "Identity comparison is no longer current; recompute before transfer")
        require_candidate(conn, comparison_id, group_code, replacement)
        return None

    inquiry = conn.execute(
        "SELECT * FROM fax_inquiries WHERE id=%s FOR UPDATE", (data["inquiry"],),
    ).fetchone()
    if inquiry is None or inquiry["active_comparison"] != comparison_id:
        raise DomainError(409, "A newer comparison superseded this identity conclusion")
    if data["lifecycle"] == "superseded":
        raise DomainError(409, "Identity comparison is no longer current; recompute before transfer")

    if data["lifecycle"] == "manual":
        review = conn.execute(
            "SELECT * FROM manual_reviews WHERE id=%s FOR UPDATE", (inquiry["manual_review"],),
        ).fetchone()
        if review is None or review["stage"] != "confirmed" or review["decided_attendee"] != replacement:
            raise DomainError(409, "Manual review did not confirm this replacement attendee")
        return inquiry

    # Active auto-resolved comparison: follow-up must be finished and the
    # replacement must appear in the current candidate ranking.
    if inquiry["status"] == COLLECTING:
        raise DomainError(409, "Follow-up questions are still open; identity is not yet resolved")
    require_candidate(conn, comparison_id, group_code, replacement)
    return inquiry
