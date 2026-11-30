"""Fax omission follow-up driven by the same-group Fellegi–Sunter comparison.

Only the single question expected to separate identities is open at a time.
Two clerks answering the same question race: the first committed answer wins
and later submissions are rejected. Any new answer or on-site correction
invalidates the previous comparison (its generation is superseded) and a fresh
comparison is queued; a stale worker result is discarded without writing.
"""
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from core.errors import DomainError
from core.jobs import enqueue
from domain import record_linkage, rosters
from domain.comparison_fields import FIELD_NAMES, PartialClaim

QUESTIONABLE = "manual_review"
SUPERVISOR = "ready_supervisor"
COLLECTING = "collecting"
RESOLVED = "resolved"


class IntakeInquiry(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=80)
    origin: str | None = Field(default=None, min_length=2, max_length=60)
    contact_suffix: str | None = Field(default=None, pattern=r"^[0-9]{4}$")
    pass_code: str | None = Field(default=None, pattern=r"^[A-Z0-9-]{3,30}$")


class FollowupAnswer(BaseModel):
    value: str = Field(min_length=1, max_length=80)


class Correction(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=80)
    origin: str | None = Field(default=None, min_length=2, max_length=60)
    contact_suffix: str | None = Field(default=None, pattern=r"^[0-9]{4}$")
    note: str | None = Field(default=None, max_length=200)


class ManualDecision(BaseModel):
    confirmed: bool
    attendee: str | None = Field(default=None, pattern=r"^[A-Z0-9-]{3,30}$")
    note: str | None = Field(default=None, max_length=200)


# --------------------------------------------------------------------------- #
# Lookups
# --------------------------------------------------------------------------- #
def get(conn, ident, *, lock=False):
    row = conn.execute(
        "SELECT * FROM fax_inquiries WHERE id=%s" + (" FOR UPDATE" if lock else ""), (ident,),
    ).fetchone()
    if row is None:
        raise DomainError(404, "Fax inquiry not found")
    return row


def _question(conn, ident, *, lock=False):
    row = conn.execute(
        "SELECT * FROM followup_questions WHERE id=%s" + (" FOR UPDATE" if lock else ""), (ident,),
    ).fetchone()
    if row is None:
        raise DomainError(404, "Follow-up question not found")
    return row


def get_question(conn, ident):
    return _question(conn, ident)


def get_manual(conn, ident):
    row = conn.execute("SELECT * FROM manual_reviews WHERE id=%s", (ident,)).fetchone()
    if row is None:
        raise DomainError(404, "Manual review not found")
    return row


def _claim(row) -> PartialClaim:
    return PartialClaim(
        name=row["received_name"], origin=row["received_origin"],
        contact_suffix=row["received_contact_suffix"],
    )


def _log(conn, inquiry, generation, kind, actor, field=None, detail=None):
    conn.execute(
        "INSERT INTO inquiry_evidence_log(inquiry,generation,kind,field,actor,detail) "
        "VALUES (%s,%s,%s,%s,%s,%s)",
        (inquiry, generation, kind, field, actor, Jsonb(detail or {})),
    )


def _touch(conn, ident):
    conn.execute("UPDATE fax_inquiries SET updated_at=now() WHERE id=%s", (ident,))


# --------------------------------------------------------------------------- #
# Intake, answers and corrections
# --------------------------------------------------------------------------- #
def open_inquiry(conn, group_code, body: IntakeInquiry, actor):
    rosters.group(conn, group_code)
    if body.pass_code is not None:
        ticket = conn.execute(
            "SELECT code FROM admission_passes WHERE code=%s AND show_group=%s",
            (body.pass_code, group_code),
        ).fetchone()
        if ticket is None:
            raise DomainError(409, "Referenced pass does not belong to this group")
    row = conn.execute(
        "INSERT INTO fax_inquiries(show_group,pass_code,received_name,received_origin,"
        "received_contact_suffix,generation) VALUES (%s,%s,%s,%s,%s,0) RETURNING *",
        (group_code, body.pass_code, body.name, body.origin, body.contact_suffix),
    ).fetchone()
    _log(conn, row["id"], 0, "intake", actor, detail={"provided": list(_claim(row).provided())})
    job = enqueue(conn, "inquiry_recompute", {"inquiry": row["id"], "generation": 0})
    _touch(conn, row["id"])
    return row, job


