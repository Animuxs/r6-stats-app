# Shared team workspace server (do it yourself)

The developers don't run this service, and the app never needs it. A team that wants a shared
online workspace in the browser edition deploys its own copy on its own free Cloudflare account
(see [Deployment](#deployment)) and shares that address with teammates. Teams that would rather
run no server share through the Windows app's **Sync & devices** folder instead.

This service uses Cloudflare Workers Free and D1, without Supabase, an identity provider,
or an email sender. It is a separate backend for the portable browser edition; the existing
Streamlit/desktop password-login databases do not synchronize with it yet.

## End-to-end encrypted: the server can't read a team's data

Everything a team shares is encrypted in the browser (`browser/team_crypto.js`) before it is
sent, so this service, the Cloudflare account it runs on, and whoever deploys it (the
developers included) never hold anything readable. For each workspace the database keeps only:

| Column | What it is | Why it can't be read |
| --- | --- | --- |
| `account` | SHA-256 of the team email, made in the browser | the address itself is never sent |
| `proof_hash`, `recovery_hash` | hashes of values derived from the PIN and recovery code | PBKDF2 (200,000 rounds) then HKDF: one branch is the proof, the other the key; the proof can't give the key |
| `key_pin`, `key_recovery` | the team's random 256-bit key, encrypted with the PIN and with the recovery code | AES-256-GCM, and the PIN (96 bits) and recovery code (192 bits) never leave the team's devices |
| `data` | the workspace: team name, matches, players, rosters, seasons, match-day notes and theme | compressed, then AES-256-GCM with the team key |

The PIN and recovery code are made in the browser from `crypto.getRandomValues`, not by the
server. Encryption is tied to the team (AES-GCM associated data), so a copy swapped between
teams or altered on the server fails to open instead of showing changed data. The service
refuses any workspace that isn't in this encrypted form. Recovery opens the team key with the
recovery code and locks it again under a new PIN and recovery code, signing out every device;
the data itself is never decrypted on the server. A team can delete its shared copy from the
server at any time (Team hub, **Delete the shared workspace from the server**).

The service stores nothing else about a visit. Rate limits count a SHA-256 of the visitor's IP
address for 15 minutes, then delete it, and expired sessions are deleted the same way. Request
logs and traces are turned off in `wrangler.jsonc`, and the one error log line holds no path,
address or body.

Because nobody but the team can open the data, nobody else can recover it either: lose both the
PIN and the recovery code and the shared copy is unreadable for good. Keep exported backups.

Any email address can make a workspace: school, personal or work, at any top-level domain
(captain@gmail.com, igl@team.gg, coach@csp.edu). The workspace belongs to that exact address,
so many teams can use one email provider. Email format is checked only, in the browser;
ownership and any school or league affiliation are never asked for or verified, and nothing is
sent to the address. The captain shares the team email and PIN privately. Roles describe
responsibilities, not access.

A browser that remembers a login keeps a 12-hour session token and the team key in its own
storage until then, never the PIN. Profiles, confirmed-player choices, rosters, seasons and
match-day planning are shared through explicit saves and refreshes. Each tab chooses its own
viewing identity. Old revisions are rejected, and failed saves remain exportable in memory.
Personal and demo workspaces stay separate. Workspace backups allowlist data fields and exclude
authentication/session/recovery fields; the private login backup is a separate deliberately
labeled download.

### Workspaces made before encryption

The first pilot stored workspaces readable (the `teams` table, migration 0001) and generated
their PINs on the server; it also grouped .edu addresses by domain (stored as `@csp.edu`). The
service no longer creates or saves those: it only lets their team sign in once with the old
email and PIN and **Move a workspace made before encryption**. The browser encrypts the
workspace, the service stores it as above, and in the same transaction deletes the readable
row and its sessions. The team gets a new PIN and recovery code, because the old ones were
known to the server. A maintainer who wants no readable workspace left at all can, after
giving teams time to move, run `DELETE FROM sessions; DELETE FROM teams;` on the database.

## Updating a server deployed before encryption

Apply migration 0002 (`npx wrangler d1 migrations apply r6-team-workspace --remote`), then deploy
again (below). Until then, that server still holds its workspaces readable. To shut one down
instead, `npx wrangler delete` removes the Worker and `npx wrangler d1 delete r6-team-workspace`
erases its database.

## Deployment

Use Node 22+ with npm. Stay on Workers Free; no paid plan or custom domain is needed.

    npx wrangler login --scopes account:read user:read workers:write workers_scripts:write d1:write
    npx wrangler d1 create r6-team-workspace

Put the returned database ID into wrangler.jsonc, then:

    npx wrangler d1 migrations apply r6-team-workspace --remote
    # First, from the repository root: .venv\Scripts\python browser/build.py
    npx wrangler deploy

The returned HTTPS workers.dev URL also serves the browser app. Set R6_TEAM_SERVER_URL
to that URL and rebuild browser/build.py before a follow-up deploy to prefill the connection.
Use that same URL in a downloaded browser edition's Team hub. Everyone uses
that same server. Create a team workspace, privately save the PIN/recovery download, then
sign in. On another computer sign in with the same team email plus that PIN. No real team
or credentials are preloaded. Do not upload local .wrangler state, account DBs or preview data.

## Local verification

    node test_worker.mjs
    npx wrangler d1 migrations apply r6-team-workspace --local
    npx wrangler dev --ip 127.0.0.1 --port 8787

The Node test uses SQLite with a D1-compatible adapter and the browser's own `team_crypto.js`.
It checks that after a team saves, a full dump of the database holds no email, team name, player
name, PIN, recovery code, key or session token; that unencrypted saves are refused and altered
data fails to open; and it covers isolation, stale revisions, expiry, logout, recovery and
rekeying, deletion, moving older workspaces (and erasing their readable copy), rate limits and
cleanup of expired rows. The browser flow (create, save, a teammate signing in, reload, recovery,
delete, moving an older workspace) was also run in Chromium against this worker.

## Limits and remaining work

A shared workspace is capped at 1.9 MB once compressed and encrypted, to stay below D1's row
limit. This is this service's limit, not the 5 GB account storage quota. Large replay collections
need chunked or per-match storage before broad release. A valid PIN grants equal access to
that team's data. An address can be used by anyone who types it: ownership is not checked.
There is no email-based PIN retrieval or reset, and no one, maintainers included, can open a
workspace whose PIN and recovery code are both lost.

Desktop/Streamlit migration, automatic league-selection saves, remote end-to-end checks,
public deployment, scaling, and the original handoff's release checks remain outstanding.
Keep version 1.6.3 and PR 31 in draft; do not merge or release yet.

Official limits: https://developers.cloudflare.com/d1/platform/pricing/
Workers Free: https://developers.cloudflare.com/workers/platform/pricing/
