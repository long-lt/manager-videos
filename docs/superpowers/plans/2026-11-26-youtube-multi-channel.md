# YouTube Multi-Account / Multi-Channel Fix — Implementation Plan

**Status: implemented and verified on 2026-11-26.** All tasks below are complete; `45 passed` in the full test suite. No git repository, so commit steps were skipped.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Make Shorts Manager usable with many Google accounts and many YouTube channels: group channels by Google account, let the user add/reconnect channels from a group, expose per-channel upload defaults, and fix the broken OAuth start path.

**Architecture:** Keep the existing FastAPI + SQLite + vanilla JS app. Add Google identity (`sub`, `email`) to the OAuth flow and to the `accounts` table so channels can be grouped. Accept OAuth client credentials from the request (falling back to `.env` and then to an existing YouTube account), because YouTube binds one OAuth grant to one channel — the UI must guide the user through one consent per channel rather than pretend one consent can authorize all channels. Add a small PATCH endpoint for per-channel upload defaults.

**Tech Stack:** Python 3.11+, FastAPI, SQLite, google-auth, vanilla JS/CSS.

**Spec:** No separate spec; this plan implements the gap identified in the 2026-11-26 conversation. API constraint: `channels.list(mine=true)` returns only the channel bound to the current token; each brand channel needs its own OAuth consent.

## Global Constraints

- Keep the app local-only (`127.0.0.1`); do not add remote access or authentication bypasses.
- Never expose `client_secret`, `refresh_token`, or `access_token` through `/api/accounts`.
- Keep existing TikTok/Facebook behavior and tests working.
- All new user-facing copy is Vietnamese, matching the existing UI.
- No new dependencies.
- Do not write credentials to `.env` automatically; accept them per OAuth start and store them encrypted in the account row after a successful connection.

## Review Focus

- OAuth start with no `.env` and no existing YouTube account: must return a clear 400 asking for Client ID/Secret, not a stack trace.
- OAuth start with only one of Client ID/Secret: must reject with 400.
- Multiple channels returned by Google: must not save a guessed channel; must show the Google account and a retry path.
- Reconnecting an existing channel: must update the same row, not create a duplicate.
- PATCH settings on a channel whose encrypted settings cannot be decrypted: must return a clear 400, not leak or overwrite the blob.

---

### Task 1: Account identity columns + migration

**Files:**
- Modify: `app/db.py`
- Test: `tests/test_db.py` (create)

**Interfaces:**
- Produces: `accounts.google_sub TEXT NOT NULL DEFAULT ''`, `accounts.google_email TEXT NOT NULL DEFAULT ''`; `init_db()` remains idempotent and migrates existing databases.

- [x] **Step 1: Write the failing test**

```python
def test_init_db_adds_google_identity_columns_to_existing_database(tmp_path, monkeypatch):
    from app import db
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "db.sqlite3")
    with db.connect() as conn:
        conn.execute("CREATE TABLE accounts (id TEXT PRIMARY KEY, platform TEXT, name TEXT, external_id TEXT, secret_enc TEXT, enabled INTEGER, created_at TEXT)")
        conn.execute("INSERT INTO accounts VALUES ('a1','youtube','Old','chan','secret',1,'2026-01-01')")
    db.init_db()
    with db.connect() as conn:
        row = conn.execute("SELECT google_sub, google_email FROM accounts WHERE id='a1'").fetchone()
    assert row["google_sub"] == ""
    assert row["google_email"] == ""
```

- [x] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_db.py -v`
Expected: FAIL because `google_sub` does not exist.

- [x] **Step 3: Implement migration**

In `app/db.py`:
- Add the two columns to the `CREATE TABLE IF NOT EXISTS accounts` statement.
- After `executescript`, add a helper `_ensure_column(conn, "accounts", "google_sub", "TEXT NOT NULL DEFAULT ''")` and the same for `google_email`; it reads `PRAGMA table_info(accounts)` and runs `ALTER TABLE ... ADD COLUMN` only when missing.
- Add `CREATE INDEX IF NOT EXISTS idx_accounts_google ON accounts(platform, google_sub);` after the migration.

- [x] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_db.py -v`
Expected: PASS.

- [x] **Step 5: Commit** (skipped: repository is not a git repo)

---

### Task 2: OAuth identity, login hint, client-config override, preview identity

**Files:**
- Modify: `app/youtube_oauth.py`
- Modify: `app/main.py`
- Test: `tests/test_youtube_oauth.py`

