# One library on every device

The goal: someone using the app on more than one PC (a desktop, a laptop, the team's PC) keeps
one collection of matches, instead of starting from scratch on each. Anyone can do it, whatever
scene they play in: collegiate, high school, amateur, pro or none. No school email, league or
other affiliation is needed. Their data stays theirs: the developers can't read it.

## What's built

**Sync & devices** (`scripts/devices.py`, `scripts/library_sync.py`, `StatsDB.library` and
`StatsDB.merge_library` in `scripts/stats_db.py`).

- **A library** is everything in the stats that's the user's to keep: confirmed matches (with the
  players picked), notes and video links, match types, stages and leagues, built teams and goals.
- **Every change is stamped** (`sync_stamps`: kind, key, UTC time, removed). Merging keeps the
  newest of each record:
  - of two copies of a match, the one with more rounds wins first, since a match being played
    gains rounds;
  - removals are kept as tombstones, so a removed match doesn't come back from another PC;
  - exact ties go to the copy with more players, then the larger value;
  - merges are idempotent and order-free, so every PC that merged the same libraries ends up
    the same.
- **Library files** (`.r6library`) are compressed JSON, then encrypted (`scripts/library_crypto.py`):
  - AES-256-GCM, with the header and nonce as associated data, so a changed or truncated file is
    turned down before any of it is parsed.
  - A sync folder's files use the folder key: 32 random bytes, kept in `library.key` locked with
    the sync passphrase (scrypt n=2^17, r=8, p=1, then AES-256-GCM). Each PC asks for the
    passphrase once and keeps the key in its own settings. Changing the passphrase locks the same
    key again, so other PCs don't notice; setting the folder up again makes a new key, and PCs
    with the old one ask for the new passphrase.
  - A file saved by hand is locked with a passphrase of its own (scrypt with a random salt).
  - The scrypt settings a file asks for are checked against fixed limits before any work, so a
    made-up file can't make the app use huge amounts of memory.
  - Plain library files aren't read any more.
  - Reading one checks everything: its size unpacked, every field's type and length, video
    links, and that each row matches its columns.
  - A damaged or made-up file is turned down whole.
  - Only the running version's own column names ever reach SQL, and a row's match id never
    decides where it goes.
  - Older files without a newer column still merge.
- **A sync folder** is any folder every PC can reach: OneDrive, Google Drive, Dropbox, iCloud, a
  network share or a USB stick.
  - Each PC writes a file of its own (`<PC name>-<random id>.r6library`), so no two PCs write the
    same file. It merges every file in the folder, its own and cloud-drive conflict copies
    included.
  - It syncs when the app opens and on **Sync now**. Unchanged files aren't read again, and this
    PC's file is rewritten only when its library changed.
  - The file being written has another name until it's whole, so a half-written file is never
    merged.
- **By hand**: save the library file, then merge it on the other PC.

No account is made with us, and no server of ours is involved: the app reads and writes one local
folder. The user's own cloud drive carries it, under whatever account they already have, so any
email works.

## Team accounts: any email

Team hub's shared login, the browser edition's team workspace and the team server each accepted
`.edu` addresses only. They now take any address (format checked, never ownership; nothing is
sent to it).

On the team server, a workspace belongs to the exact address that made it, so many teams can use
one provider. Workspaces made earlier per `.edu` domain keep opening for every address at that
domain. A team's own server picks this up when it deploys this version.

## Why there's no hosted account

The developers don't run servers, so there's no sign-in-anywhere account: the sync folder in the
user's own cloud drive does that job. A hosted account would need a server holding everyone's
matches, and unless it were end to end encrypted, its operators could read them, which breaks the
promise that nobody, developers included, can see a user's data. The browser edition's shared team
workspace, which a team deploys for itself, is built that way (`browser/team_crypto.js`, see
`team-server/README.md`): the server holds a hash of the team email, proofs it can't reverse, and
AES-256-GCM ciphertext. Anyone who ever self-hosts a personal account store must follow the same
rules:

- The library is encrypted on the PC with a key derived from a passphrase only the user knows
  (for example Argon2id or scrypt, then AES-GCM or XChaCha20-Poly1305).
- The server stores ciphertext and a revision number, nothing else.
- Recovery works through a printed recovery key. There is no "forgot password" that the server
  could perform.
- The sign-in name can be any email or a plain username. There's no verification email to send,
  so no email service is needed and no address is ever contacted.
- The vetted crypto library is already in (`cryptography`, used by `library_crypto.py`). It needs a
  free-tier host with a per-account size limit. Libraries are about 1–2 MB compressed for a busy
  season.

The sync folder meets the goal without any server. A self-hosted store could reuse the same library format and merge, uploading the already encrypted `.r6library` bytes and
the locked `library.key` where the folder would hold them: the server would never see the key.

## Limits

- A match whose replay has no match id is keyed by its folder path, so the same such match added
  on two PCs counts as two. Replays from the game have match ids.
- Timestamps come from each PC's clock. A badly wrong clock can let an older edit win.
- Matches still waiting to be checked (from versions before confirmation existed) aren't synced
  until they're confirmed.
