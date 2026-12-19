# Bookview Synology deployment

This guide deploys Bookview as an independent Docker Compose project behind the
existing Cloudflare Tunnel and Authentik services. It does not create or change
PostgreSQL, Authentik, cloudflared, Baoview, or shared Docker networks.

## Architecture and persistent data

- FastAPI/Uvicorn serves Bookview on container port `8766`.
- Application and Uvicorn logs are single-line JSON written to stdout.
  `BOOKVIEW_ENVIRONMENT=production` labels the service environment, and each
  HTTP response includes an `X-Request-ID` for log correlation. `/health` is
  excluded only from routine request log events.
- Docker retains up to five 10 MiB JSON log files for the service container;
  central log collection should read the container's stdout stream.
- Request logs omit query strings and request bodies.
  Domain events record only internal resource IDs and operation metadata, not
  book titles, story/comment text, emails, OIDC credentials, API keys, or ISBNs.
  The `/health` endpoint is excluded from routine request logging.
- Bookview uses an SQLite catalog at `/app/data/bookview-v2.sqlite3`; it does not use
  PostgreSQL and does not need the `data-network` for database access.
- The Compose bind mount `./data:/app/data` persists the SQLite database and
  uploaded covers in `./data/covers/`. The directory contains the complete
  Bookview user data set; there are no other application data files or caches
  that need persistence.
- Schema 1 and 2 databases are migrated in place to schema 3 without replacing
  book, story, or cover data. Schema 1 books become guest-visible and stories
  become family-visible; schema 2 sharing levels are preserved. Legacy purchase
  mood/problem values are combined into one purchase story, and the migration
  adds the `finished` reading event. The older `bookview.sqlite3` schema is
  left untouched and is not imported.
- `https://bookview.havvay.net?guest=true` creates a signed, read-only guest
  session without redirecting through Authentik. Guests can read guest-visible
  books and guest-visible stories linked only to guest-visible books; every
  catalog mutation is rejected server-side. Normal family access continues to
  require an allowed Authentik account.
- New books default to guest-visible and new stories default to self-only.
  Family members may change book and story sharing levels; self-only stories
  remain readable only by their author.
- The import prompt requests guest-visible books, and the API defaults omitted
  import sharing levels to guest-visible. Stories include purchase story,
  reading-started, reading-finished, and reflection events.
- Uploaded cover images are limited to 5 MiB and accepted only when their
  content signature matches PNG, JPEG, GIF, or WebP. Cover reads require a
  permitted Bookview session; cover uploads require family authentication.
- SQLite is not configured for WAL mode; it uses SQLite's default journal
  behavior. For a simple consistent backup, stop Bookview before archiving the
  data directory.
- The service joins the existing external `proxy` and `data-network`
  networks. `proxy` connects cloudflared to Bookview; `data-network` lets
  Bookview reach Authentik's internal service when
  `BOOKVIEW_OIDC_INTERNAL_BASE_URL` is configured. It publishes no port on the
  NAS host. Do not add a PostgreSQL service or reuse another application's
  database credentials.

The public hostname is `https://bookview.havvay.net`. Requests enter through
cloudflared and are forwarded to `http://bookview:8766` on `proxy`. The Bookview
Compose project does not create, remove, or reconfigure that network.

## Authentik configuration

Use the existing Authentik instance and the existing **Bookview** Application
and **Bookview OIDC Provider**. Bookview needs its own client credentials; it
does not reuse Baoview's client. Register this exact redirect URI:

```text
https://bookview.havvay.net/auth/callback
```

The application starts OIDC at `GET /auth/login` and handles the callback at
`GET /auth/callback`. It uses Authlib's Authorization Code flow, the `openid
email profile` scopes, and PKCE S256. Configure the Authentik Provider to allow
S256; requiring it is appropriate once the deployed image includes this
implementation.

Set `BOOKVIEW_OIDC_ISSUER` to the exact Provider-specific Issuer shown by
Authentik. Bookview uses OIDC discovery at
`<issuer-without-trailing-slash>/.well-known/openid-configuration`; it does not
construct callback URLs from request headers or a public-base-URL setting.
The configured callback must use HTTPS and must exactly match the Authentik
Redirect URI. Ensure Authentik returns `email_verified=true` for verified
accounts; Bookview rejects accounts where this claim is false.

When Bookview and Authentik share a Docker network, optionally set
`BOOKVIEW_OIDC_INTERNAL_BASE_URL` to Authentik's internal HTTP base URL (for
example, `http://authentik-server:9000`). Bookview then uses that address for
server-side requests to discovery and same-host OIDC endpoints such as token,
JWKS, and UserInfo, while preserving the public Issuer for ID-token validation
and the browser authorization redirect. It sends `Host`,
`X-Forwarded-Host`, and `X-Forwarded-Proto: https` for the internal requests;
Authentik must trust the Bookview Docker network's source CIDR for these proxy
headers. As in FF, internal routing is limited to the `auth.havvay.net` host.
Bookview also verifies the discovery issuer matches the configured Issuer and
that advertised OIDC endpoints use HTTPS on that same host. Leave this setting
empty when the public Authentik endpoints are reachable from the container.