**Interfaces:**
- Produces: `YOUTUBE_OAUTH_SCOPES = YOUTUBE_SCOPES + ("openid", "email", "profile")`
- Produces: `start_connection(client: ClientConfig, previous_state: str | None, login_hint: str = "") -> tuple[str, str]`
- Produces: `exchange_code(flow, code) -> tuple[str, str, dict]` where the dict is `{"sub", "email", "name"}` (possibly empty).
- Produces: `remember_channels(state, channels, identity)` / `take_channels(state) -> dict` with `{"channels": [...], "identity": {...}}`.
- Produces: `POST /api/accounts/youtube/oauth/start` accepts optional JSON `{client_id, client_secret, client_type, privacy_status, login_hint}`; body values override `.env`; if neither is complete, reuse the newest enabled YouTube account; otherwise 400.
- Produces: `_save_account(..., google_sub="", google_email="")`.
- Produces: `/api/accounts` rows include `google_sub`, `google_email`.

- [x] **Step 1: Write failing tests**

Update `tests/test_youtube_oauth.py`:
- Import `YOUTUBE_SCOPES` from `app.connectors.youtube` and assert `set(youtube_oauth.YOUTUBE_OAUTH_SCOPES).issubset(auth["scope"].split())`; also assert `"openid"` and `"email"` are present.
- In the token-exchange fake, return `"id_token": "fake-id-token"` and monkeypatch `youtube_oauth.verify_identity` to return `{"sub": "google-sub-1", "email": "owner@example.com", "name": "Owner"}`.
- Assert the saved public account has `google_sub == "google-sub-1"` and `google_email == "owner@example.com"`.
- Add `test_start_accepts_login_hint`: post `{"login_hint": "owner@example.com"}` plus complete client config; assert `auth["login_hint"] == "owner@example.com"`.
- Add `test_start_rejects_partial_client_config`: post only `client_id`; expect 400.
- Add `test_multiple_channels_preview_includes_identity`: mock `list_youtube_channels` to return two channels; assert no account is saved, the redirect is `multiple_channels`, and `POST /api/accounts/youtube/oauth/channels` returns both channels plus `identity.email`.

- [x] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_youtube_oauth.py -v`
Expected: FAIL on the new assertions/endpoints.

- [x] **Step 3: Implement OAuth changes**

In `app/youtube_oauth.py`:
- Define `YOUTUBE_OAUTH_SCOPES` and use it in the authorization URL.
- Add `login_hint` to `PendingConnection`; add it to the auth query only when non-empty.
- Add `verify_identity(id_token: str, client_id: str) -> dict` using `google.oauth2.id_token.verify_oauth2_token`; return `{}` on any failure. Include `sub`, `email`, `name` when present.
- `exchange_code` reads `id_token` and returns the identity as the third tuple item.
- `remember_channels`/`take_channels` carry `{"channels", "identity"}`.
- In `app/main.py`, add `YouTubeOAuthStart` Pydantic model; resolve config in this order: complete body values → `.env` → newest enabled YouTube account settings. Store `client_type` in account settings so reuse can reconstruct the redirect URI. Reject partial body credentials and invalid `client_type`/`privacy_status`/`login_hint` with 400.
- `_complete_youtube_oauth` passes `identity` into `_save_account`; `_save_account` writes `google_sub`/`google_email` on insert and reconnect.
- `/api/accounts/youtube/oauth/channels` returns `{"channels": ..., "identity": ...}`.
- `_account_public` adds `google_sub`, `google_email`.

- [x] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_youtube_oauth.py -v`
Expected: PASS.

---

### Task 3: Per-channel settings API

**Files:**
- Modify: `app/main.py`
- Test: `tests/test_accounts.py` (create)

**Interfaces:**
- Produces: `PATCH /api/accounts/{account_id}` body `{privacy_status?, category_id?, notify_subscribers?}`; only YouTube; returns the public account.
- Produces: `_account_public(row, settings=None)` includes a safe `settings` dict: `privacy_status`, `category_id`, `notify_subscribers`, `client_type` for YouTube; `api_version` for Facebook; `mode` for TikTok.
- Produces: `GET /api/accounts` decrypts settings best-effort; decryption failure yields `settings: {}` but does not hide the account.

- [x] **Step 1: Write failing tests**

```python
def test_patch_youtube_settings_preserves_secrets(client, ...):
    # create account with client_id/client_secret/refresh_token
    # PATCH {"privacy_status": "unlisted", "category_id": "22", "notify_subscribers": True}
    # assert response settings updated
    # assert GET /api/accounts has no client_secret/refresh_token in text
    # assert decrypt_json(secret_enc) still has refresh_token

def test_patch_rejects_invalid_privacy_and_non_youtube(client, ...):
    # privacy "everyone" -> 400
    # patch a facebook account -> 400
```

