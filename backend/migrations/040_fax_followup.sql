-- Fax omission follow-up: one missing question at a time, first answer wins,
-- every new answer or on-site correction invalidates prior comparisons.
CREATE TABLE fax_inquiries (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    show_group text NOT NULL REFERENCES show_groups(code),
    pass_code text REFERENCES admission_passes(code),
    received_name text,
    received_origin text,
    received_contact_suffix text,
    status text NOT NULL DEFAULT 'collecting'
      CHECK (status IN ('collecting', 'ready_supervisor', 'manual_review', 'resolved')),
    generation int NOT NULL DEFAULT 0 CHECK (generation >= 0),
    active_comparison bigint NULL REFERENCES admission_comparisons(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (
        received_name IS NOT NULL
        OR received_origin IS NOT NULL
        OR received_contact_suffix IS NOT NULL
    ),
    CHECK (received_contact_suffix IS NULL OR received_contact_suffix ~ '^[0-9]{4}$')
);

CREATE TABLE followup_questions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    inquiry bigint NOT NULL REFERENCES fax_inquiries(id),
    field text NOT NULL CHECK (field IN ('name', 'origin', 'contact_suffix')),
    generation int NOT NULL CHECK (generation >= 0),
    state text NOT NULL DEFAULT 'open'
      CHECK (state IN ('open', 'answered', 'voided')),
    expected_gain numeric,
    created_at timestamptz NOT NULL DEFAULT now(),
    answered_at timestamptz,
    UNIQUE (inquiry, generation)
);
CREATE INDEX open_questions ON followup_questions(inquiry) WHERE state = 'open';

CREATE TABLE question_submissions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    question bigint NOT NULL REFERENCES followup_questions(id),
    inquiry bigint NOT NULL REFERENCES fax_inquiries(id),
    field text NOT NULL CHECK (field IN ('name', 'origin', 'contact_suffix')),
    accepted boolean NOT NULL,
    actor text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
-- Hard guarantee that a question receives at most one winning answer.
CREATE UNIQUE INDEX one_winning_submission
    ON question_submissions(question) WHERE accepted;
CREATE INDEX submissions_by_inquiry ON question_submissions(inquiry, id);

CREATE TABLE inquiry_evidence_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    inquiry bigint NOT NULL REFERENCES fax_inquiries(id),
    generation int NOT NULL,
    kind text NOT NULL CHECK (kind IN ('intake', 'answer', 'correction', 'recompute',
                                       'manual_decision', 'resolution')),
    field text NULL CHECK (field IS NULL OR field IN ('name', 'origin', 'contact_suffix')),
    actor text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX evidence_log_by_inquiry ON inquiry_evidence_log(inquiry, id);

CREATE TABLE manual_reviews (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    inquiry bigint NOT NULL REFERENCES fax_inquiries(id),
    show_group text NOT NULL REFERENCES show_groups(code),
    reason text NOT NULL,
    stage text NOT NULL DEFAULT 'open'
      CHECK (stage IN ('open', 'confirmed', 'rejected', 'superseded')),
    decided_attendee text NULL REFERENCES attendees(code),
    reviewer text NULL,
    decision_note text,
    created_at timestamptz NOT NULL DEFAULT now(),
    decided_at timestamptz
);
CREATE UNIQUE INDEX one_open_manual_review ON manual_reviews(inquiry) WHERE stage = 'open';

ALTER TABLE fax_inquiries
    ADD COLUMN manual_review bigint NULL REFERENCES manual_reviews(id);

-- Comparisons produced for a fax inquiry carry a generation and a lifecycle so
-- stale conclusions can never authorise a name change after newer evidence.
ALTER TABLE admission_comparisons
    ADD COLUMN inquiry bigint NULL REFERENCES fax_inquiries(id),
    ADD COLUMN generation int NULL CHECK (generation IS NULL OR generation >= 0),
    ADD COLUMN lifecycle text NOT NULL DEFAULT 'active'
      CHECK (lifecycle IN ('active', 'superseded', 'manual')),
    ADD COLUMN superseded_by bigint NULL REFERENCES admission_comparisons(id);
CREATE INDEX comparisons_by_inquiry ON admission_comparisons(inquiry, id);
