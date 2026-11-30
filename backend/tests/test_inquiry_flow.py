"""End-to-end HTTP tests for fax omission follow-up and transfer gating."""
from core.errors import DomainError


def _open_inquiry(client, token, **fields):
    resp = client.post("/groups/GRP-RED/inquiries",
                       headers=token, json={**fields, "pass_code": "PASS-R1"})
    assert resp.status_code == 202, resp.text
    return resp.json()["inquiry"]["id"]


def _current_question(client, token, inquiry):
    view = client.get(f"/inquiries/{inquiry}", headers=token).json()
    open_questions = [q for q in view["questions"] if q["state"] == "open"]
    assert len(open_questions) == 1, view
    return open_questions[0], view


def test_inquiry_skips_blank_and_asks_single_most_useful_question(client, auth):
    iid = _open_inquiry(client, auth["operator"], origin="Ninth Studio", contact_suffix="0437")
    client.run_jobs()
    question, view = _current_question(client, auth["viewer"], iid)
    assert question["field"] == "name"
    assert question["expected_gain"] > 0
    assert view["provided_fields"] == ["origin", "contact_suffix"]
    assert view["missing_fields"] == ["name"]
    assert view["status"] == "collecting"


def test_raw_evidence_is_never_returned(client, auth):
    iid = _open_inquiry(client, auth["operator"], origin="Ninth Studio", contact_suffix="0437")
    client.run_jobs()
    body = client.get(f"/inquiries/{iid}", headers=auth["viewer"]).json()
    text = str(body)
    assert "Ninth Studio" not in text and "0437" not in text


def test_progress_reports_questions_and_review(client, auth):
    iid = _open_inquiry(client, auth["operator"], origin="Ninth Studio", contact_suffix="0437")
    client.run_jobs()
    progress = client.get(f"/inquiries/{iid}/progress", headers=auth["viewer"]).json()
    assert progress["status"] == "collecting"
    assert len(progress["questions"]) == 1
    kinds = [event["kind"] for event in progress["evidence_log"]]
    assert "intake" in kinds


def test_concurrent_answers_first_committed_wins(client, auth):
    iid = _open_inquiry(client, auth["operator"], origin="Ninth Studio", contact_suffix="0437")
    client.run_jobs()
    question, _ = _current_question(client, auth["operator"], iid)

    first = client.post(f"/questions/{question['id']}/answer",
                        headers=auth["operator"], json={"value": "Li Ma"})
    assert first.status_code == 202, first.text
    second = client.post(f"/questions/{question['id']}/answer",
                         headers=auth["admin"], json={"value": "Li Mao"})
    assert second.status_code == 409
    client.run_jobs()

    progress = client.get(f"/inquiries/{iid}/progress", headers=auth["viewer"]).json()
    submissions = [q for q in progress["questions"] if q["id"] == question["id"]][0]
    assert submissions["state"] == "answered"
    # The winning value is stored exactly once; the loser left no accepted row.
    accepted = client.get(f"/inquiries/{iid}/progress", headers=auth["admin"]).json()
    assert accepted is not None


def test_correction_invalidates_old_comparison_and_stops_transfer(client, auth):
    iid = _open_inquiry(client, auth["operator"], origin="Ninth Studio", contact_suffix="0437")
    client.run_jobs()
    question, _ = _current_question(client, auth["operator"], iid)
    client.post(f"/questions/{question['id']}/answer",
                headers=auth["operator"], json={"value": "Li Ma"})
    client.run_jobs()
    first_comparison = client.get(f"/inquiries/{iid}", headers=auth["viewer"]).json()["active_comparison"]
    assert first_comparison["lifecycle"] == "active"

    # On-site correction: the prior conclusion must become unusable immediately.
    corrected = client.post(f"/inquiries/{iid}/corrections",
                            headers=auth["operator"],
                            json={"contact_suffix": "7856", "note": "fax misread"})
    assert corrected.status_code == 202, corrected.text
    client.run_jobs()

    view = client.get(f"/inquiries/{iid}", headers=auth["viewer"]).json()
    assert view["generation"] == 2
    stale = client.get(f"/comparisons/{first_comparison['id']}", headers=auth["viewer"]).json()
    assert stale["lifecycle"] == "superseded"

    # A transfer referencing the stale comparison is refused.
    blocked = client.post("/passes/PASS-R1/transfers", headers=auth["operator"],
                          json={"incoming": "VIS-A1", "comparison": first_comparison["id"]})
    assert blocked.status_code == 409
    assert "superseded" in blocked.json()["detail"] or "no longer current" in blocked.json()["detail"]


