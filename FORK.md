# igorski89/listmonk fork: Postgres + SQLite

Fork of knadh/listmonk that adds an SQLite backend next to Postgres
(upstream stopped taking code contributions in Nov 2026). Design and
history: SGNL `instance/docs/PLAN-listmonk-sqlite.md`.

- Storage interfaces: `internal/store` (`QUERIES.md` maps every upstream
  query to a method).
- Parity harness: `tests/parity` (`setup.sh`, then `compare.sh`): installs
  a baseline build and this tree into a local Postgres, runs the same API
  session, diffs normalised responses, database dumps and sent mail.
- Branch `master` (was `sqlite` until 2026-11-23), based on
  upstream tag `v7.0.0-beta.2`, with upstream master merged at `e02fe0e3`
  (2026-11-24, for its security fixes; see "Upstream merges"). Upstream
  isn't tracked: changes are merged only when someone asks for a check.
- CI: `.github/workflows/fork-test.yml` (gofmt, vet, `go test` on SQLite
  and Postgres 18, frontend build) on every push and PR. Upstream's
  workflows and goreleaser configs are removed.
- Releases: push a tag `vX.Y.Z-(beta|rc).N-sqlite.M` on `master`.
  `fork-release.yml` runs the tests, builds the root `Dockerfile` (from
  the checkout) for amd64 and arm64, runs `scripts/fork-upgrade-test.sh`
  from the previous release's image to each (SQLite: install, data,
  upgrade, integrity, ledger equal to a fresh install; arm64 emulated),
  then pushes the multi-arch `ghcr.io/igorski89/listmonk:<tag>` (and
  `:latest`) and
  creates a GitHub pre-release. (`-sqlite.5` was amd64 only.)
  Other tag names are refused: a final version would refuse to boot with
  pending migrations. Run it by hand (dry run) to test without publishing.

The parity session covers: lists, subscribers (incl. SQL filters,
forbidden-table and write attempts), import, templates, media, campaigns
(incl. a real send to mailpit), tracking, public pages, bounces, users,
roles, password login and sessions (incl. password change logging out
other sessions), a list-scoped API user, maintenance, and 23 server-rendered
admin pages (dashboard, lists, campaigns incl. analytics and activity,
templates, subscribers incl. SQL query, bounces, import, media, users,
roles, profile, settings). Run it also with
`VERSION=v7.0.0-beta.2` for the non-final-build startup path.

`OIDC=1` (for both `setup.sh` and `compare.sh`) adds an OIDC session
(`tests/parity/oidc/`) against a local Keycloak 26.6 (realm in
`oidc/realm.json`, browser side scripted with urllib). It turns OIDC on
through the settings API and covers: login of an existing user matched by
e-mail; unknown user with auto-create off (rejected) and on (created
without password, e-mail lowercased, default roles); role mapping from an
array claim (`groups`) and a string claim (`preferred_username`), incl. a
list role; role sync on a later login (Keycloak group removed, back to the
default role, list role cleared) that leaves the password of a
password+OIDC user intact; disabled user and unverified e-mail rejected;
logout with Keycloak's end-session URL and session removal; deleting a
role referenced in the OIDC settings (400). Result (2026-11-23): fork on
Postgres identical to beta.2; fork on SQLite differs only in IDs (the
Postgres sequence gaps above); the users table matches beta.2's. It tests
listmonk against a local Keycloak. SGNL also runs Keycloak 26.x: the
`listmonk` client in `sgnl/keycloak/realm.yaml` is likewise confidential,
PKCE S256, with a `groups` scope. Its listmonk settings
(`sgnl/bin/sgnl-listmonk-setup`) use auto_create_users = false and no role
mapping, a case the session covers. Not tested: SGNL's browser-flow
override (`sgnl-apps`: sgnl_users group + second factor); that happens
in Keycloak, before listmonk sees the callback.

## Status (2026-11-23 morning)

Done overnight, all on branch `sqlite`, each commit green:
store interfaces -> parity harness -> Postgres store -> app on the store
(parity OK vs v7.0.0-beta.2) -> plain-Go models -> conformance suite
(green on Postgres) -> SQLite store (suite green, sandboxed SQL filters)
-> `db.driver` switch -> parity on SQLite (only expected differences).