def submit_answer(conn, question_id, body: FollowupAnswer, actor):
    question = _question(conn, question_id, lock=True)
    inquiry = get(conn, question["inquiry"], lock=True)
    if inquiry["status"] not in (COLLECTING,):
        raise DomainError(409, "Inquiry is no longer accepting follow-up answers")
    if question["state"] != "open":
        # First committed answer already won; this late duplicate is not accepted.
        conn.execute(
            "INSERT INTO question_submissions(question,inquiry,field,accepted,actor) "
            "VALUES (%s,%s,%s,false,%s)",
            (question_id, inquiry["id"], question["field"], actor),
        )
        raise DomainError(409, "An answer was already accepted for this question")
    generation = inquiry["generation"] + 1
    if question["generation"] != inquiry["generation"]:
        raise DomainError(409, "Question belongs to a superseded comparison generation")
    # Validate through the same field constraints used at intake.
    try:
        PartialClaim(**{question["field"]: body.value})
    except ValueError as exc:
        raise DomainError(422, f"Answer does not match the {question['field']} field format") from exc
    column = _column(question["field"])
    conn.execute(f"UPDATE fax_inquiries SET {column}=%s, generation=%s WHERE id=%s",
                 (body.value, generation, inquiry["id"]))
    conn.execute(
        "UPDATE followup_questions SET state='answered', answered_at=now() WHERE id=%s",
        (question_id,),
    )
    conn.execute(
        "INSERT INTO question_submissions(question,inquiry,field,accepted,actor) "
        "VALUES (%s,%s,%s,true,%s)",
        (question_id, inquiry["id"], question["field"], actor),
    )
    _log(conn, inquiry["id"], generation, "answer", actor, field=question["field"])
    job = enqueue(conn, "inquiry_recompute", {"inquiry": inquiry["id"], "generation": generation})
    _touch(conn, inquiry["id"])
    return get(conn, inquiry["id"]), job


def correct_evidence(conn, ident, body: Correction, actor):
    inquiry = get(conn, ident, lock=True)
    if inquiry["status"] == RESOLVED:
        raise DomainError(409, "A resolved inquiry cannot be corrected; open a new inquiry")
    changes = {field: getattr(body, field) for field in FIELD_NAMES if getattr(body, field) is not None}
    if not changes:
        raise DomainError(422, "A correction must supply at least one field")
    for field, value in changes.items():
        if inquiry[_column(field)] is None:
            raise DomainError(409, "Only an already collected field can be corrected")
        if inquiry[_column(field)] == value:
            raise DomainError(409, "Corrected value matches the evidence already on file")
    # Existing questions and the comparison they relied on are now invalid.
    conn.execute(
        "UPDATE followup_questions SET state='voided' WHERE inquiry=%s AND state='open'", (ident,),
    )
    generation = inquiry["generation"] + 1
    for field, value in changes.items():
        conn.execute(f"UPDATE fax_inquiries SET {_column(field)}=%s WHERE id=%s", (value, ident))
        _log(conn, ident, generation, "correction", actor, field=field,
             detail={"note": body.note})
    conn.execute("UPDATE fax_inquiries SET generation=%s WHERE id=%s", (generation, ident))
    job = enqueue(conn, "inquiry_recompute", {"inquiry": ident, "generation": generation})
    _touch(conn, ident)
    return get(conn, ident), job


def _column(field):
    return {
        "name": "received_name", "origin": "received_origin",
        "contact_suffix": "received_contact_suffix",
    }[field]


