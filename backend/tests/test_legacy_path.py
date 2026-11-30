"""Regression: the legacy full-evidence comparison and transfer still work."""


def test_legacy_full_evidence_comparison_and_transfer(client, auth):
    # Queue the original three-field comparison (no fax inquiry attached).
    queued = client.post(
        "/groups/GRP-RED/comparisons", headers=auth["operator"],
        json={"name": "Shen Wei", "origin": "East Studio", "contact_suffix": "9021"},
    )
    assert queued.status_code == 202, queued.text
    client.run_jobs()
    job_id = queued.json()["id"]
    job = client.get(f"/jobs/{job_id}", headers=auth["viewer"]).json()
    assert job["status"] == "succeeded"
    comparison_id = job["result"]["id"]

    comparison = client.get(f"/comparisons/{comparison_id}", headers=auth["viewer"]).json()
    assert comparison["inquiry"] is None
    assert comparison["lifecycle"] == "active"
    assert [c["code"] for c in comparison["candidates"]] == ["VIS-UNI"]

    proposed = client.post("/passes/PASS-R1/transfers", headers=auth["operator"],
                           json={"incoming": "VIS-UNI", "comparison": comparison_id})
    assert proposed.status_code == 201, proposed.text
    transfer_id = proposed.json()["id"]
    confirmed = client.post(f"/transfers/{transfer_id}/confirm", headers=auth["admin"],
                            json={"checked_reference": "FIX-G17-44", "identity_confirmed": True})
    assert confirmed.status_code == 200, confirmed.text
    assert client.get("/passes/PASS-R1", headers=auth["viewer"]).json()["holder"] == "VIS-UNI"