Not done / next:
- Review of the deviations and SQLite differences below.
- SGNL build: up to `-sqlite.4`, SGNL built the image itself from the tag
  (`docker/listmonk/Dockerfile` in the SGNL repo); from `-sqlite.5` it can
  pull `ghcr.io/igorski89/listmonk:<tag>` instead.
- Deploy-side changes for SGNL need igor's go; nothing was changed on
  the server. They are:
  - the Kamal config;
  - backup of the SQLite file (see below);
  - removing the Postgres accessory;
  - `bin/sgnl-listmonk-setup`, which writes the settings (root_url, OIDC,
    from_email, SMTP/SES, bounce.ses) by sending Postgres SQL to the
    Postgres container via `docker exec ... psql` (jsonb operators,
    dollar quoting). It needs a SQLite version, or better, a move to the
    settings API (PUT /api/settings; send "" for unchanged secrets);
  - `bin/sgnl-backup-restore-test-listmonk` and `bin/sgnl-breakglass-export`,
    which assume Postgres.
- SQLite migrations after v7.0.0 (none yet); rebase onto the v7.0.0 tag
  when it ships.
- Data move Postgres -> SQLite: not built (SGNL has no data to move).

## Step 1: app on the store interfaces, Postgres only, no behaviour change

Every commit builds, vets and passes `tests/parity/compare.sh`.

- [x] Interfaces drafted (`internal/store`)
- [x] Parity harness; baseline-vs-baseline diff is empty
- [x] `store/postgres`: implementation wrapping upstream `queries/*.sql`
- [x] core + cmd + importer + bounce + auth + manager on the store (parity OK)
- [x] `models.Queries` used only inside `store/postgres`
- [x] Parity also with password sessions, a list-scoped user and the
      beta (non-final) startup path; interface comments match the store
- [x] Model fields to plain Go (decision B: 7 at beta.2), row types in
      `store/postgres/rows.go`; `lib/pq` now only in `store/postgres` and
      `internal/migrations`

## Step 2: conformance suite

`internal/store/storetest`: one suite every backend must pass, written
against the interfaces, asserting values (filters, scopes, sort/paging,
side effects, error mapping, JSON shapes) with Postgres as the reference.
Run on Postgres:

    tests/parity/setup.sh
    LISTMONK_TEST_PG_DSN="host=127.0.0.1 port=55432 user=listmonk password=listmonk dbname=listmonk sslmode=disable" \
      go test ./internal/store/postgres/ -coverpkg=./internal/store/postgres

Skipped without the DSN, so `go test ./...` passes without Docker.

- [x] Suite green on Postgres, 81% statement coverage of `store/postgres`.
      Not covered: running actual migrations (needs an old schema), the
      cached subscriber-count path (upstream's query code never takes it:
      it passes "TRUE", not "", as the condition), transaction-begin
      failures, "role in use" on DeleteListPermission.
- [x] Self-check: breaking a row mapping turns the suite red.
- [x] SQLite store (`internal/store/sqlite`, modernc.org/sqlite, no cgo):
      the whole conformance suite passes (81% coverage).
      Run: `go test ./internal/store/sqlite/ -timeout 120s`. 
- [x] App runs on SQLite: `[db] driver = "sqlite"`, `path = "listmonk.db"`
      (or `LISTMONK_db__driver=sqlite`); Postgres stays the default.
