"""Concurrency and stale-generation guarantees at the transaction boundary."""
import threading

import psycopg
from psycopg.rows import dict_row

from core.config import DATABASE_URL
from core.db import transaction
from core.errors import DomainError
from domain import inquiries


def _make_inquiry(conn):
    body = inquiries.IntakeInquiry(origin="Ninth Studio", contact_suffix="0437")
    inquiry, _ = inquiries.open_inquiry(conn, "GRP-RED", body, "operator")
    return inquiry["id"]


def test_late_worker_result_is_discarded(seeded):
    with transaction() as conn:
        iid = _make_inquiry(conn)
    # Generation 0 job runs late, after a correction already moved to generation 1.
    with transaction() as conn:
        inquiries.correct_evidence(
            conn, iid, inquiries.Correction(contact_suffix="7856"), "operator")
    with transaction() as conn:
        stale = inquiries.recompute(conn, iid, 0)
    assert stale == {"inquiry": iid, "generation": 0, "stale": True}
    # The stale run wrote nothing and the active generation is still 1.
    with transaction() as conn:
        inquiry = inquiries.get(conn, iid)
        assert inquiry["generation"] == 1
        comparisons = conn.execute(
            "SELECT generation, lifecycle FROM admission_comparisons WHERE inquiry=%s ORDER BY id",
            (iid,)).fetchall()
        assert all(row["generation"] != 0 for row in comparisons)


def test_parallel_answers_only_one_wins(seeded):
    with transaction() as conn:
        iid = _make_inquiry(conn)
        inquiries.recompute(conn, iid, 0)
        question = conn.execute(
            "SELECT id FROM followup_questions WHERE inquiry=%s AND state='open'", (iid,)).fetchone()
        qid = question["id"]

    barrier = threading.Barrier(2)
    outcomes = []

    def answer(actor, value):
        try:
            with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
                with conn.transaction():
                    barrier.wait()
                    inquiries.submit_answer(
                        conn, qid, inquiries.FollowupAnswer(value=value), actor)
            outcomes.append((actor, "accepted"))
        except DomainError as exc:
            outcomes.append((actor, exc.detail))

    t1 = threading.Thread(target=answer, args=("clerk-1", "Li Ma"))
    t2 = threading.Thread(target=answer, args=("clerk-2", "Li Mao"))
    t1.start(); t2.start(); t1.join(); t2.join()

    assert sorted(actor for actor, _ in outcomes) == ["clerk-1", "clerk-2"]
    assert sum(1 for _, result in outcomes if result == "accepted") == 1
    with transaction() as conn:
        winning = conn.execute(
            "SELECT count(*) n FROM question_submissions WHERE question=%s AND accepted", (qid,)).fetchone()
        assert winning["n"] == 1
        stored = inquiries.get(conn, iid)
        assert stored["received_name"] in {"Li Ma", "Li Mao"}

    # A later duplicate against the now-answered question is refused and logged.
    with transaction() as conn:
        try:
            inquiries.submit_answer(conn, qid, inquiries.FollowupAnswer(value="Li Mao"), "clerk-3")
            raise AssertionError("duplicate answer should be rejected")
        except DomainError as exc:
            assert exc.status == 409
        rows = conn.execute(
            "SELECT accepted, actor FROM question_submissions WHERE question=%s ORDER BY id",
            (qid,)).fetchall()
        assert [row["accepted"] for row in rows] == [True, False]
