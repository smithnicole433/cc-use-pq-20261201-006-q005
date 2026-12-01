CREATE TABLE IF NOT EXISTS site (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0, 1))
) STRICT;

CREATE TABLE IF NOT EXISTS staff (
    username TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    password TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0, 1)),
    epoch INTEGER NOT NULL DEFAULT 1 CHECK(epoch > 0),
    reset_required INTEGER NOT NULL DEFAULT 0 CHECK(reset_required IN (0, 1)),
    owner INTEGER NOT NULL DEFAULT 0 CHECK(owner IN (0, 1))
) STRICT;

CREATE UNIQUE INDEX IF NOT EXISTS single_owner ON staff(owner) WHERE owner = 1;

CREATE TABLE IF NOT EXISTS staff_assignment (
    username TEXT NOT NULL REFERENCES staff(username),
    site TEXT NOT NULL REFERENCES site(code),
    role TEXT NOT NULL CHECK(role IN ('clerk', 'reviewer')),
    PRIMARY KEY (username, site)
) STRICT;

CREATE TABLE IF NOT EXISTS member (
    member_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    badge TEXT UNIQUE NOT NULL,
    pin TEXT,
    epoch INTEGER NOT NULL DEFAULT 0 CHECK(epoch >= 0),
    held INTEGER NOT NULL DEFAULT 0 CHECK(held IN (0, 1) AND (held = 0 OR epoch > 0)),
    merged_into TEXT REFERENCES member(member_id),
    CHECK((epoch = 0) = (pin IS NULL)),
    CHECK(merged_into IS NULL OR merged_into <> member_id)
) STRICT;

CREATE INDEX IF NOT EXISTS members_merged_into ON member(merged_into) WHERE merged_into IS NOT NULL;

CREATE TABLE IF NOT EXISTS registration (
    member_id TEXT NOT NULL REFERENCES member(member_id),
    site TEXT NOT NULL REFERENCES site(code),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0, 1)),
    revision INTEGER NOT NULL DEFAULT 1 CHECK(revision >= 1),
    PRIMARY KEY (member_id, site)
) STRICT;

CREATE TABLE IF NOT EXISTS terminal (
    terminal_id TEXT PRIMARY KEY,
    site TEXT NOT NULL REFERENCES site(code),
    label TEXT NOT NULL,
    digest TEXT UNIQUE NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0, 1)),
    revision INTEGER NOT NULL DEFAULT 1 CHECK(revision > 0)
) STRICT;

CREATE TABLE IF NOT EXISTS staff_session (
    digest TEXT PRIMARY KEY,
    username TEXT NOT NULL REFERENCES staff(username),
    epoch INTEGER NOT NULL,
    started_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    ended_at INTEGER,
    end_reason TEXT
) STRICT;

CREATE INDEX IF NOT EXISTS staff_sessions_by_user ON staff_session(username) WHERE ended_at IS NULL;

CREATE TABLE IF NOT EXISTS member_session (
    digest TEXT PRIMARY KEY,
    receipt TEXT UNIQUE NOT NULL,
    member_id TEXT NOT NULL REFERENCES member(member_id),
    terminal_id TEXT NOT NULL REFERENCES terminal(terminal_id),
    site TEXT NOT NULL REFERENCES site(code),
    epoch INTEGER NOT NULL,
    registration_revision INTEGER NOT NULL,
    terminal_revision INTEGER NOT NULL,
    started_at INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    ended_at INTEGER,
    end_reason TEXT,
    FOREIGN KEY(member_id, site) REFERENCES registration(member_id, site)
) STRICT;

CREATE UNIQUE INDEX IF NOT EXISTS live_seat ON member_session(terminal_id) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS live_member_sessions ON member_session(member_id, site) WHERE ended_at IS NULL;
CREATE INDEX IF NOT EXISTS live_site_sessions ON member_session(site) WHERE ended_at IS NULL;

CREATE TABLE IF NOT EXISTS challenge (
    digest TEXT PRIMARY KEY,
    terminal_id TEXT NOT NULL REFERENCES terminal(terminal_id),
    terminal_revision INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    ended_at INTEGER
) STRICT;

CREATE UNIQUE INDEX IF NOT EXISTS live_challenge ON challenge(terminal_id) WHERE ended_at IS NULL;

