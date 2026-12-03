# Staging Calendar / Meeting provider setup

Status: repository configuration inspected 2026-12-03; staging not accessed or configured.
Local .env has no provider client credentials, explicit OAuth callback bases or dedicated
meeting token-encryption key. This does not establish the deployed staging environment.

## Redirect URLs: register exact strings

Confirmed staging API base: https://marketplace-api.wisdomtoothstage.tech/api/v1

The OAuth redirect base is https://marketplace-api.wisdomtoothstage.tech (no /api/v1 suffix).
Set MEETING_OAUTH_REDIRECT_BASE and CALENDAR_OAUTH_REDIRECT_BASE to https://marketplace-api.wisdomtoothstage.tech explicitly.
Do not register the frontend settings screen as the OAuth callback.

| Feature | Provider key | Authorized backend redirect URI | Credential settings |
|---|---|---|---|
| Google Calendar | google | https://marketplace-api.wisdomtoothstage.tech/api/v1/calendar-sync/oauth/callback/google | GOOGLE_CALENDAR_CLIENT_ID, GOOGLE_CALENDAR_CLIENT_SECRET |
| Outlook Calendar | microsoft | https://marketplace-api.wisdomtoothstage.tech/api/v1/calendar-sync/oauth/callback/microsoft | MICROSOFT_CALENDAR_CLIENT_ID, MICROSOFT_CALENDAR_CLIENT_SECRET, MICROSOFT_CALENDAR_TENANT |
| Zoom | zoom | https://marketplace-api.wisdomtoothstage.tech/api/v1/meetings/oauth/callback/zoom | ZOOM_CLIENT_ID, ZOOM_CLIENT_SECRET |
| Google Meet | google_meet | https://marketplace-api.wisdomtoothstage.tech/api/v1/meetings/oauth/callback/google_meet | GOOGLE_MEET_CLIENT_ID, GOOGLE_MEET_CLIENT_SECRET |
| Teams | teams | https://marketplace-api.wisdomtoothstage.tech/api/v1/meetings/oauth/callback/teams | MICROSOFT_CLIENT_ID, MICROSOFT_CLIENT_SECRET, MICROSOFT_TENANT |

Calendar clients fall back to the meeting credentials when unset. If sharing a client,
register BOTH callback URIs and grant the union of scopes. Set both ID and secret
together: a half-configured calendar pair can mix credentials with the fallback.
Do not overwrite GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET / GOOGLE_REDIRECT_URI:
those belong to the existing login flow.

FRONTEND_URL must be the Enterprise Admin origin: callbacks send the browser to
/settings/calendar or /settings/meetings on that origin, with success/error query parameters.
The reverse proxy must route these five callback URLs to the backend without an
interactive proxy login. Backend OAuth state validation remains mandatory.

## Provider-console work

Google: create a Web application OAuth client separate from sign-in, enable Google
Calendar API, configure consent/audience and authorize staging testers. Meet links
are created via Calendar events, not the Meet REST API in this adapter.
Scopes actually requested by this code:
- Calendar: https://www.googleapis.com/auth/calendar.events
  https://www.googleapis.com/auth/calendar.calendarlist.readonly
  https://www.googleapis.com/auth/userinfo.email
- Meet: https://www.googleapis.com/auth/calendar.events
  https://www.googleapis.com/auth/userinfo.email
  https://www.googleapis.com/auth/userinfo.profile

Microsoft: register a Web application in Entra ID; select supported account types
to match the test tenants, configure client SECRET VALUE (not secret ID), secret
expiry ownership, and exact web redirects. Delegated scopes requested:
- Outlook: offline_access User.Read Calendars.ReadWrite
- Teams: offline_access User.Read OnlineMeetings.ReadWrite
MICROSOFT_TENANT defaults common; set the tenant/audience consistently with the
registration (specific tenant, organizations, or common as appropriate).
Use an organizational Teams-enabled test account. Personal Microsoft accounts
are not supported by the delegated onlineMeeting create endpoint.
Obtain tenant-admin consent where organizational policies require it.

