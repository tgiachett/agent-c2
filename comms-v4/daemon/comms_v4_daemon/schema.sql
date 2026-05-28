PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS agents (
    id              TEXT PRIMARY KEY,
    display_name    TEXT NOT NULL,
    role            TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('active','idle','blocked','pending','done','unused')),
    current_task    TEXT REFERENCES tasks(id) ON DELETE SET NULL,
    last_seen       INTEGER,
    created_at      INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS territories (
    id              TEXT PRIMARY KEY,
    display_name    TEXT NOT NULL,
    domain          TEXT NOT NULL,
    svg_path        TEXT,
    centroid_x      REAL,
    centroid_y      REAL,
    state           TEXT NOT NULL DEFAULT 'unconquered'
                    CHECK (state IN ('unconquered','partial','conquered','needs_remediation')),
    notes           TEXT
);

CREATE TABLE IF NOT EXISTS tasks (
    id              TEXT PRIMARY KEY,
    title           TEXT NOT NULL,
    brief_path      TEXT,
    state           TEXT NOT NULL DEFAULT 'todo'
                    CHECK (state IN ('todo','in_progress','blocked','done','needs_remediation','superseded')),
    assigned_to     TEXT REFERENCES agents(id) ON DELETE SET NULL,
    territory_id    TEXT REFERENCES territories(id) ON DELETE SET NULL,
    priority        TEXT NOT NULL DEFAULT 'normal'
                    CHECK (priority IN ('low','normal','high','critical')),
    evidence        TEXT,
    created_at      INTEGER NOT NULL,
    updated_at      INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS task_dependencies (
    task_id         TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    depends_on      TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    PRIMARY KEY (task_id, depends_on)
);

CREATE TABLE IF NOT EXISTS messages (
    id              TEXT PRIMARY KEY,
    from_agent      TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    to_agent        TEXT REFERENCES agents(id) ON DELETE SET NULL,
    task_id         TEXT REFERENCES tasks(id) ON DELETE SET NULL,
    re_message_id   TEXT REFERENCES messages(id) ON DELETE SET NULL,
    subject         TEXT NOT NULL,
    body            TEXT NOT NULL,
    priority        TEXT NOT NULL DEFAULT 'normal'
                    CHECK (priority IN ('low','normal','high')),
    status          TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open','answered','resolved')),
    verbosity       TEXT NOT NULL DEFAULT 'terse'
                    CHECK (verbosity IN ('terse','normal','verbose')),
    created_at      INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_to ON messages(to_agent, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(re_message_id);

CREATE TABLE IF NOT EXISTS status_events (
    id              TEXT PRIMARY KEY,
    agent_id        TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
    from_state      TEXT NOT NULL,
    to_state        TEXT NOT NULL,
    task_id         TEXT REFERENCES tasks(id) ON DELETE SET NULL,
    note            TEXT,
    created_at      INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_status_events_agent ON status_events(agent_id, created_at DESC);

CREATE TABLE IF NOT EXISTS tickets (
    id              TEXT PRIMARY KEY,
    type            TEXT NOT NULL
                    CHECK (type IN ('bug','feat','perf','audit','spec','hardening','diagnostic','cleanup','ops')),
    priority        TEXT NOT NULL DEFAULT 'P2'
                    CHECK (priority IN ('P0','P1','P2','P3')),
    status          TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open','claimed','in-progress','review','blocked','done','refuted','wontfix')),
    assignee        TEXT NOT NULL DEFAULT 'unassigned',
    queue           TEXT NOT NULL DEFAULT 'orchestrator-route',
    parent_id       TEXT REFERENCES tickets(id) ON DELETE SET NULL,
    title           TEXT NOT NULL,
    body_md         TEXT NOT NULL DEFAULT '',
    acceptance      TEXT NOT NULL DEFAULT '',
    created_by      TEXT NOT NULL DEFAULT 'unknown',
    created_at      INTEGER NOT NULL,
    updated_at      INTEGER NOT NULL,
    closeout_ref    TEXT NOT NULL DEFAULT '',
    blocked_reason  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS ticket_dependencies (
    ticket_id           TEXT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    blocked_by_ticket_id TEXT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    PRIMARY KEY (ticket_id, blocked_by_ticket_id)
);

CREATE TABLE IF NOT EXISTS ticket_code_surfaces (
    ticket_id       TEXT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    path_glob       TEXT NOT NULL,
    PRIMARY KEY (ticket_id, path_glob)
);

CREATE TABLE IF NOT EXISTS ticket_status_transitions (
    id              TEXT PRIMARY KEY,
    ticket_id       TEXT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    from_status     TEXT,
    to_status       TEXT NOT NULL,
    agent           TEXT NOT NULL DEFAULT 'unknown',
    reason          TEXT NOT NULL DEFAULT '',
    created_at      INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS ticket_commits (
    ticket_id       TEXT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    sha             TEXT NOT NULL,
    PRIMARY KEY (ticket_id, sha)
);

CREATE TABLE IF NOT EXISTS ticket_labels (
    ticket_id       TEXT NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    label           TEXT NOT NULL,
    PRIMARY KEY (ticket_id, label)
);

CREATE INDEX IF NOT EXISTS idx_tickets_queue ON tickets(queue, priority, status);
CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status);
CREATE INDEX IF NOT EXISTS idx_ticket_dependencies_dep ON ticket_dependencies(blocked_by_ticket_id);