- [x] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_accounts.py -v`
Expected: FAIL with 405/404.

- [x] **Step 3: Implement**

Add `AccountSettingsUpdate` model and `PATCH` route in `app/main.py`. Validate `privacy_status in {"private","unlisted","public"}`, `category_id` matches `^\d{1,3}$`, `notify_subscribers` bool. Merge into decrypted settings, re-encrypt, update the row. Use `_account_public` with the new settings.

- [x] **Step 4: Run tests**

Run: `.venv/bin/python -m pytest tests/test_accounts.py -v`
Expected: PASS.

---

### Task 4: Frontend — grouped accounts, add/reconnect channel, settings

**Files:**
- Modify: `app/static/index.html`
- Modify: `app/static/app.js`
- Modify: `app/static/styles.css`

**Interfaces:**
- Consumes: `google_sub`, `google_email`, `settings` from `/api/accounts`; `PATCH /api/accounts/{id}`; OAuth start with `{login_hint}` or client credentials.
- Produces: groups by `google_sub || google_email`; "＋ Thêm kênh" on each Google group starts OAuth with `login_hint`; "Kết nối lại" per channel; settings modal.

- [x] **Step 1: Implement OAuth config panel + start helper**

Add a collapsible panel in `#section-accounts` with Client ID, Client Secret (password), client type, privacy default. The main button reads these fields; if both are blank, sends `{}`. Add `startYouTubeOAuth(payload)` that POSTs JSON and redirects. On 400 mentioning `YOUTUBE_CLIENT_ID`, open the panel.

- [x] **Step 2: Implement grouped account rendering**

Group YouTube accounts by `google_sub || google_email || "unknown"`; other platforms by platform. Render a group header with the email, channel count, and "＋ Thêm kênh" (YouTube only). Each card shows channel name, ID, privacy badge, and buttons: Open channel, Settings, Test, Reconnect, Disconnect. Reconnect/Add channel calls `startYouTubeOAuth({login_hint: email})`.

- [x] **Step 3: Implement settings modal**

Add a modal with privacy select, category input, notify checkbox. Open from a card, call PATCH, reload. Show a toast on success/failure.

- [x] **Step 4: Add CSS**

Add `.account-group`, `.account-group-head`, `.group-count`, `.group-actions`, `.target-group`, `.target-group-head`, `.settings-grid` styles matching the existing palette.

- [x] **Step 5: Manual verification**

Run `.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8765` and check the Accounts page renders groups, the modal saves, and the publish page still lists targets.

---

### Task 5: Frontend — grouped publish targets + bulk selection

**Files:**
- Modify: `app/static/app.js`
- Modify: `app/static/index.html`
- Modify: `app/static/styles.css`

**Interfaces:**
- Consumes: same `/api/accounts` shape.
- Produces: group checkboxes that select/deselect all channels in a Google account; "Chọn tất cả" / "Bỏ chọn" global actions; summary text remains accurate.

- [x] **Step 1: Implement grouping**

Build the same groups as Task 4. Render each group with a header checkbox and its channel checkboxes. Preserve checked IDs across re-renders.

- [x] **Step 2: Implement bulk behavior**

Group checkbox checks all children; child changes update the group checkbox (`checked`/`indeterminate`). Global buttons select/deselect all. `updateTargetSummary` counts checked channels and updates group states.

- [x] **Step 3: Manual verification**

Open Publish, select a Google group, confirm the summary count, deselect one child, confirm the group becomes indeterminate, create a job with multiple channels.

---

### Task 6: Docs + full verification

**Files:**
- Modify: `README.md`

- [x] **Step 1: Document the constraint and workflow**

Add a section "Nhiều tài khoản Google và nhiều kênh" explaining: one OAuth consent = one channel (YouTube API limitation); use "Thêm kênh" under a Google group and pick the brand channel on Google's screen; app groups channels by Google account; tokens expire after 7 days in Testing mode, use "Kết nối lại"; upload quota is 1,600 units per video against the project's 10,000/day, so distribute channels across OAuth clients/projects if needed.

- [x] **Step 2: Update feature list**

Mention Google account grouping, per-channel privacy/category/notify settings, and reconnect.

- [x] **Step 3: Run the full suite**

Run: `.venv/bin/python -m compileall -q app && .venv/bin/python -m pytest -q tests`
Expected: all tests pass.

- [x] **Step 4: Smoke test the app**

Run: `SHORTS_MANAGER_HOME=$(mktemp -d) .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8765`
Expected: `/api/health` returns 200; Accounts page loads; no secret appears in `/api/accounts`.