CREATE TABLE IF NOT EXISTS permit (
    permit_id TEXT PRIMARY KEY,
    member_id TEXT NOT NULL REFERENCES member(member_id),
    site TEXT NOT NULL REFERENCES site(code),
    terminal_id TEXT NOT NULL REFERENCES terminal(terminal_id),
    terminal_revision INTEGER NOT NULL,
    registration_revision INTEGER NOT NULL,
    expected_epoch INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('initial', 'recovery')),
    reason TEXT NOT NULL,
    requested_by TEXT NOT NULL REFERENCES staff(username),
    reviewed_by TEXT REFERENCES staff(username),
    state TEXT NOT NULL CHECK(state IN ('submitted', 'approved', 'cancelled', 'collected', 'expired')),
    pickup_digest TEXT UNIQUE,
    failed_pickups INTEGER NOT NULL DEFAULT 0 CHECK(failed_pickups >= 0),
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    CHECK((state = 'approved') = (pickup_digest IS NOT NULL)),
    CHECK(reviewed_by IS NULL OR requested_by <> reviewed_by),
    FOREIGN KEY(member_id, site) REFERENCES registration(member_id, site)
) STRICT;

CREATE UNIQUE INDEX IF NOT EXISTS one_open_permit ON permit(member_id)
WHERE state IN ('submitted', 'approved');
CREATE INDEX IF NOT EXISTS open_permits_by_site ON permit(site, state, created_at, permit_id)
WHERE state IN ('submitted', 'approved');
CREATE INDEX IF NOT EXISTS open_permits_by_terminal ON permit(terminal_id)
WHERE state IN ('submitted', 'approved');

CREATE TABLE IF NOT EXISTS throttle (
    bucket TEXT NOT NULL,
    subject TEXT NOT NULL,
    window_start INTEGER NOT NULL,
    failures INTEGER NOT NULL CHECK(failures > 0),
    blocked_until INTEGER NOT NULL,
    PRIMARY KEY(bucket, subject)
) STRICT;

CREATE TABLE IF NOT EXISTS audit (
    sequence INTEGER PRIMARY KEY,
    occurred_at INTEGER NOT NULL,
    site TEXT REFERENCES site(code),
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    subject TEXT NOT NULL,
    outcome TEXT NOT NULL,
    detail TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS audit_site_sequence ON audit(site, sequence);
CREATE INDEX IF NOT EXISTS audit_subject_sequence ON audit(subject, sequence);

CREATE TABLE IF NOT EXISTS service_settings (
    setting TEXT PRIMARY KEY,
    value TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS intake (
    site TEXT NOT NULL,
    reference TEXT NOT NULL,
    member_id TEXT NOT NULL,
    submitted_name TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY(site, reference),
    UNIQUE(site, member_id),
    FOREIGN KEY(member_id, site) REFERENCES registration(member_id, site)
) STRICT;

CREATE TABLE IF NOT EXISTS merge_request (
    merge_id TEXT PRIMARY KEY,
    site TEXT NOT NULL REFERENCES site(code),
    member_id TEXT NOT NULL REFERENCES member(member_id),
    counterpart_id TEXT NOT NULL REFERENCES member(member_id),
    counterpart_site TEXT NOT NULL REFERENCES site(code),
    kept_member_id TEXT NOT NULL REFERENCES member(member_id),
    state TEXT NOT NULL CHECK(state IN ('proposed', 'confirmed', 'expired')),
    requested_by TEXT NOT NULL REFERENCES staff(username),
    confirmed_by TEXT REFERENCES staff(username),
    result TEXT,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    confirmed_at INTEGER,
    updated_at INTEGER NOT NULL,
    CHECK(member_id <> counterpart_id),
    CHECK(kept_member_id IN (member_id, counterpart_id)),
    CHECK((state = 'confirmed') = (confirmed_by IS NOT NULL)),
    CHECK((state = 'confirmed') = (confirmed_at IS NOT NULL)),
    CHECK((state = 'confirmed') = (result IS NOT NULL))
) STRICT;

CREATE INDEX IF NOT EXISTS merge_requests_by_site ON merge_request(site, state, merge_id);
CREATE INDEX IF NOT EXISTS merge_requests_by_counterpart ON merge_request(counterpart_site, state, merge_id);
