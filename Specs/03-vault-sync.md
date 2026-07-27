# Spec 03 — Vault and sync

**Status:** not started. **Phase:** 0 (see ROADMAP.md) — build this first.

Obsidian vault synced Mac ↔ iPhone via self-hosted CouchDB on the existing Hetzner VPS, using the
Self-hosted LiveSync plugin with end-to-end encryption. Plus an encrypted offsite backup.

This is Phase 0 because it is the lowest-risk component, it makes daily note-taking work
immediately, and it is useful even if the capture daemon slips.

---

## Server side (Hetzner VPS)

### CouchDB

Run in Docker. **Use the LiveSync project's own setup script / compose file rather than hand-
rolling** — the plugin has specific requirements and the maintainers keep the setup current.

Configuration that matters:

- `require_valid_user = true`. A CouchDB open to the internet is found within hours.
- **CORS enabled** for the Obsidian origin — LiveSync will not work without it, and the failure
  mode is opaque.
- Increased `max_http_request_size` — default is too small for larger notes and attachments.
- Single node. This is not a cluster.
- A dedicated non-admin database user for the vault.

**Check the VPS disk before starting.** The vault is text-only and tiny, but the same disk may
also host the restic repository (below) and possibly an offsite audio copy (D-14). Size it first.

### Reverse proxy

Caddy in front, Let's Encrypt for TLS. Public HTTPS means iPhone sync works from anywhere without
Tailscale.

- Terminate TLS at Caddy, proxy to CouchDB on localhost.
- **Do not expose CouchDB's port directly.** Bind it to localhost only.
- Rate limiting and fail2ban on the endpoint are cheap insurance.

---

## Client side (Obsidian)

### LiveSync plugin

- End-to-end encryption **on** (D-03). Strong passphrase, stored in a password manager — if it is
  lost the vault is unrecoverable, including every backup.
- Set up the Mac first, let it seed the database fully, then connect the iPhone. Connecting both
  to an empty database simultaneously invites a conflict storm.
- Read the plugin's own guidance on initial setup and on what to do after a conflict. Budget time
  for this; it is fiddly and the documentation is the real source of truth, not this file.

### Consequence of encryption

Nothing on the VPS can read a note. Any LLM or scripted access to vault contents happens on the
Mac, where plaintext lives (D-03). Do not design around a server-side vault reader.

---

## Vault structure

```
Vault/
  Meetings/
    2026/
      2026-08-14-weekly-sync.md
  ...
```

Notes are text only. **Audio never enters the vault** — it goes to the archive root defined in
Spec 02. Audio in an Obsidian vault destroys LiveSync (D-14).

Frontmatter schema: `schemas/note-frontmatter.md`.

---

## Backup

Sync is not backup. LiveSync conflicts are the failure mode that eats notes.

Two layers (D-04):

1. **Local git repository inside the vault**, on the Mac. Hourly commit via launchd. Plaintext,
   local only, **never pushed anywhere.** This is for history and undo — recovering the version
   of a note from before a bad sync.
2. **restic to the Hetzner VPS.** Encrypted, versioned, offsite. Daily. This is the real backup.

The naive "hourly git commit on the server" approach was rejected because it would put plaintext
on the VPS, contradicting the whole point of D-03.

**Test the restore path.** A backup that has never been restored is a hypothesis. Do this once
during Phase 0, not after the first disaster.

---

## API access to notes

There is no work to do here. The vault is markdown on disk; Claude Code reads and writes it
natively on the Mac.

The Local REST API plugin and Obsidian MCP servers are only worth adding for the case of "I am on
my iPhone and want an LLM to touch my notes," which under D-03 would need a decrypting sidecar
somewhere. Deferred indefinitely. Do not build it speculatively.

---

## Definition of done

- [ ] CouchDB reachable over HTTPS with a valid certificate, port not directly exposed.
- [ ] Mac and iPhone both syncing, with E2E encryption confirmed on.
- [ ] A note created on the iPhone appears on the Mac and vice versa, including after the phone
      has been offline for a day.
- [ ] Server-side database inspection shows ciphertext, not readable note content.
- [ ] Hourly local git commits running.
- [ ] restic backup running **and a restore performed successfully at least once.**
- [ ] Encryption passphrase stored in a password manager, not only in a config file.