- [x] Parity on SQLite: `BACKEND=sqlite tests/parity/compare.sh` runs the
      same session on SQLite against the Postgres baseline (API + mail).
      Remaining differences, all expected:
      - error message wording (rejected SQL expressions, unique violations:
        the database's own text);
      - IDs: Postgres sequences skip numbers when an insert conflicts
        (upserts, duplicate names); SQLite doesn't, so later IDs differ;
      - CSV export: `attribs` JSON spacing and key order (Postgres prints
        jsonb's canonical form);
      - subscriber data export: order of the subscriptions (unordered
        upstream);
      - admin pages: the same ID gaps; plus run-to-run noise in both
        backends (clock minutes shown on campaign/list pages, and the
        order of two hidden inputs on the templates page, which comes
        from Go map iteration).

### SQLite at scale

`LISTMONK_TEST_SCALE=100000 go test ./internal/store/sqlite/ -run TestScale -v`
(laptop, 2026-11-23, 100k subscribers on one list):
import 11.0 s; subscriber page, list filter, search, SQL expression,
lists with counts, dashboard counts 46-78 ms each; counting a campaign's
recipients 58 ms; fetching all 100k recipients in batches of 1000 4.4 s;
1000 view registrations 120 ms.

### SQLite differences by design

- Search uses substring matching (`LIKE`), no stemming (Postgres also
  uses full-text search for list, campaign, template and role names).
- Case-insensitive search and e-mail uniqueness fold ASCII only.
- Stats (dashboard, list counts and charts) are always live; there are no
  materialized views and `app.cache_slow_queries` has no effect.
- Raw SQL subscriber filters are SQLite SQL, sandboxed by the authorizer
  (allowed tables and functions only); expressions containing `;` outside
  quotes are rejected.
- Backups: with WAL, copying the `.db` file alone isn't a safe backup.
  Either `sqlite3 listmonk.db "VACUUM INTO 'backup.db'"`, or copy the `.db`
  and `-wal` together while the container is paused (`docker pause`): that
  copy is a crash image, which SQLite recovers (synchronous=NORMAL). Tested
  2026-11-23: copy taken mid-write passes integrity_check and boots.
  Restore both files together, with the container stopped.
- Migrations: SQLite doesn't use upstream's version chain. Its schema
  started from a baseline (`schema.sql`, upstream v7.0.0-beta.2) and
  upstream kept changing its v7.0.0 migration after that, so a version
  can't say what a database has. Instead `internal/store/sqlite/
  migrations.go` has named steps, append-only, and the table
  `schema_migrations` records the ones applied (Install records all:
  `schema.sql` is their result). Each upstream schema or settings change
  needs a new step, and the same change in `schema.sql`. Steps are recorded
  on beta builds too, and check before changing, so they're safe on a
  database that got the change another way. The `migrations` setting still
  holds the version at install, for the About page.

### Features added in the fork

- API bearer access tokens: `[api_jwt]` in the config file (or
  `LISTMONK_api_jwt__*`; lists as comma-separated strings). Off by
  default. For a gateway that acts for a logged-in person (SGNL's MCP
  gateway, `sgnl-mcp`): `Authorization: Bearer <JWT>` on `/api/*` only.
  - Accepted: an access token from `issuer` (discovery and JWKS, fetched on
    first use, keys refetched on rotation), RS256 or ES256, not expired or
    before `nbf`, `aud` containing one of `audiences`, issued to one of
    `clients` (`client_id`, RFC 9068, else `azp`), with `email` and
    `email_verified: true`.
  - Access tokens only: the JWT header `typ: at+jwt` (RFC 9068; Authelia's
    JWT access tokens) or Keycloak's `typ: "Bearer"` claim. ID and refresh
    tokens are refused.
  - It acts as the existing listmonk user with that e-mail, lowercased as
    for OIDC login: type `user` and enabled. The user's own role and list
    permissions apply; a super admin's token is super admin. Users aren't
    created. listmonk's 2FA isn't asked for; the identity provider's login
    applies. Each request reads the user from the database, like sessions.
  - The user's own account can't be changed with a bearer token (403):
    `PUT /api/profile`, `POST /api/profile/email`, and the 2FA endpoints
    (`/api/users/:id/twofa*`). A gateway doesn't need them, and a leaked
    token can't take over the account. Other endpoints follow the user's
    permissions as usual.
  - Optional introspection (`introspect = true`, `client_id`,
    `client_secret`, `introspect_cache`): after the local checks, listmonk
    asks the provider (RFC 7662, `introspection_endpoint` from discovery,
    HTTP Basic as that client) whether the token is still active, so a
    user disabled or logged out there is refused at once instead of when
    the token expires. An inactive answer is 401; an error or bad listmonk
    credentials is 503. `introspect_cache` reuses an active answer (default
    0: ask every time; never past the token's expiry). Keycloak and
    Authelia both offer it; listmonk can use its own OIDC login client.
  - Responses: an unusable token gets 401 with
    `WWW-Authenticate: Bearer error="invalid_token"` (get a new token); a
    valid token for an unknown, disabled or API user gets 403; an
    unreachable provider gets 503. The reason is in listmonk's log. A bad
    bearer token never falls back to the session cookie.
  - The settings in the database can't set it: they are another namespace,
    and settings updates only change keys that exist. `issuer`, `audiences`
    and `clients` are required when it's on (listmonk won't start without
    them); there's no fallback to the OIDC login's provider URL, which the
    settings page can change.
  - `POST /api/logout` without a session (API or bearer token) now answers
    400 instead of failing on the missing session.
  - Tests: `internal/auth/jwt_test.go` (local provider: valid tokens,
    Keycloak and RFC 9068 shapes, ES256, key rotation, every refusal
    including alg none, HS256 with the public key, a forged key with the
    same kid, provider down; introspection active/inactive/error/bad
    credentials/cache; own-account routes; config lists from TOML and env).
    Harness: `OIDC=1 OIDC_API_JWT=1 run.sh` exchanges real Keycloak tokens
    (RFC 8693, client `sgnl-mcp` with an audience mapper for `listmonk`;
    realm in `oidc/realm.json`), with introspection on, and checks
    permissions, refusals, own-account routes, and a user disabled in
    Keycloak losing access at once, on both backends.
  - Keycloak: token exchange is enabled per requesting client
    (`standard.token.exchange.enabled`), and an `oidc-audience-mapper`
    puts `listmonk` in `aud`. Authelia (SGNL's fork) issues JWT access
    tokens per client (`access_token_signed_response_alg`); e-mail claims
    need the client's claims policy (`access_token: [email,
    email_verified, ...]`). It has no token exchange yet.

- OIDC auto-login: `security.oidc.auto_login` (bool, default false; toggle
  "Skip the login page" in Settings -> Security). When OIDC is enabled and
  it's on, `GET /admin/login` does what the login page's OIDC button does
  (fresh nonce cookie, state with `next`, PKCE) and redirects to the
  provider. The form still shows:
  - for `/admin/login?password` (break-glass password login; the
    forgot-password page links there);
  - for `?error=...`;
  - while auto-login is paused in the browser (cookie
    `oidc_autologin_pause`): an hour after a logout, so the provider's
    session doesn't log the user straight back in, and a minute after an
    OIDC login, so a session that doesn't stick can't loop; the OIDC
    button ends the pause;
  - with the error, if the provider can't be reached.
  `next` pointing at the login page or the callback becomes `/admin`. A
  rejected OIDC login renders its error on the callback (no redirect).
  Not changed: an expired 2FA token redirects to `/admin`, which with
  auto-login goes to the provider; password users use `?password`.
  Off, behaviour is upstream's; the only differences in the parity
  session are the new key in the settings and the toggle. No migration:
  a missing key reads as false. Tests: `OIDC=1 OIDC_AUTOLOGIN=1
  tests/parity/run.sh` (self-checking; beta.2 has no such setting),
  passing on both backends.

### Bug fixes in the fork

- Deleting a list role no longer deletes its users: `users.list_role_id`
  is `ON DELETE SET NULL` (upstream: `CASCADE`; knadh/listmonk#3375), so
  the users just lose the list role. New installs get it from
  `schema.sql`; existing databases from a fixup (below). Tests: the
  conformance suite (`testRoles`), `TestFixupListRole` on each backend.
- Postgres fixups (`internal/store/postgres/fixups.go`): fork-only schema
  repairs next to upstream's migration chain, not tied to a version. Each
  checks the schema to see if it's needed, so it runs once, wherever it
  applies, also on beta builds that don't record versions, and becomes a
  no-op if upstream ships the same change. `Pending` lists the needed ones
  by name and `Migrate` runs them after the upstream migrations, each in
  a transaction. The list-role one finds the CASCADE foreign key in
  `pg_constraint` (not by name) and replaces it. On SQLite the same change
  is the step `fork-users-list-role-set-null`: it rebuilds the users
  table (nothing refers to it, which it checks; it refuses if the columns
  aren't the ones it expects), keeping its rows and the AUTOINCREMENT
  counter.

### Deviations from upstream behaviour (to review)

None show in the parity session. Known differences on paths it doesn't
exercise:

- Campaign manager: fetching a finished campaign now also loads its stats
  (one more query per finished campaign; same notification mail).
- List roles: create/update of a list role and its per-list permissions is
  one transaction (upstream: two statements, no transaction).
- Updating a user role that doesn't exist: 400 "not found" (upstream: 500
  "sql: no rows in result set").
- Import: any failed batch fails the import (upstream: an insert error
  stopped it, but reported "finished" if it hit the first row of a batch;
  commit errors were logged and the import went on). A batch is 10,000
  queued rows, including existing subscribers skipped as outside the
  user's lists (upstream: 10,000 accepted rows), so after a failure the
  number of rows kept can differ.
- Campaign manager `DeleteSubscriber`: works (upstream passed one argument
  to the two-argument `delete-subscribers`). `RecordBounce` in
  `cmd/manager_store.go` removed: unused, and it ran the wrong statement.
- `--install --idempotent` checks for the `templates` table, not
  `settings` (both are created by the schema).
- Deleting a role that users still have: 400 "can't delete role"
  (upstream: 500 with the database error; it checked for a constraint
  name, `users_role_id_fkey`, that schema.sql doesn't have).
- Subscriptions can be listed by subscriber ID alone (upstream's query
  failed on an empty UUID; upstream only ever called it with a UUID).
- A few error messages on internal-failure paths (failed transaction
  begin, failed lazy list load) are worded like their neighbours.

## Upstream merges

### Backports from upstream master `185b0a6f` (release .9, 2026-12-06)

Picked commits, not a merge (upstream's later commits touch
`internal/core` queries the fork moved into the store, so each is
ported). The parity baseline stays `e02fe0e3`.

- `a624ce7c` list permission gaps. Global changes need access to ALL of
  a subscriber's lists: update, PATCH, delete, blocklist, deleting its
  bounces or activity, blocklist by bounces, and delete/blocklist by
  query (subscribers on a list outside the user's are skipped). Reads,
  list membership changes, the opt-in resend (now only about the user's
  lists) and test/tx recipients still need one list. Campaign edits,
  status changes and deletes need all of the campaign's lists; bulk
  delete skips the others. Store: `Subscribers.HasLists`,
  `Campaigns.HasLists` (`all`), `Subscribers.Blocklist/DeleteByFilter`
  (`within` scope); `Campaigns.DeleteMany` and
  `Bounces.BlocklistSubscribers` scopes need every list.
- `fe17f88c` the public subscription form/API's `has_optin` no longer
  reveals whether an e-mail is already subscribed/confirmed: it says
  whether the requested lists include a double opt-in list.
  `Lists.ByOptin` takes UUIDs; empty opt-in type = any.
- `5382d2c3` opt-in campaign links survive the rich text editor
  (cherry-picked).
- `f3cd0ee6` opt-in IP logging handles IPv6 (cherry-picked).
- `479ac76b` Postgres store: subscriber queries load lists on their
  read-only transaction's connection (pool deadlock, #3380). SQLite
  wasn't affected.
- `14035ecb` Postgres store: export batches (which carry the raw
  expression) run in read-only transactions, on the request context;
  the leaked prepared statement is gone. CSV write errors are returned.

Tests: storetest cases on both backends for each store change
(mutation-checked on SQLite), `TestQueryOneConn` and
`TestExportReadOnly` (Postgres). Parity session: a list-scoped manager
(`scope-*`: own vs shared subscribers and campaigns, by query, by
bounces, with the admin's same call as a positive control) and the public form for a new vs a confirmed e-mail. Against
`e02fe0e3` these steps show exactly the fixes; against `185b0a6f` they
match upstream (remaining diffs: upstream's admin UI changes not taken).
On SQLite, .9 vs .8 differs only in these steps and the opt-in campaign
links; the OIDC + api_jwt session passes.

### Release .10 (2026-12-11)

- Go 1.27.5 (go.mod and the Dockerfile builder; security fixes in
  1.27.4 and 1.27.5).
- `8212f457` scheduled campaign dates in the admin (campaigns table,
  dashboard) render in the browser's time zone instead of the server's
  (#3408). Cherry-picked; the campaign-info hunk is skipped because the
  fork's page doesn't show the schedule line. Checked in a headless
  browser in UTC, Asia/Kolkata and America/Los_Angeles.

Not taken: the MCP endpoint (`e25b209b`), settings validation
(`d84f9289`), campaigns with deleted lists (`8f154870`), UI changes.

### Release .11 (2026-12-21): upstream security fixes to `1c53af73`

Cherry-picked with `-x` (upstream authors kept):

- Account security: changing the password, the e-mail or turning on
  TOTP needs the current password (`4215a1ce`, `6e6b6065`; these routes
  are password-login only, so OIDC users don't see them). Sessions end
  when an admin changes a user's password, disables them or turns off
  password login (`8b21d4e8`, `f5ea5aee`), and the user's other sessions
  end on TOTP on/off and after an e-mail change (`8b21d4e8`,
  `b16e930e`).
- `f1ab6959` bulk bounce delete needs access to all of a subscriber's
  lists (like a624ce7c). SQLite port: `bounces.Delete` gets the same
  no-list-outside-the-scope clause as blocklisting by bounces.
- `d9a7f2fb` a tx message to several recipients renders per recipient
  (the first recipient's subject/body was reused).
- `895b0c60` the post-login redirect keeps its escaping.
- `8abbe135` import stats, logs and stop are bound to the user who
  started the import (admins with lists:manage_all see all); restricted
  list names are masked in campaign responses too.
- `a7b57f8c` clicks export with a click that has no campaign. SQLite
  port: `COALESCE(k.campaign_id, 0)`.
- `4ae3ddb7` HTML set or pasted into the rich text editor goes through
  DOMPurify (new frontend dependency).

Checks: storetest cases for both ports on both backends (they fail
without the fixes on each). Parity session: password/e-mail/TOTP with
no, a wrong and the current password, other sessions after TOTP enable
and after an admin disables a user, an e-mail change completed through the
mailed link (the other session ends, the current one stays), the
profile page and a name change for an OIDC user, a tx message to two
recipients, and a list-scoped manager's bulk bounce delete with the admin's call as the
positive control. Against .10 on Postgres and on SQLite only these steps,
the profile page and the masked list names differ (plus clock and
hidden-input-order noise); the OIDC + api_jwt session is unchanged.
Browser (headless): the profile page sends the current password for
password, e-mail and TOTP changes; a campaign body round-tripped through
the rich text editor keeps UnsubscribeURL, OptinURL, MessageURL,
TrackView and @TrackLink links exactly as .10 does, and drops `onerror`
and `javascript:` URLs. Ordinary formatting (inline styles, tables,
sizes, image attributes, heading ids) comes back as in .10; the one
difference is that DOMPurify drops `target="_blank"` from links (the
editor has no new-tab option, so only pasted/HTML-edited links had
it; upstream behaves the same). (Both .10 and .11 turn the quotes of
`{{ TrackLink "..." }}` inside an href into `&quot;`, which then fails
to compile; use `url@TrackLink` in the rich text editor.)

Not taken: `1c53af73` (subscriber lists in campaign sends; needs a
SQLite send-query port), `7b9347c4`, `ef4ad1ed`, `cee5313e`, `1ee9f9f7`,
translations and docs. `619777f1`/`f77400ef` were already fixed in the
fork (`90061ea3`).

### Release .14 (2026-12-30): bounce webhooks, rich text editor, admin page navigation

Cherry-picked with `-x` (upstream author kept) from upstream master
`f1ab9b37`:

- `2a7d4e8c` the admin closes its error-event stream when a page is
  hidden and reopens it when a page comes back from the back/forward
  cache. On HTTP/1.1, cached pages held connections open and admin
  navigation could stall (#3468).
- `09235d43` the generic and provider bounce webhooks queue their
  bounces and answer 202 (503 when the queue is full) instead of 200.
  Docs hunks dropped (the fork has no docs tree).
- `249c4889` SES bounces and complaints are written while the request
  is open. A failed write now returns 500, so SNS retries it; before, SES
  got 200 and the bounce was lost. Postmark "Blocked" counts as soft, and
  unknown Postmark types are ignored instead of rejected.
- `282f5b1c` the rich text editor's link dialog submits as a form again,
  and tooltips stay out of the authored content. Needed by the next one.
- `30f8638e` rich text editor: pasted paragraphs stay in the current
  table cell (through a patched squire-rte 2.4.8, `static/admin/patches`;
  bun applies it on install, the Docker build copies it); links on
  images (add, edit, remove); font family; image border and margin;
  table, row and cell properties; saved custom colours. The one conflict
  was an import of `urls` from `config.js`, which comes with `311bcff0`
  (not taken) and is unused here.

Checks: go vet and go test on both backends. SES end to end on SQLite,
with scratch builds of .14 and .13 that trust a local test certificate
(not committed). Signed notifications: a known subscriber is recorded
(200), an unknown one gives 200, a bad signature 400. While the database
is held locked past the 10 s busy timeout, .14 answers 500 and the
retry records the bounce; .13 answers 200 and loses it. Parity against
.13 on Postgres + OIDC and on SQLite: only the five bounce-webhook steps
(200 to 202), the campaign page's new editor markup and the new editor
strings differ (plus token, clock and hidden-input-order noise).
Headless browser on SQLite: paste of text and HTML into a table cell
stays in that cell and undo restores it; an image link is added, saved,
edited in place and removed with the image kept; image border and
margin, a font, a table border, background, width, header row and cell
padding, and a custom text colour are all saved in the body; the custom
colour is still offered after a reload. A rich-text body with
UnsubscribeURL, OptinURL, MessageURL, TrackView and `@TrackLink` links,
edited and saved, comes back identical on .13 and .14 (`javascript:`
and `onerror` still dropped). Back and forward through the admin pages
never stalls on .14; the stall did not reproduce headless on .13
either, so that check only shows no regression.

Not taken: `311bcff0` (serving under a sub-path; a feature that needs
the passkey, MCP and settings-validation code the fork lacks, and with
no bundled security fix) and the docs commits `772008ab`, `f1ab9b37`.
Upstream #3472 (SNS SignatureVersion 2 rejected) is still open; SGNL's
topics use version 1.

### Release .13 (2026-12-26): visual template editor media picker

- `7b9347c4` (cherry-picked with `-x`) "Select media" in the visual
  template editor opens the media picker and inserts the chosen image
  (it did nothing before).

Checks: headless browser on SQLite. A visual template with an image
block: select the block, "Select media", pick an upload, "Insert". The
dialog closes, the canvas shows the image, and the saved body and body
source carry its URL. The same test without the commit fails, because
the dialog is missing.

Not taken: `017db17c` (zod 3 to 4 in the visual editor; CVE-2023-54404
is rejected on CVE.org, OSV still lists zod up to 4.6.7, and zod runs
only in the admin's browser) and `1d60548e` (editor built from source),
which it needs.

### Release .12 (2026-12-26): upstream fixes to `154a9a1c`

Cherry-picked with `-x` (upstream authors kept):

- `e019b848` password checks on the profile (password, e-mail and TOTP
  changes) share the login limit of 10 attempts a minute per username
  (requests without a password count too), and a wrong one says "Invalid
  login or password". Pending reset and e-mail change links are revoked
  when the password or e-mail changes or the user is disabled, and an
  admin changing a user's e-mail now also ends that user's sessions.
- `99d674db` disabled users get no reset mail (same page as for an
  unknown address) and their reset links are refused. SQLite port:
  `users.UpdateProfile` only updates enabled users.
- `7b5f2236` choosing a campaign template (create, update, preview,
  test, archive) needs templates:get, otherwise only the current or the
  default template; analytics export needs campaigns:get_analytics,
  campaigns:get_all and subscribers:get_all (the maintenance page hides
  it otherwise).
- `4cf99665` a missing or non-campaign template can't become the default
  and the current default is kept (it was cleared); test mails use the
  selected template. Store port: both stores' `SetDefault` return
  ErrNotFound (400).
- `a0b58538` a subscriber on no lists needs lists:manage_all.
- `63af8992` (Postgres store) a custom export expression is checked
  again on every batch; SQLite already sandboxes every batch.
- `6ce5ee44` only the `UpdateCampaignStatus` part: an unknown status or
  "finished" is a 400 (Postgres gave a 500, SQLite stored "finished").
- `5f672984`, `a479b572` (`pipe.go` part; the fork has no
  settings_validation.go) sliding window fixes; `2549006a` hCaptcha
  fails closed; `df9cb1ed` SendGrid "blocked" is a soft bounce;
  `0f5f0c0f` stable users sort (SQLite had it).

Checks: storetest cases for the SetDefault and UpdateProfile ports and a
one-per-batch export with an expression, on both backends (the first two
fail without the fixes on each). Parity session: default on a missing
and a tx template, "finished" and unknown campaign status, the 11th
admin password check refused (then a 61 s pause), a disabled user's
forgot-password (no mail), a password reset through the mailed link
and a login with the new password, a pending reset link after an admin
changes the password (.11 still accepts it), a list-scoped manager creating a campaign with
another or the default template, switching and previewing templates,
creating a subscriber on no lists, and analytics export without
campaigns:get_all. Against .11 on Postgres and on SQLite only these
steps, the wrong-password message and the ids after them differ (plus
clock and hidden-input-order noise); the OIDC + api_jwt session is
unchanged. Browser (headless, SQLite): profile password change with a
wrong (403) and the right (200) current password; a user without
templates:get creates and saves a campaign in the UI (default template)
and can't preview with another template (403); the analytics export is
hidden for them and visible for the admin; a test mail uses the selected
template.

Not taken: `b059e84b` (wildcard domain rules at any depth; SGNL has no
domain lists), `9d2d0ce3` (parameter order only), UI tweaks, docs and
translations. Passkeys, disabling password login, mandatory 2FA,
session management, the users page refactor and the audit log need
schema and SQLite store work: separate decision.

### upstream master `e02fe0e3` (2026-11-24)

5 commits, merged unchanged (no store-layer work needed): login attempts
throttled per username (10 a minute, then 429; password login only, so
OIDC and API keys aren't affected); a backslash in the post-login `next`
is refused; upload limits (no thumbnail for images over 16 megapixels,
a CSV row size limit, a zip-bomb check, and uploaded import files are
deleted afterwards); `init()` renamed `initApp()`; one Spanish string.
The merge also adapts upstream's new importer tests to the fork's
`subimporter.New(opt, i18n)`.

Parity baseline is now `e02fe0e3`. Postgres: same differences as at
`6242fd85` (auto-login setting, hidden-input order). SQLite: the output
is the same as before the merge.

### upstream master `6242fd85` (2026-11-23)

24 commits after v7.0.0-beta.2, several of them security fixes: import
can't update subscribers of lists the user can't manage; signed
subscriber links (`internal.secret_key`, `security.signed_links`);
preference/data management via e-mailed links; Altcha replay; throttle;
bounce webhook body limit; archive status check; verified e-mail change
for users; public subscription API behind its own setting.

Ported to the store layer (Postgres store: upstream's changed queries;
SQLite: by hand):
- `Users.UpdateEmail` (new query `update-user-email`); `UpdateProfile` no
  longer changes the e-mail.
- `Subscribers.Import` honours `ImportOptions.Permitted` and returns the
  skipped e-mails (upstream's new `$9` on `upsert-subscriber`); the
  importer logs and doesn't count them. Upstream's new importer tests run
  on the SQLite store (they used Postgres temp tables and the statements).
- `Subscriptions.ConfirmOptin` changes only unconfirmed subscriptions.
- `Campaign.ListUUIDs` (plain `[]string`, for signed opt-in links) in
  get-campaign, preview, archive and the sending loop.
- The secret key is generated by `Schema.Install` on both backends.
- SQLite `schema.sql` defaults and the step `upstream-v7.0.0-after-beta.2`
  for existing databases: upload settings as objects (existing values
  kept), `upload.max_file_size` (existing kept), `security.signed_links`
  off for existing installs (on for new ones, as upstream),
  `app.enable_public_subscription_api` false, a random
  `internal.secret_key`. Without the key the app now refuses to start.
- Conformance tests for all of the above, on both backends.

Parity baseline is now `6242fd85` (`compare.sh` default). The session
turns on `app.enable_public_subscription_api` (its public sign-up uses it)
and `normalize.py` masks signed-link `exp`/`sig`. Result: Postgres = master
except the auto-login setting; SQLite only the expected differences;
OIDC on SQLite only IDs; auto-login checks pass.

For SGNL (deploy needs igor's go): the step runs on boot; afterwards
signed links are off (as upstream for upgraded installs; turn on in
Settings -> Security), and the public subscription API is off (the
public subscription page isn't affected). Settings written through the
API with the old `upload.filesystem.*` / `upload.s3.*` keys no longer
apply.