| Variable | Requirement and purpose |
| --- | --- |
| `BOOKVIEW_OIDC_ISSUER` | Required. Exact Authentik Provider issuer; used as the discovery base. |
| `BOOKVIEW_OIDC_INTERNAL_BASE_URL` | Optional. Internal HTTP base URL for Authentik server-to-server OIDC calls when the public endpoint is not reachable from the container. Must be a base URL without a path. |
| `BOOKVIEW_OIDC_CLIENT_ID` | Required. Client ID for the Bookview Provider. |
| `BOOKVIEW_OIDC_CLIENT_SECRET` | Required. Confidential-client secret for Bookview only. |
| `BOOKVIEW_OIDC_REDIRECT_URI` | Required. Set to `https://bookview.havvay.net/auth/callback`. |
| `BOOKVIEW_OIDC_ALLOWED_USERS` | Required. Comma-separated verified email addresses allowed into this household library. |
| `BOOKVIEW_SESSION_SECRET` | Required. Stable random secret of at least 32 bytes; keep it unchanged across restarts/upgrades so sessions remain valid. |
| `BOOKVIEW_DATABASE_PATH` | Set by Compose to `/app/data/bookview-v2.sqlite3`; do not change for this deployment. |
| `BOOKVIEW_ENVIRONMENT` | Set by Compose to `production`; included in structured application logs. |
| `LOG_LEVEL` | Set by Compose to `INFO`; accepts `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL`. `BOOKVIEW_LOG_LEVEL` remains a supported fallback. |
| `BOOKVIEW_AGENT_TOKEN` | Required for Agent → Bookview allowlisted read requests; at least 32 random bytes, and must match the value configured in the existing Agent Service. |
| `BOOKVIEW_AGENT_SERVICE_URL` | Optional until enabling natural-language queries; HTTP(S) service root for the existing Havvay Agent Service. Do not deploy another Agent instance for Bookview. |
| `BOOKVIEW_AGENT_SERVICE_TOKEN` | Required when enabling natural-language queries; at least 32 random bytes, shared only by Bookview and the existing Agent Service, and distinct from `BOOKVIEW_AGENT_TOKEN`. |
| `BOOKVIEW_AGENT_DELEGATION_SECRET` | Required when enabling natural-language queries; dedicated Bookview HMAC signing secret of at least 32 bytes. Do not reuse the session secret or either service credential. |
| `BOOKVIEW_TANSHU_API_KEY` | Optional. 探数 ISBN API key; used only after a confirmed import when a record contains an ISBN but no downloaded cover. The key is sent to the provider and never stored in the database. ISBN lookups may use the provider's quota or incur charges. |
| `BOOKVIEW_ENABLE_API_DOCS` | Compose forces `false` in production. Set `true` only for local development. |

Generate secrets on a trusted machine, for example:

```sh
openssl rand -hex 32
```

Put each generated value in the untracked `.env` file, not in Compose, source
control, or the Docker image. Authentik login requires `email_verified=true`
and an email present in the allowlist. Authlib stores the OIDC state in the
signed session and validates the ID-token nonce. The session cookie is Secure,
HttpOnly, SameSite=Lax, and expires after 12 hours. The session secret is
required for stable sessions; the development fallback is random and must not
be relied on for deployment. Starlette signs session-cookie contents but does
not encrypt them, so the session must not be used to store access tokens or
other sensitive data.

For Bookview Agent queries, configure the three variables above in Bookview's
`.env`. Configure the matching `BOOKVIEW_AGENT_SERVICE_TOKEN`,
`BOOKVIEW_AGENT_TOKEN`, and `BOOKVIEW_BASE_URL` in the existing Agent Service's
`.env`. These application changes do not deploy or reconfigure the Agent
Service. The signed principal capability is short-lived, audience-bound, and
bound to the propagated request ID; Agent read requests also require the
separate Bookview service credential. Do not expose these internal endpoints
or credentials to the browser.

