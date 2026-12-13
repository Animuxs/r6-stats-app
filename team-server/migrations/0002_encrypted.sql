-- Shared workspaces are end-to-end encrypted (browser/team_crypto.js): the browser encrypts everything
-- before it's sent, so this database, and whoever runs it, holds only the values below and can't read
-- a team's email, name, PIN, recovery code, players or matches.
CREATE TABLE vaults (
 account TEXT PRIMARY KEY,      -- SHA-256 of the team email, made in the browser
 proof_hash TEXT NOT NULL,      -- hash of a value derived from the PIN; it can't decrypt anything
 recovery_hash TEXT NOT NULL,   -- the same for the recovery code
 key_pin TEXT NOT NULL,         -- the team key, encrypted in the browser with the PIN
 key_recovery TEXT NOT NULL,    -- the team key, encrypted in the browser with the recovery code
 data TEXT NOT NULL,            -- the workspace, compressed and encrypted in the browser
 revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE vault_sessions (
 token TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES vaults(account) ON DELETE CASCADE, expires INTEGER NOT NULL
);
CREATE INDEX vault_sessions_expiry ON vault_sessions(expires);
