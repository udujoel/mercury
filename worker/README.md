# Mercury read Worker

The gap this closes: generation writes to R2, but nothing could read it.

    the app asks for      R2 actually stores
    /briefing/{id}        {id}.manifest.json
    /briefing/{id}/audio  {id}.m4a

Two mismatches, not one. The client speaks FastAPI routes while a bucket
serves flat object keys — and R2 buckets are private by default, so even with
matching paths the phone could not fetch without credentials. Embedding R2
keys in an iOS app is not an option.

This Worker sits in front of the bucket and translates. The bucket stays
private; the Worker holds the binding.

    GET /briefing/{id}        -> {id}.manifest.json   (application/json)
    GET /briefing/{id}/audio  -> {id}.m4a or {id}.wav (audio/*)
    GET /status               -> is today's briefing there and playable?
    GET /health               -> liveness, no auth

Briefing responses are `private, no-cache` with an etag, and R2 evaluates
`If-None-Match` for us. Not `max-age`: a briefing can be REPLACED — that is
what `--force` is for — and an hour of freely reusable cache meant the phone
kept playing a briefing that had already been fixed, with no way to invalidate
it. Revalidating costs a conditional request and a 304 rather than ~3MB.

Every briefing route requires the same `X-Mercury-Token` header the FastAPI
backend uses, so the iOS client needs no changes at all — only a different
`API_HOST`.

Free tier is 100,000 requests a day against a workload of roughly one request
each morning.

## Deploy

    npm install -g wrangler
    cd worker
    wrangler secret put MERCURY_API_TOKEN       # same value as backend/.env
    wrangler secret put USER_TIMEZONE           # same value as backend/.env
    wrangler secret put GITHUB_DISPATCH_TOKEN   # see docs/DEPLOYMENT.md

    wrangler deploy

USER_TIMEZONE is not optional. `/health` reports it, and the iOS client caches
that value (`BriefingClock`) to derive briefing ids locally — the background
task has no other way to know which briefing to prefetch. Leave it unset and
`/health` reports UTC, so the phone asks for the wrong day whenever the user's
zone is not UTC. That is the exact failure `BriefingClock.swift` exists to
prevent.

`wrangler.toml` binds the `mercury-briefings` bucket. Deploying prints the
`*.workers.dev` URL to put in `ios/Mercury/Secrets.xcconfig` as `API_HOST`.

## It also carries the schedule

ADR-010. GitHub's `schedule` event is best-effort by documentation — "some
queued jobs may be dropped" — and seven consecutive days it created the 04:00
run between 32 minutes and 12 hours late. Cloudflare Cron Triggers run on UTC
time with no equivalent caveat, so the punctual trigger lives here: five
checkpoints (`wrangler.toml`) that ask R2 whether today's briefing is
**playable**, and call GitHub's `workflow_dispatch` only when it is not.

Playable, not present — the distinction is why an existing briefing can still
trigger regeneration. `briefingState()` reports `empty` when the manifest is
missing, unparseable, has zero turns, has zero milliseconds of audio, or has no
audio object of a plausible size behind it. All of those are 200s the phone
cannot play, and an `empty` briefing is dispatched with `force: true` because
generation is idempotent and would otherwise preserve it for the rest of the
day. Only the last checkpoint raises the alarm, and it dispatches nothing else:
sharing a tick with a generation dispatch is how the watchdog ended up checking
R2 before the run it had just triggered had written anything.

`GITHUB_DISPATCH_TOKEN` is the one credential that costs: a fine-grained token
scoped to this repository with the Actions permission and nothing else. It is
used only from `scheduled()`, which no HTTP request can reach. The R2 check
itself needs no credential at all — the binding is already here — so the alarm
keeps working even when the token is the thing that broke.

## What it deliberately does not do

No generation, and no POST. Generation is a scheduled batch job (ADR-008) and
a Worker has neither the runtime budget nor the Python pipeline; this only
*asks GitHub* to run it. If the app is opened before the run has happened,
`/briefing/{id}` returns 404 and the client falls back exactly as it does
today.

## Private browser companion (PWA)

The companion is served at `/app/` from the same Worker. It does not change
the existing native API, generation job, settings or cron triggers. It is
disabled unless its own high-entropy access code is configured; the native
API token is never needed by the browser.

### Try without touching production

From this branch, run:

```bash
cd worker
npm test
npm run demo:pwa
```

Requires Node and npm. The launcher downloads the pinned Wrangler via npx,
creates a temporary isolated local Worker and R2 simulator with two
synthetic editions and silent WAV media (no real inbox or calendar data),
and prints a localhost URL and temporary login code. It binds only
127.0.0.1. Use the code to try play/pause, chapters, transcript, archive and
resume. Stop with Ctrl+C. The temporary data is removed when the launcher
exits normally. Set `PWA_DEMO_PORT` to change the local port.

### Enable on your existing Worker after review

No additional service, bucket, domain or Apple Developer subscription is
required. This is a **manual deployment**, not a CI deploy. First review
and merge the PR and ensure the working checkout matches the reviewed
revision. Then generate a dedicated random code locally (e.g.
`openssl rand -hex 32`), save it in your password manager, and set
`PWA_ACCESS_CODE` interactively with Wrangler:

```bash
cd worker
npx wrangler secret put PWA_ACCESS_CODE
# Paste your newly generated code when prompted; never use MERCURY_API_TOKEN.
npx wrangler deploy
```

Use your existing Cloudflare Worker URL with `/app/` appended.
On the iPhone, open it in Safari, sign in, then Share → Add to Home Screen.
Open the installed app and sign in again if the standalone app does not
inherit the browser session. Playback is user-initiated.

The server issues an HttpOnly, Secure, SameSite=Strict, 30-day cookie scoped
to `/app/`. The browser is allowed to read the briefing archive, manifest,
audio and digest, but never the native settings or regeneration endpoints.
The access code is submitted by an HTML form over HTTPS, never placed in
a URL, local storage, JavaScript configuration or public source. Use a
random code, not a memorable password. Rotating or removing
`PWA_ACCESS_CODE` invalidates **all** sessions; sign-out clears the current
browser's cookie and local resume positions. A previously copied session
cookie remains valid until expiry or code rotation. Do not share the code.
All dynamic responses use `private, no-store`. The service worker is
network-only; no personal audio, transcripts or manifests are cached for
offline use. The only persistent browser data is episode IDs and playback
positions for resume; sign-out clears them.

The web player uses the native manifest and a cookie-authenticated
R2 audio endpoint supporting HEAD, single byte ranges (206) and
unsatisfiable ranges (416). It offers a chapter list, transcript turn
highlighting, archive, speed and seek controls, with Media Session actions
where supported. It does not silently prefetch, use background sync,
generate briefings, or change settings. iOS lock-screen behavior, home
screen session persistence and interruptions must be checked on the actual
device. Internet access is required.

### Verification

The Worker test suite covers the separate authentication boundary, code
rotation, expiry and tampered sessions, CSRF origin checks, no-store
policy, archive reads, native API isolation, valid and invalid audio ranges,
HEAD, and a regeneration race. In addition, the initial implementation
was exercised in Chromium at a 390×844 mobile viewport against local
workerd/Miniflare with two synthetic R2 objects. Login, audio playback,
chapter seek, saved position after reload, archive navigation, actual
206/416 media responses and logout succeeded. The Wrangler bundle
dry-run also passed. No production data or paid services were used.

Before treating this as native app replacement, test on your iPhone:
add to Home Screen and reopen, pause/resume from the lock screen, seek,
switch editions, interrupt with a call, reopen after an expired session,
and verify logout. Safari-only behavior is not guaranteed by Chromium.