## Prepare the NAS project directory

Choose a dedicated Synology directory for this Compose project (for example,
the Bookview folder under your existing Docker share). Do not copy a local
development `.env` or database into the image. A first install creates
`bookview-v2.sqlite3`; an existing schema 1 or 2 database at that path is migrated
in place on startup. Do not copy the older `bookview.sqlite3` database into
that path; it can remain in `data/` untouched.

The image runs as UID/GID `10001:10001`. Prepare the bind mount so that this
account can write the database and cover files:

```sh
cd /path/to/bookview
test -f .env || cp .env.example .env
mkdir -p data/covers
sudo chown 10001:10001 data data/covers
sudo chmod 750 data data/covers
```

Edit `.env` and set the real client credentials, exact Authentik Issuer, the
allowed family email addresses, and a stable `BOOKVIEW_SESSION_SECRET`. Keep
the `.env` file private; it is excluded from Git and the Docker build context.
After editing, restrict access to it:

```sh
chmod 600 .env
```

The Compose file sets the production database path and disables API docs even
if the local-development values in `.env.example` say otherwise.
If you copy an existing SQLite database or covers into `data/`, assign those
files to the same UID/GID before starting the service:

```sh
sudo chown -R 10001:10001 data
```

Before starting, verify that the existing `proxy` and `data-network` networks
are present. The existing cloudflared container must be attached to `proxy`;
Authentik and Bookview must share `data-network` when using the optional
internal OIDC base URL:

```sh
docker network inspect proxy
docker network inspect data-network
```

This is a read-only check. If the network is missing, stop and resolve that
with the NAS administrator; the Bookview Compose project must not create or
replace shared networks.

Validate the project and start it with the legacy-compatible Compose command:

```sh
docker-compose -p bookview config >/dev/null
docker-compose -p bookview build
docker-compose -p bookview run --rm --no-deps --entrypoint python bookview -c 'from pathlib import Path
for directory in (Path("/app/data"), Path("/app/data/covers")):
    probe = directory / ".bookview-write-test"
    probe.write_text("ok", encoding="utf-8")
    probe.unlink()'
docker-compose -p bookview up -d
docker-compose -p bookview ps
```

The temporary write probe runs as the image's configured UID/GID `10001:10001`
and verifies that both bind-mounted directories are writable. It removes only
the probe files it creates. If it fails, do not start Bookview; resolve the
Synology shared-folder permissions or ACL and repeat the probe.

If the container exits with `sqlite3.OperationalError: unable to open database
file`, the most likely cause is that the NAS-side `data/` bind-mount directory
is not writable by UID/GID `10001:10001`. The image's `/app/data` ownership is
hidden by the bind mount, so fixing ownership inside the image will not fix the
NAS directory. From the Bookview Compose project directory, apply permissions
only to this project's data directory and rerun the write probe:

```sh
docker-compose -p bookview stop bookview
mkdir -p data/covers
sudo chown -R 10001:10001 data
sudo find data -type d -exec chmod 750 {} \;
sudo find data -type f -exec chmod 640 {} \;
docker-compose -p bookview run --rm --no-deps --entrypoint python bookview -c 'from pathlib import Path
for directory in (Path("/app/data"), Path("/app/data/covers")):
    probe = directory / ".bookview-write-test"
    probe.write_text("ok", encoding="utf-8")
    probe.unlink()'
docker-compose -p bookview up -d bookview
docker-compose -p bookview ps
docker-compose -p bookview logs --tail=50 bookview
```

The Compose bind source `./data` is relative to the project directory; make
sure these commands run there and that it is the same directory shown by
`docker-compose -p bookview config`. If `chown` or the write probe still fails,
check the Synology shared-folder ACL for this specific data directory and grant
the container's numeric UID `10001` the required write/modify access. Do not
grant broad access, use `chmod 777`, or change the container to run as root.
These commands do not remove the database or covers.

### Repair permissions using Container Manager (no SSH)

If SSH is unavailable, the same repair can be run as a temporary Container
Manager project using the already-loaded Bookview image:

1. Stop the Bookview project in Container Manager. In File Station, make a
   backup copy of its `docker-compose.yml`; do not delete the project or its
   `nas-data/bookview` directory.