Zoom: OAuth app for connected users, not a server-to-server app. Configure redirect
and allowed redirect entries, test-account authorization and app install eligibility.
Select granular permissions required by this adapter's actual operations in Zoom's
app builder: GET /users/me, POST /users/me/meetings, PATCH /meetings/{id},
DELETE /meetings/{id}. The adapter does not request a scope string in authorize_url;
the app's configured grants control permissions. No recording access is needed.
Use the client ID/secret belonging to the configured development/production app mode.

Official setup references (checked 2026-12-03):
- Google: https://developers.google.com/identity/protocols/oauth2/web-server
- Microsoft: https://learn.microsoft.com/en-us/graph/api/application-post-onlinemeetings?view=graph-rest-1.0
- Zoom: https://developers.zoom.us/docs/integrations/create/
- Zoom redirects: https://developers.zoom.us/docs/build-flow/basic-info/oauth-info/

## Backend deployment

Store credentials in the staging secret manager or protected server environment,
not in Git, chat, frontend builds or screenshots. This repository's production Compose
loads .env for api/socket. Confirm the actual staging deployment mechanism first.

Configure a stable MEETING_TOKEN_ENCRYPTION_KEY on every process that uses provider
tokens and signs/validates OAuth state. Before changing this key on an existing
deployment, plan token re-encryption or account reconnection: existing connections
may use the SECRET_KEY-derived fallback and would become unreadable after a switch.
Keep the existing key if staging already has connections.

Restart/recreate the relevant runtime processes after injecting environment values.
Ensure meeting/calendar database migrations are applied. Preserve existing application
secrets and databases. No dependency upgrade is required just to add credentials.

Platform readiness (Super Admin), the first thing to call after setting the environment:
GET /api/v1/integrations/readiness
For each of the five integrations it returns configured / can_connect, the NAMES of any missing settings (never values), the exact redirect_uri the
backend will send (register that string, character for character), the scopes requested and the Super Admin switch; plus the token key, the frontend
address, the SMTP sender for customer invitations and any missing database tables. A warning that the redirect base "is guessed from the request"
means CALENDAR_OAUTH_REDIRECT_BASE / MEETING_OAUTH_REDIRECT_BASE is not set: set it, or the address behind the proxy will not match what was registered.
The calendar apps' client id and secret are used ONLY as a pair; a half-set pair is ignored (the meeting app's pair is used instead).

Meeting provider Super Admin checks:
GET /api/v1/meetings/admin/providers
Expect configured=true, and enabled=true for each provider intended for testing.
If explicitly disabled, PUT /api/v1/meetings/admin/providers/{provider}
with {"enabled":true} using the authorized Super Admin session.
configured means only that ID and secret are present, not that provider consent works.

Enterprise Admin checks:
GET /api/v1/meetings/providers
GET /api/v1/calendar-sync/status
POST /api/v1/meetings/providers/{zoom|google_meet|teams}/connect
POST /api/v1/calendar-sync/connect/{google|microsoft}
Open the returned authorization URL as that admin and complete provider consent.
Validate exact redirect_uri and scope, without logging code/state/tokens.

The current calendar model supports ONE calendar connection per business. Test Google
and Outlook in separate test tenants, or deliberately disconnect before switching.

## Acceptance evidence required before saying ready

For each provider: consent completes, settings report connected, refresh survives an
access-token renewal, and disconnect/reconnect works. Create one disposable scheduled
meeting/appointment, inspect its external ID and join URL/calendar entry, then test
update and cancellation propagation. Confirm another tenant cannot read credentials.
Test rejected consent and revoked tokens. Mark each provider separately Passed/Failed/
Not Tested. Availability booleans alone are insufficient.

Pending external inputs: Enterprise Admin origin; deployment
access/secret-store location; provider-console access or completed client registrations;
approved test accounts. No provider application, secret, redirect registration or staging
deployment was changed by this audit.