# --------------------------------------------------------------------------- #
# Worker: recompute a generation
# --------------------------------------------------------------------------- #
def recompute(conn, ident, expected_generation):
    inquiry = get(conn, ident, lock=True)
    if inquiry["status"] == RESOLVED:
        return {"inquiry": ident, "generation": expected_generation, "stale": True}
    if inquiry["generation"] != expected_generation:
        # A newer answer/correction already superseded this job; the late result
        # must not overwrite the current conclusion.
        return {"inquiry": ident, "generation": expected_generation, "stale": True}
    claim = _claim(inquiry)
    people = conn.execute(
        "SELECT code, name, origin, contact_suffix FROM attendees "
        "WHERE show_group=%s AND eligible ORDER BY code",
        (inquiry["show_group"],),
    ).fetchall()
    history = conn.execute("SELECT * FROM linkage_history ORDER BY code").fetchall()
    ranking, fingerprint, _all = record_linkage.partial_select(claim, people, history)
    generation = inquiry["generation"]

    previous = inquiry["active_comparison"]
    comparison = conn.execute(
        "INSERT INTO admission_comparisons(show_group,submitted_evidence,candidates,"
        "sample_count,source_digest,inquiry,generation,lifecycle) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,'active') RETURNING *",
        (inquiry["show_group"],
         Jsonb({"provided": list(claim.provided()), "agreement_field_count": len(claim.provided())}),
         Jsonb(ranking), len(history), fingerprint, ident, generation),
    ).fetchone()
    if previous is not None:
        conn.execute(
            "UPDATE admission_comparisons SET lifecycle='superseded', superseded_by=%s WHERE id=%s",
            (comparison["id"], previous),
        )

    open_question = None
    if len(ranking) <= 1:
        status = SUPERVISOR if ranking else QUESTIONABLE
        reason = "single_candidate" if ranking else "no_candidate_above_gate"
    else:
        options = record_linkage.expected_information_gain(claim, people, history)
        if not options:
            # Every field is known yet identities remain tied: no question left.
            status, reason = QUESTIONABLE, "all_fields_known_ambiguous"
        else:
            best = options[0]
            status, reason = COLLECTING, "question_pending"
            open_question = conn.execute(
                "INSERT INTO followup_questions(inquiry,field,generation,state,expected_gain) "
                "VALUES (%s,%s,%s,'open',%s) RETURNING *",
                (ident, best["field"], generation, best["expected_gain"]),
            ).fetchone()

    if status != COLLECTING:
        # Defensive: no question may remain open once identity is decided or escalated.
        conn.execute(
            "UPDATE followup_questions SET state='voided' WHERE inquiry=%s AND state='open'", (ident,),
        )

    manual_id = inquiry["manual_review"]
    if status == QUESTIONABLE:
        if manual_id is None:
            review = conn.execute(
                "INSERT INTO manual_reviews(inquiry,show_group,reason,stage) "
                "VALUES (%s,%s,%s,'open') RETURNING *",
                (ident, inquiry["show_group"], reason),
            ).fetchone()
            manual_id = review["id"]
        else:
            conn.execute(
                "UPDATE manual_reviews SET stage='open', decided_attendee=NULL, reviewer=NULL, "
                "decision_note=NULL, decided_at=NULL, reason=%s WHERE id=%s",
                (reason, manual_id),
            )
    elif manual_id is not None:
        # New evidence resolved the ambiguity before a human decided.
        conn.execute("UPDATE manual_reviews SET stage='superseded' WHERE id=%s", (manual_id,))
        manual_id = None

    conn.execute(
        "UPDATE fax_inquiries SET status=%s, active_comparison=%s, manual_review=%s, updated_at=now() "
        "WHERE id=%s",
        (status, comparison["id"], manual_id, ident),
    )
    _log(conn, ident, generation, "recompute", "worker",
         detail={"comparison": comparison["id"], "status": status, "reason": reason,
                 "plausible_candidates": len(ranking)})
    return {
        "inquiry": ident, "generation": generation, "stale": False, "status": status,
        "comparison": comparison["id"], "question": open_question["id"] if open_question else None,
        "manual_review": manual_id,
    }


def resolve_from_transfer(conn, ident, actor):
    inquiry = get(conn, ident, lock=True)
    if inquiry["status"] == RESOLVED:
        return inquiry
    conn.execute("UPDATE fax_inquiries SET status=%s, updated_at=now() WHERE id=%s",
                 (RESOLVED, ident))
    _log(conn, ident, inquiry["generation"], "resolution", actor)
    return get(conn, ident)