2. Temporarily replace the project's Compose file with this one-service
   configuration. It uses the same relative bind path as the production
   project and runs only a one-shot permission repair:

   ```yaml
   services:
     repair-bookview-data:
       image: bookview:2026-12-10-guest-sharing-stories
       user: "0:0"
       restart: "no"
       command:
         - python
         - -c
         - |
           import os
           from pathlib import Path
           root = Path("/app/data")
           (root / "covers").mkdir(parents=True, exist_ok=True)
           for path in (root, *root.rglob("*")):
               if path.is_symlink():
                   continue
               os.chown(path, 10001, 10001)
               os.chmod(path, 0o750 if path.is_dir() else 0o640)
       volumes:
         - ./nas-data/bookview:/app/data
   ```

3. Start the project once. In Container Manager, confirm the repair container
   exits successfully; inspect its logs if it does not. This helper runs as
   root only to set ownership and permissions on the mounted data directory;
   it does not start Bookview or delete data.
4. Restore the original Compose file from the backup and start the Bookview
   project. Bookview itself must continue to run as UID/GID `10001:10001`.
5. Open `https://bookview.havvay.net/health`; a healthy application returns
   `{"status":"ok"}`.

If the helper reports `Operation not permitted`, stop and review the DSM ACL
for this specific shared directory. Do not broaden permissions or leave the
production Bookview service running as root.

The service name is `bookview`, the internal port is `8766`, and the external
network alias is `bookview`. `platform: linux/amd64` is set in Compose for the
Ryzen NAS. The Dockerfile uses the Python 3.11 Bookworm slim image, runs as a
non-root user, and has a `/health` container health check. No host port is
published.

### Upgrade an existing project using DSM only

These steps update the existing Bookview project without SSH or a container
terminal. They use the internal Authentik address confirmed reachable from the
NAS: `http://authentik-server:9000`.

1. In File Station, make a backup copy of the Bookview project's Compose file
   and the `data/` directory. Keep the current Bookview image in Container
   Manager; do not remove the old image or database until the new version has
   passed the login check.
2. Download or copy the provided
   `bookview-linux-amd64-guest-sharing-stories.tar` build artifact from the
   trusted session/workspace to your computer, then use File Station to upload
   that file to a private DSM folder. Do not use an image tar from an untrusted
   mirror. In Container Manager, open **Image** and use **Add/Import from
   file** to import the uploaded tar. Confirm the imported tag is
   `bookview:2026-12-10-guest-sharing-stories`. Verify the archive size and SHA-256
   shown below against the provided artifact before importing:

   ```text
   Archive size: 66,142,208 bytes
   SHA-256: `17082a9745bbd4caf7b3b52d8e554e150b0f82378d2b4a1617f12ad423edefb5`
   ```
3. In the Bookview project folder, edit `.env` and add:

   ```dotenv
   BOOKVIEW_OIDC_INTERNAL_BASE_URL=http://authentik-server:9000
   BOOKVIEW_TANSHU_API_KEY=replace-with-your-private-key
   ```

   Replace the second value with your key. Keep the public
   `BOOKVIEW_OIDC_ISSUER` and HTTPS callback URI unchanged. Do not paste `.env`
   contents into chat or logs.
4. Edit the existing Bookview Project in Container Manager. Change its
   `image:` reference to `bookview:2026-12-10-guest-sharing-stories` and keep
   `BOOKVIEW_DATABASE_PATH` set to `/app/data/bookview-v2.sqlite3`. Remove the
   temporary `oidc-probe` service if present, and redeploy the project. Keep
   the existing `/app/data` bind mount and the external `proxy` and
   `data-network` networks. Do not add host port mappings or delete the
   project/data directory; do not use a volume-removal option. On startup,
   Bookview migrates schema 1 or 2 in place to schema 3: schema 1 books become
   guest-visible and stories become family-visible; schema 2 sharing levels
   remain unchanged. Old purchase mood/problem data is preserved together in
   the new purchase-story field.
