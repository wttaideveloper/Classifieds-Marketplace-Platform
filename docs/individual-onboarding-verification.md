# Individual onboarding: verification checks and the verification fee

All of this sits next to the existing review (`verify`, `approve`, `request-changes`, `reject`). **A check is advice for the reviewer. It never moves an application and never blocks submitting, requesting changes, rejecting or approving.** A check that fails or times out is stored as `unavailable` and the endpoint still answers 200.

## 1. Does approving a provider make them an Enterprise Admin? (answer to the role question)

**No, not by itself.** `POST /api/v1/physicians/applications/{id}/approve` creates the one-person Enterprise and its `tenant_id` in *this* platform's database and links it to the applicant (`application.tenant_id`, `application.enterprise_id`). It does **not** call the Identity Service: `app/services/invigorate_auth_client.py` only has read functions (tenants, users, roles, profiles), and nothing in this codebase creates a tenant, a tenant user or a role in Identity. The applicant's role is whatever Identity puts in their token (`customer` until Identity changes it), so after approval they would still get 403 on Enterprise Admin screens.

What Identity must do (needs the Identity team, not backend code here):

- Either expose an API we can call on approval (suggested: "assign Enterprise Admin role of tenant `<tenant_id>` to user `<user_id>`"), or accept a webhook / event from us. Tell us which one, and what it needs (tenant id, user id, role name, an auth scheme between services).
- Note the tenant id is minted here at approval. Identity has to accept it, or return its own tenant id for us to store.
- Until then a Super Admin has to assign the role in Identity by hand after approving. `GET /api/v1/auth/role-diagnostics` shows what role a user currently resolves to.

Once Identity gives us the call, it goes in one place (the end of `physician_service.approve`, after the commit) and should be retried safely (idempotent on user + tenant).

## 2. Consent

Optional checks use the applicant's own recorded agreement (`provider_consents`: who, when, which wording version, IP; a withdrawal sets `revoked_at`, rows are kept).

| Endpoint | Who | What |
| --- | --- | --- |
| `GET /physicians/consent-notice` | any signed-in user | the purposes and the wording version |
| `GET /physicians/applications/me/consents` | applicant | their choices |
| `POST /physicians/applications/me/consents` | applicant | `{"purposes": ["ai_document_review", ...]}` |
| `DELETE /physicians/applications/me/consents/{purpose}` | applicant | withdraw |

Purposes: `ai_document_review`, `credential_verification`, `online_verification`. A check that needs one answers **409 `CONSENT_REQUIRED`** until it is given. **The wording in `PURPOSES` (`provider_verification.py`) is a draft: legal must approve it** and `PROVIDER_CONSENT_VERSION` must change when it changes.

## 3. AI-assisted document verification

- `POST /physicians/applications/{id}/ai-check` (Super Admin) is the **Re-run Check**. It also runs by itself in the background after a submit (`PROVIDER_DOCUMENT_AI_ON_SUBMIT`) when the applicant has agreed.
- Each private document is read by the AI service (only the file is sent). The values are compared **here**: name, registration / ID number, expiry, issuing body, document kind. Form values, ID numbers, e-mail and phone are never sent.
- Stored per document: `flags` (`category` quality / tamper / mismatch / document: `blurry`, `edited_text`, `name_mismatch`, `document_expired` ...), `matches`, a 0 - 1 `confidence` and what was read (a number is kept as its last four characters only). Overall: `advice` = `ok` | `review` | `concern`.
- `confidence` = how legible the document is x the share of compared fields that agree with the form, halved on any sign of tampering. It is a prompt to look, not a verdict.
- Every time a file is decrypted for a check the access log gets an `ai_review` entry.
- Document text is treated as untrusted: the model is told to ignore instructions in it, the output has a fixed JSON schema, and anything outside the allowed flags / types is dropped.
- Off by default. Needs `PROVIDER_AI_ENABLED=true` and a key (`PROVIDER_AI_API_KEY` or `ANTHROPIC_API_KEY`). Model: `PROVIDER_AI_MODEL` (default `claude-opus-5-5`). Time limit: `PROVIDER_AI_TIMEOUT_SECONDS`.

## 4. Third-party credential verification (registry / WES)

- `POST /physicians/applications/{id}/credential-check` (Super Admin) stores `{status: pending|verified|not_verified|inconclusive, reference_id, source, note}` with the applicant's consent record. Latest wins; the history is kept.
- **No registry or WES is called.** I have no vendor, no API specification and no credentials, so this is a record of what a reviewer was told by the service. `PROVIDER_CREDENTIAL_PROVIDER=none` (default) answers 409 `PROVIDER_NOT_CONFIGURED`; `manual` enables recording.
- A real integration needs: which service(s) and countries, their API, the contract / keys, whether results arrive by callback (then add a webhook endpoint that updates the row by `reference_id`), and legal sign-off on sending the data.