# --------------------------------------------------------------------------- #
# Manual adjudication
# --------------------------------------------------------------------------- #
def decide_manual(conn, review_id, body: ManualDecision, actor):
    review = conn.execute("SELECT * FROM manual_reviews WHERE id=%s FOR UPDATE", (review_id,)).fetchone()
    if review is None:
        raise DomainError(404, "Manual review not found")
    if review["stage"] != "open":
        raise DomainError(409, "Manual review is already decided")
    inquiry = get(conn, review["inquiry"], lock=True)
    attendee = None
    if body.confirmed:
        if not body.attendee:
            raise DomainError(422, "A confirmed manual review must name the attendee")
        attendee = rosters.attendee(conn, body.attendee)
        if attendee["show_group"] != inquiry["show_group"] or not attendee["eligible"]:
            raise DomainError(409, "Attendee is not eligible within this group")
        stage = "confirmed"
        conn.execute(
            "UPDATE admission_comparisons SET lifecycle='manual' WHERE id=%s",
            (inquiry["active_comparison"],),
        )
    else:
        stage = "rejected"
    conn.execute(
        "UPDATE manual_reviews SET stage=%s, decided_attendee=%s, reviewer=%s, decision_note=%s, "
        "decided_at=now() WHERE id=%s",
        (stage, body.attendee if body.confirmed else None, actor, body.note, review_id),
    )
    _log(conn, inquiry["id"], inquiry["generation"], "manual_decision", actor,
         detail={"manual_review": review_id, "stage": stage})
    _touch(conn, inquiry["id"])
    return get_manual(conn, review_id)


# --------------------------------------------------------------------------- #
# Read models (raw evidence is never returned to readers)
# --------------------------------------------------------------------------- #
def public_view(conn, ident):
    inquiry = get(conn, ident)
    questions = conn.execute(
        "SELECT id,field,generation,state,expected_gain,created_at,answered_at "
        "FROM followup_questions WHERE inquiry=%s ORDER BY id", (ident,),
    ).fetchall()
    review = None
    if inquiry["manual_review"] is not None:
        review = conn.execute(
            "SELECT id,reason,stage,decided_attendee,reviewer,decision_note,created_at,decided_at "
            "FROM manual_reviews WHERE id=%s", (inquiry["manual_review"],),
        ).fetchone()
    comparison = None
    if inquiry["active_comparison"] is not None:
        comparison = conn.execute(
            "SELECT id,candidates,sample_count,source_digest,lifecycle,generation "
            "FROM admission_comparisons WHERE id=%s", (inquiry["active_comparison"],),
        ).fetchone()
    return {
        "id": inquiry["id"],
        "show_group": inquiry["show_group"],
        "pass_code": inquiry["pass_code"],
        "status": inquiry["status"],
        "generation": inquiry["generation"],
        "provided_fields": list(_claim(inquiry).provided()),
        "missing_fields": [field for field in FIELD_NAMES if getattr(_claim(inquiry), field) is None],
        "active_comparison": comparison,
        "manual_review": review,
        "questions": questions,
        "created_at": inquiry["created_at"],
        "updated_at": inquiry["updated_at"],
    }


def progress(conn, ident):
    """Follow-up question progress plus the latest review conclusion."""
    inquiry = get(conn, ident)
    questions = conn.execute(
        "SELECT id,field,generation,state,expected_gain,created_at,answered_at "
        "FROM followup_questions WHERE inquiry=%s ORDER BY id", (ident,),
    ).fetchall()
    log = conn.execute(
        "SELECT id,generation,kind,field,actor,created_at FROM inquiry_evidence_log "
        "WHERE inquiry=%s ORDER BY id", (ident,),
    ).fetchall()
    review = None
    if inquiry["manual_review"] is not None:
        review = get_manual(conn, inquiry["manual_review"])
    return {
        "inquiry": ident,
        "status": inquiry["status"],
        "generation": inquiry["generation"],
        "questions": questions,
        "manual_review": review,
        "evidence_log": log,
    }