5. In a browser, open `https://bookview.havvay.net/health` and confirm it
   returns `{"status":"ok"}`. Then complete a real Authentik login and verify
   the catalog opens, and confirm the **书 / 故事** view switch works. A test
   ISBN import can confirm cover lookup; the API is queried only after you
   confirm import, not during preview. The Tanshu cover is downloaded only
   when its returned title matches the imported title after Unicode NFKC
   normalization, case folding, and ignoring whitespace and punctuation;
   mismatches or missing titles leave the imported book and metadata intact
   while skipping the Tanshu cover. A supported image such as PNG is accepted
   based on its file signature even if the server labels it JPEG; Bookview then
   stores and serves it as PNG. Invalid or unsupported image bytes are rejected.
   This release preserves the existing catalog and its cover files. Verify a
   new book import defaults to guest-visible if its JSON omits `sharing_level`,
   and that reading stories offer “阅读完毕”. On a book with more than five
   visible stories, confirm “全部故事” expands the detail list.
   Also open `https://bookview.havvay.net?guest=true` in a separate private browser
   window and confirm it shows only guest-shared books/stories and no
   write/import controls. Confirm a guest-level story attached to a
   family-only book does not appear in guest search or the story feed.
6. Keep the Compose and full data backups and old image until both family and
   guest checks pass. Schema 3 is not readable by the previous image. To roll
   back, stop the project, restore the pre-upgrade Compose backup and its
   previous image tag, and restore the pre-upgrade `data/` backup as well.
   Do not point the old image at the migrated schema 3 database. Preserve any
   data created after the upgrade separately before restoring the backup.
   `/app/data/bookview-v2.sqlite3` remains the active database path.

## Cloudflare Tunnel

Do not create a second tunnel or replace the existing tunnel configuration.
Add this hostname rule to the existing cloudflared ingress configuration,
before its existing catch-all rule:

```yaml
- hostname: bookview.havvay.net
  service: http://bookview:8766
```

Keep the existing rules and catch-all unchanged. Because the Compose service
and cloudflared share the `proxy` network, cloudflared resolves `bookview` to
the Bookview container. Do not add a host port mapping for `8766` and do not
expose it directly to the Internet. The external Authentik Issuer remains the
public issuer used by the browser and for ID-token validation. If the public
OIDC endpoints are not reachable from the Bookview container, configure
`BOOKVIEW_OIDC_INTERNAL_BASE_URL` as described above; do not broadly bypass
Cloudflare protection.

## Deployment acceptance checks

The following checks distinguish application-level validation from NAS-specific
validation. Passing local tests does not establish Synology ACLs, Docker DNS, or
connectivity to the existing Authentik and cloudflared containers.

### SQLite integrity and persistence

After Bookview is healthy, check the database from inside its container:

```sh
docker-compose -p bookview exec -T bookview python -c 'import os, sqlite3
connection = sqlite3.connect(os.environ["BOOKVIEW_DATABASE_PATH"])
print("journal_mode=" + connection.execute("PRAGMA journal_mode").fetchone()[0])
print("integrity_check=" + connection.execute("PRAGMA integrity_check").fetchone()[0])
connection.close()'
```

For a newly created database, `journal_mode` is expected to be `delete` and
`integrity_check` must be `ok`. Bookview does not enable WAL, so `-wal` and
`-shm` sidecars are not expected in this mode. If an imported/existing database
reports `wal`, SQLite's sidecars belong beside the database in the mounted
`data/` directory; never delete them manually. Stop Bookview before taking a
file-level backup, as described below.

Add a uniquely named test book and, if desired, a cover through the UI. Then
recreate only the Bookview container and verify the book and cover are still
present:

```sh
docker-compose -p bookview up -d --no-deps --force-recreate bookview
docker-compose -p bookview ps
```

This recreates the container but retains the bind-mounted `data/` directory.
Do not use `down -v`. Remove the test book through the UI after confirming
persistence.

### Authentik session and network

From a client on the public side, verify the existing tunnel reaches Bookview:

```sh
curl -fsS https://bookview.havvay.net/health
```

Also confirm `docker network inspect proxy` lists both Bookview and the existing
cloudflared container. If using the internal OIDC base URL, confirm
`docker network inspect data-network` lists Bookview and Authentik. From
Bookview, verify discovery using the public Issuer but route the request to the
internal service when configured:

```sh
docker-compose -p bookview exec -T bookview python -c 'import json, os, urllib.request
from urllib.parse import urlsplit, urlunsplit
issuer = os.environ["BOOKVIEW_OIDC_ISSUER"].rstrip("/")
url = issuer + "/.well-known/openid-configuration"
headers = {}
internal = os.environ.get("BOOKVIEW_OIDC_INTERNAL_BASE_URL", "").rstrip("/")
if internal:
    issuer_parts = urlsplit(issuer)
    internal_parts = urlsplit(internal)
    parts = urlsplit(url)
    url = urlunsplit((internal_parts.scheme, internal_parts.netloc, parts.path, parts.query, ""))
    headers = {"Host": issuer_parts.netloc, "X-Forwarded-Host": issuer_parts.netloc, "X-Forwarded-Proto": "https"}
request = urllib.request.Request(url, headers=headers)
metadata = json.load(urllib.request.urlopen(request, timeout=10))
assert metadata.get("issuer") == os.environ["BOOKVIEW_OIDC_ISSUER"]
assert metadata.get("authorization_endpoint", "").startswith("https://")
assert metadata.get("token_endpoint", "").startswith("https://")
print("Authentik discovery and HTTPS endpoints are reachable")'
```