## 5. AI online verification

- `POST /physicians/applications/{id}/online-check` (Super Admin). A web search by the AI service returns a summary, findings (each with the pages that support it), `risk_flags` (`no_public_presence`, `name_not_found`, `profession_not_confirmed`, `registration_not_found`, `negative_reports`, `conflicting_information`, `low_signal`) and a confidence.
- **Only pages the search really returned are cited**: any other URL the model writes is dropped; a summary with no real source is flagged `low_signal` and its confidence capped at 0.2.
- Sent: name, profession, specialty, country, issuing authority and the LinkedIn address the applicant gave. Not sent: ID numbers, documents, e-mail, phone.
- **LinkedIn is not read.** `PROVIDER_ONLINE_CHECK_BLOCKED_DOMAINS` defaults to `linkedin.com`, so its pages are never searched (its terms forbid scraping). Remove it only after legal agrees; checking a LinkedIn profile properly needs LinkedIn's own API / partner access.
- Public-web results can be wrong or about someone with the same name. Treat flags as prompts for a human.

`GET /physicians/applications/{id}/verification` (Super Admin) returns the latest of each check, the history, the consents and the fee state. Applicants never see check results.

## 6. Applicant verification fee

Off by default. A Super Admin sets it with `PUT /physicians/verification-fee`:

| Field | Meaning |
| --- | --- |
| `enabled`, `amount`, `currency` | empty currency = platform base currency; amount must be above 0 when enabled |
| `prices_include_tax` | the tax engine works the tax out as for any payment; **the platform needs its own tax setup for tax to apply** |
| `collect_before` | `submit` (cannot send the application until paid) or `approval` (can send it, cannot be approved until paid) |
| `waived_countries`, `waived_professions` | rule-based waiver |
| `description` | invoice line |

Flow for the applicant: `GET /physicians/applications/me/verification-fee` (also on `GET /applications/me` as `verification_fee`) gives `state` (`not_required`, `unpaid`, `paid`, `waived`, `refunded`) and `checkout` = `{purchase_type: "provider_verification", purchase_id: <application id>, currency}`. Send that to `POST /payments/quote` and `POST /payments`, then the usual checkout / verify. An unpaid fee makes submit answer **402 `VERIFICATION_FEE_REQUIRED`** (with the amount and `checkout`).

Waiver by hand: `POST /physicians/applications/{id}/verification-fee/waive` `{reason}` (Super Admin, written to the application history). Not possible once paid.

**No double charge.** The fee belongs to the application: one `provider_verification_charges` row per application. After Request Changes and a resubmit the application is the same one, the row is `paid`, nothing is asked again, and a new `POST /payments` answers 409 `FEE_ALREADY_PAID`. Two open payments for one application are refused / resumed by the payment service; a second capture that still happens is flagged `needs_reconciliation` for refund. Things to know:

- A **rejected** application starts over: a new application is a new fee.
- A fee is **not refunded automatically** on rejection or Request Changes. A refund goes through the normal refund flow (Super Admin) and then counts as settled: it is not asked for again on that application.
- The payment has no `tenant_id` (it is the platform's money), so it is in no business's settlement. It shows in the payment reports as `purchase_type = provider_verification`.
- The fee can only be switched on once the platform's payment gateway and tax setup are right; changing the amount does not change a fee already paid.

## 7. Settings

```
PROVIDER_AI_ENABLED=false
PROVIDER_AI_API_KEY=
PROVIDER_AI_MODEL=claude-opus-5-5
PROVIDER_AI_TIMEOUT_SECONDS=60
PROVIDER_AI_REFUSAL_FALLBACK=true
PROVIDER_DOCUMENT_AI_ON_SUBMIT=true
PROVIDER_ONLINE_CHECK_BLOCKED_DOMAINS=linkedin.com
PROVIDER_ONLINE_CHECK_MAX_SEARCHES=5
PROVIDER_CREDENTIAL_PROVIDER=none
PROVIDER_CONSENT_VERSION=2026-12-draft
```

`alembic upgrade head` adds `provider_consents`, `provider_verification_checks`, `provider_verification_charges`. `anthropic` is a new dependency (`requirements.txt`).

## 8. What was not tested

All tests use a fake AI backend and a stub Anthropic client (request shape: model, base64 document / image block, JSON-schema output, `web_search_20260318` with blocked domains, `pause_turn` handling, server-side fallback). **Nothing has been run against the real Anthropic API**: the model id, the combination of structured output with `effort`, the fallback parameter and the web-search response shapes follow the SDK documentation and need one real call on staging with a key before relying on them. Sending applicants' documents and personal data to an outside AI provider needs privacy / legal approval and an entry in the privacy notice before `PROVIDER_AI_ENABLED` is turned on in production.
