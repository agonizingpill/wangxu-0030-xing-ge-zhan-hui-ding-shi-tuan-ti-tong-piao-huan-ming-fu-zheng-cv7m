"""Fax omission follow-up: intake, one-question-at-a-time answers, corrections."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain import inquiries

router = APIRouter(tags=["Fax follow-up"])


@router.post("/groups/{group}/inquiries", status_code=202)
def open_inquiry(group: str, body: inquiries.IntakeInquiry, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        inquiry, job = inquiries.open_inquiry(conn, group, body, actor["username"])
        return {"inquiry": inquiry, "job": {"id": job["id"], "kind": job["kind"], "status": job["status"]}}


@router.get("/inquiries/{ident}")
def inquiry_detail(ident: int, _actor=Depends(allow())):
    with transaction() as conn:
        return inquiries.public_view(conn, ident)


@router.get("/inquiries/{ident}/progress")
def inquiry_progress(ident: int, _actor=Depends(allow())):
    with transaction() as conn:
        return inquiries.progress(conn, ident)


@router.post("/questions/{question}/answer", status_code=202)
def answer_question(question: int, body: inquiries.FollowupAnswer,
                    actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        inquiry, job = inquiries.submit_answer(conn, question, body, actor["username"])
        return {"inquiry": inquiry, "job": {"id": job["id"], "kind": job["kind"], "status": job["status"]}}


@router.get("/questions/{question}")
def question_detail(question: int, _actor=Depends(allow())):
    with transaction() as conn:
        return inquiries.get_question(conn, question)


@router.post("/inquiries/{ident}/corrections", status_code=202)
def correct(ident: int, body: inquiries.Correction, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        inquiry, job = inquiries.correct_evidence(conn, ident, body, actor["username"])
        return {"inquiry": inquiry, "job": {"id": job["id"], "kind": job["kind"], "status": job["status"]}}


@router.post("/manual-reviews/{review}/decision", status_code=201)
def manual_decision(review: int, body: inquiries.ManualDecision, actor=Depends(allow("admin"))):
    with transaction() as conn:
        return inquiries.decide_manual(conn, review, body, actor["username"])


@router.get("/manual-reviews/{review}")
def manual_detail(review: int, _actor=Depends(allow())):
    with transaction() as conn:
        return inquiries.get_manual(conn, review)