Complete a real browser login with an allowed, verified account. The
authorization request must contain `code_challenge_method=S256`, `state`, and
`nonce`; after callback, confirm the Secure, HttpOnly, SameSite=Lax cookie lets
you access the catalog. If test accounts are available, also confirm an
unverified or non-allowlisted account is rejected. Restart/recreate the
container without changing `BOOKVIEW_SESSION_SECRET` and verify the session
remains valid until its 12-hour expiry. The actual NAS network route and
Authentik flow cannot be proven by `docker-compose config` or the local test
suite.

## Operations

### Health and logs

```sh
docker-compose -p bookview ps
docker inspect --format '{{.State.Health.Status}}' "$(docker-compose -p bookview ps -q bookview)"
docker-compose -p bookview logs --tail=100 bookview
curl -fsS https://bookview.havvay.net/health
```

`/health` is a public liveness endpoint and returns only `{"status":"ok"}`.
The Compose health check uses it from inside the container. A healthy response
does not prove that Authentik credentials or the Cloudflare route are correct;
complete a real browser login separately.

ISBN cover retrieval writes structured INFO/WARNING events to the container
log, including whether the Tanshu API was called, its HTTP/result code, and
image validation or download failures. Search the JSON `event` field for
`tanshu_api` and `cover_download`. The API key, ISBN, and full image URL are
intentionally not logged. The import result also includes a user-facing
`cover_warning` when cover retrieval fails.

### Restart and upgrade

```sh
docker-compose -p bookview restart bookview
```

Before upgrading, back up `data/`. Then update the Bookview source in this
project directory and run:

```sh
docker-compose -p bookview build --pull bookview
docker-compose -p bookview up -d --no-deps bookview
```

The bind-mounted `data/` directory is retained when the container is replaced.
The new catalog is created on first start. Keep a backup of the previous data
directory until the new service and catalog are verified.

### Backup

The SQLite database and uploaded covers must be backed up together. The
following stops the application while taking a consistent archive:

```sh
docker-compose -p bookview stop bookview
tar -czf /path/to/secure-backups/bookview-data.tar.gz data
docker-compose -p bookview start bookview
```

Store the archive outside the project directory on protected storage. Back up
`.env` separately using an access-controlled method; it contains credentials
and signing secrets. Reading history and cover images may be personal data.

### Restore

Restore only after confirming the intended archive and destination. The example
preserves the current data directory instead of deleting it:

```sh
docker-compose -p bookview stop bookview
mv data data.before-restore-YYYYMMDD
mkdir -p data
tar -xzf /path/to/secure-backups/bookview-data.tar.gz -C .
sudo chown -R 10001:10001 data
docker-compose -p bookview up -d
```

Replace `YYYYMMDD` with a unique suffix. Verify health, login, book records, and
uploaded covers after restoration. Never use `docker compose down -v` or
`docker-compose down -v` for routine upgrades or backups.

## Security and verification limits

- All catalog, review, category, author, and cover API routes require a valid
  Authentik session. The internal Agent search route instead requires its
  separate Bearer token.
- The root URL serves the library directly; `/demo` redirects to `/` for old
  links. After login, the callback returns to `/`. API docs and OpenAPI are
  disabled by the production Compose environment.
- Uvicorn access logging is disabled to avoid recording OIDC callback query
  parameters such as authorization codes. The application emits JSON request,
  authentication, domain-operation, and error events through stdout; use
  Compose logs during deployment and the shared NAS collector for centralized
  search.
- The upload route enforces the 5 MiB size cap and checks image signatures;
  cover names are generated by the application and are not user-controlled
  filesystem paths.
- This repository cannot verify the actual NAS network membership, Cloudflare
  ingress, Authentik reachability, or real end-to-end sign-in. Verify those
  manually after deployment. Never paste `.env` contents into logs, tickets, or
  chat.