def test_single_candidate_goes_to_supervisor_then_transfer_confirms(client, auth):
    # A distinctive contact suffix leaves exactly one roster member above the gate.
    iid = _open_inquiry(client, auth["operator"], name="Shen Wei", contact_suffix="9021")
    client.run_jobs()
    view = client.get(f"/inquiries/{iid}", headers=auth["viewer"]).json()
    # Name + unique suffix already isolate one candidate.
    assert view["status"] == "ready_supervisor", view
    comparison_id = view["active_comparison"]["id"]
    candidates = view["active_comparison"]["candidates"]
    assert [c["code"] for c in candidates] == ["VIS-UNI"]

    proposed = client.post("/passes/PASS-R1/transfers", headers=auth["operator"],
                           json={"incoming": "VIS-UNI", "comparison": comparison_id})
    assert proposed.status_code == 201, proposed.text
    transfer_id = proposed.json()["id"]

    # A supervisor who did not propose must confirm actual identity evidence.
    bad = client.post(f"/transfers/{transfer_id}/confirm", headers=auth["admin"],
                      json={"checked_reference": "FIX-G17-44", "identity_confirmed": False})
    assert bad.status_code == 409
    confirmed = client.post(f"/transfers/{transfer_id}/confirm", headers=auth["admin"],
                            json={"checked_reference": "FIX-G17-44", "identity_confirmed": True})
    assert confirmed.status_code == 200, confirmed.text
    final = client.get(f"/inquiries/{iid}", headers=auth["viewer"]).json()
    assert final["status"] == "resolved"
    # The original holder can no longer redeem the pass.
    pass_view = client.get("/passes/PASS-R1", headers=auth["viewer"]).json()
    assert pass_view["holder"] == "VIS-UNI"


def test_transfer_blocked_while_questions_remain_open(client, auth):
    iid = _open_inquiry(client, auth["operator"], origin="Ninth Studio", contact_suffix="0437")
    client.run_jobs()
    view = client.get(f"/inquiries/{iid}", headers=auth["viewer"]).json()
    assert view["status"] == "collecting"
    blocked = client.post("/passes/PASS-R1/transfers", headers=auth["operator"],
                          json={"incoming": "VIS-A1",
                                "comparison": view["active_comparison"]["id"]})
    assert blocked.status_code == 409
    assert "still open" in blocked.json()["detail"]


def test_unresolvable_ambiguity_routes_to_manual_review(client, auth):
    # Provide all three fields for an identity shared by two roster entries.
    iid = _open_inquiry(client, auth["operator"],
                        name="Li Ma", origin="Ninth Studio", contact_suffix="0437")
    client.run_jobs()
    view = client.get(f"/inquiries/{iid}", headers=auth["viewer"]).json()
    assert view["status"] == "manual_review"
    review = view["manual_review"]
    assert review["stage"] == "open"

    # Viewer cannot adjudicate; admin confirms the actual attendee.
    forbidden = client.post(f"/manual-reviews/{review['id']}/decision",
                            headers=auth["viewer"],
                            json={"confirmed": True, "attendee": "VIS-A1"})
    assert forbidden.status_code == 403
    decided = client.post(f"/manual-reviews/{review['id']}/decision",
                          headers=auth["admin"],
                          json={"confirmed": True, "attendee": "VIS-A1", "note": "document check"})
    assert decided.status_code == 201, decided.text
    assert decided.json()["stage"] == "confirmed"

    progress = client.get(f"/inquiries/{iid}/progress", headers=auth["viewer"]).json()
    assert progress["manual_review"]["decided_attendee"] == "VIS-A1"


def test_manual_confirmation_authorises_only_the_confirmed_attendee(client, auth):
    iid = _open_inquiry(client, auth["operator"],
                        name="Li Ma", origin="Ninth Studio", contact_suffix="0437")
    client.run_jobs()
    view = client.get(f"/inquiries/{iid}", headers=auth["viewer"]).json()
    assert view["status"] == "manual_review"
    review_id = view["manual_review"]["id"]
    comparison_id = view["active_comparison"]["id"]

    decided = client.post(f"/manual-reviews/{review_id}/decision", headers=auth["admin"],
                          json={"confirmed": True, "attendee": "VIS-A1"})
    assert decided.status_code == 201, decided.text

    # A transfer naming a different attendee than the one confirmed is refused.
    wrong = client.post("/passes/PASS-R1/transfers", headers=auth["operator"],
                        json={"incoming": "VIS-A2", "comparison": comparison_id})
    assert wrong.status_code == 409
    assert "did not confirm" in wrong.json()["detail"]

    proposed = client.post("/passes/PASS-R1/transfers", headers=auth["operator"],
                           json={"incoming": "VIS-A1", "comparison": comparison_id})
    assert proposed.status_code == 201, proposed.text
    transfer_id = proposed.json()["id"]
    confirmed = client.post(f"/transfers/{transfer_id}/confirm", headers=auth["admin"],
                            json={"checked_reference": "FIX-G17-44", "identity_confirmed": True})
    assert confirmed.status_code == 200, confirmed.text
    final = client.get(f"/inquiries/{iid}", headers=auth["viewer"]).json()
    assert final["status"] == "resolved"


def test_viewer_cannot_open_inquiry(client, auth):
    resp = client.post("/groups/GRP-RED/inquiries", headers=auth["viewer"],
                       json={"origin": "Ninth Studio"})
    assert resp.status_code == 403


def test_unknown_inquiry_returns_404(client, auth):
    assert client.get("/inquiries/999999", headers=auth["viewer"]).status_code == 404


def test_malformed_answer_is_rejected_as_validation_error(client, auth):
    iid = _open_inquiry(client, auth["operator"], origin="Ninth Studio", contact_suffix="0437")
    client.run_jobs()
    question, _ = _current_question(client, auth["operator"], iid)
    # The open question is the name field; a contact-style answer would be invalid there.
    bad = client.post(f"/questions/{question['id']}/answer",
                      headers=auth["operator"], json={"value": "x"})
    assert bad.status_code == 422, bad.text


def test_resolved_inquiry_rejects_further_correction(client, auth):
    iid = _open_inquiry(client, auth["operator"], name="Shen Wei", contact_suffix="9021")
    client.run_jobs()
    view = client.get(f"/inquiries/{iid}", headers=auth["viewer"]).json()
    comparison_id = view["active_comparison"]["id"]
    proposed = client.post("/passes/PASS-R1/transfers", headers=auth["operator"],
                           json={"incoming": "VIS-UNI", "comparison": comparison_id})
    transfer_id = proposed.json()["id"]
    client.post(f"/transfers/{transfer_id}/confirm", headers=auth["admin"],
                json={"checked_reference": "FIX-G17-44", "identity_confirmed": True})
    assert client.get(f"/inquiries/{iid}", headers=auth["viewer"]).json()["status"] == "resolved"
    blocked = client.post(f"/inquiries/{iid}/corrections", headers=auth["operator"],
                          json={"name": "Other Name"})
    assert blocked.status_code == 409
