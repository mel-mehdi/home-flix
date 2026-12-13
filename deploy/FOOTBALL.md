# HomeFlix Football

The football feature is a Flask/Jinja page backed by provider adapters in
`football_providers.py` and normalized services in `football_service.py`. It does not
add football matches to the movie/anime database. Provider responses use HomeFlix's
existing in-process TTL cache; API-Football's daily call budget is tracked in the shared
SQL database.

## Configuration

Set these on the HomeFlix server (never in browser JavaScript):

```dotenv
FOOTBALL_DATA_API_KEY=
API_FOOTBALL_KEY=
API_FOOTBALL_ENABLED=false
```

`FOOTBALL_DATA_API_KEY` is required for competitions, fixtures, scores and standings.
Without it, HomeFlix still starts and the official destination links and ScoreBat
feed remain independently available.

API-Football is optional and disabled by default. To enable the secondary live-score,
competition and match-detail source, configure its key and set
`API_FOOTBALL_ENABLED=true`. HomeFlix caches its live fixtures and match extras for 30
minutes (competitions/standings for six hours) and atomically limits requests to 80 per
UTC day across workers sharing the same SQLite/PostgreSQL database. The quota table is
created by the existing `init_db()` call; no manual migration is required. If quota
tracking is unavailable, the provider fails closed and makes no upstream request.

ScoreBat is off by default (`SCOREBAT_ENABLED=false`): since 2026, its free-feed URL
answers HTTP 403 unless a ScoreBat developer-plan token is sent, so the highlights section
is hidden and `/api/sports/videos` returns 404. To turn it on, set `SCOREBAT_ENABLED=true`
and `SCOREBAT_TOKEN=<your developer-plan token>` in `.env`. With a token, HomeFlix requests
`https://www.scorebat.com/video-api/v3/feed/` with the token as the `token` query parameter
(the endpoint and parameter name are not yet confirmed against ScoreBat's docs, which are
rendered client-side); without one, the public free-feed URL. The token is never logged or
put in an error message, but ScoreBat's own iframe URLs in the feed may carry a token and
reach viewers' browsers. Feed content is historical (at least seven days old), not a
live-stream source. HomeFlix only
loads returned HTTPS ScoreBat iframe URLs from the official host; if an item has no safe
embed URL, its official ScoreBat page is offered instead. Provider attribution remains
visible beside playback.

## Endpoints

All HomeFlix pages and `/api/` endpoints follow the existing sign-in requirement.

| Route | Purpose |
| --- | --- |
| `/sports` | Football overview |
| `/sports/live` | Live scores |
| `/sports/competitions` | Competitions and on-demand standings |
| `/sports/match/<provider:id>` | Match details |
| `/api/sports/provider-registry` | Provider status, supported content and permissions |
| `/api/sports/competitions` | Competition list |
| `/api/sports/competitions/<competition_id>/teams` | Teams of one competition (football-data.org id, or `api-football:<league>:<season>`) |
| `/api/sports/competitions/<competition_id>/matches?kind=upcoming\|recent` | The next 10 or latest 10 matches of one football-data.org competition |
| `/api/sports/competitions/<competition_id>/scorers` | Top 10 scorers, when the provider supplies them (404 otherwise) |
| `/api/sports/matches?window=live\|upcoming\|recent\|week` | Normalized fixtures/results |
| `/api/sports/live` | Normalized live scores, with optional API-Football fallback |
| `/api/sports/matches/<provider:id>` | Match information and honest playback availability |
| `/api/sports/standings/<competition_id>` | Standings |
| `/api/sports/videos` | ScoreBat historical video feed |

The normalized match response contains `id`, `homeTeam`, `awayTeam`, `competition`,
`kickoff`, `status`, `statusDetail`, `minute`, `score`, `events`, `source`, `lastUpdated`,
`videos`, and `playback`. A fixture or score alone never sets `playback.available`.
`events` (goals, cards, substitutions) is empty on football-data.org's free plan, which
does not include them; API-Football match details fill it when that provider is enabled.

Every football API answer also carries `sources`: one entry per dataset it read, with
`provider`, `dataset`, `fetchedAt` (UTC) and `stale`. `stale: true` means the provider
failed or its quota was reached, and the last good copy was served; `error` says why.

## Provider eligibility

| Provider | Enabled behavior | Playback status |
| --- | --- | --- |
| football-data.org | Competitions, schedules, results and standings when configured | Data only |
| API-Football | Optional secondary live scores, competitions, standings and match details when explicitly enabled | Data only; 80 calls/day maximum |
| ScoreBat | Public free-feed with attribution and safe embed handling | Historical highlights only; never represented as live |
| FIFA+ | External link to the official destination | No verified HomeFlix API or embed; match availability in Morocco is not confirmed |
| UEFA.tv | External link to the official destination | UEFA advertises free live streaming of selected competitions. Content and geographic rights vary; Morocco/match availability must be checked on UEFA.tv. No HomeFlix embed is enabled |
| SNRT Live / Arryadia | External link to the official destination | No public feed or embedding permission verified; no private stream URLs are extracted |

The public UEFA.tv page advertises free streaming for selected competitions and signals
geoblocked-content handling. This is not a promise that a given fixture is free or
available in Morocco. FIFA+ and SNRT remain link-only; HomeFlix does not scrape their
players or claim match-level availability.

## Caching and failures

All provider calls go through one path in `football_providers.py`:

| Dataset | Cached for | Last good copy kept for |
| --- | --- | --- |
| Competitions, teams | 24 hours | 7 days |
| Standings | 1 hour | 24 hours |
| 14-day match window (upcoming and recent) | 15 minutes | 6 hours |
| Yesterday to tomorrow (live scores) | 1 minute | 6 hours |
| One match | 2 minutes | 1 hour |
| API-Football live fixtures, events, lineups | 30 minutes | 6 hours |
| ScoreBat feed | 6 hours | not kept |

- **Rate limit.** football-data.org's free plan allows 10 calls a minute; HomeFlix never
  makes more. When the provider answers 429, its `X-RequestCounter-Reset` header is
  honoured and no call is made before then. API-Football keeps its shared daily budget
  of 80 calls, checked before every attempt.
- **Shared requests.** When several visitors ask for the same data at once, one upstream
  call answers them all.
- **Retries.** Network errors, 5xx and 429 are retried up to 3 times (API-Football: 2,
  since each attempt spends budget) with growing waits, never more than 6 seconds in
  all. Other 4xx answers are not retried.
- **Last good copy.** When a provider fails or a quota is reached, the last good answer
  is served and marked `stale` in `sources`, instead of an error.
- **Freshness.** football-data.org sometimes answers a long date range with an old saved
  copy. Yesterday-to-tomorrow is fetched on its own as well, the most recently updated
  copy of each match wins, and a match is never listed as upcoming once its kickoff is
  15 minutes past.
- **Health.** `/api/sports/provider-registry` shows each data provider's `health`
  (`ok`, `degraded`, `down` or `unused`, last success and last error) and rate-limit use.
  The cache, saved copies and health live in the HomeFlix process and reset on restart.
## Saved data (database)

`football_store.py` keeps copies of provider data in the HomeFlix database, in tables
`init_db()` creates on start (SQLite or PostgreSQL; no migration step):

| Table | Holds |
| --- | --- |
| `football_competitions` | Competitions, with the provider's full record |
| `football_teams`, `football_competition_teams` | Teams, and which competitions list them |
| `football_matches` | Matches: teams, kickoff, status, score, the provider's `lastUpdated` |
| `football_match_events` | Goals, cards and substitutions, when a provider sends them |
| `football_stream_providers` | Video sources (empty until Phase 4) |
| `football_streams` | One way to watch one match; starts `pending`, shown only once verified (Phase 4) |
| `football_sync_log` | One line per save (`ok`), per stale copy (`stale`) and per fallback (`failed`) |

- Data is saved when it is fetched, at most once a minute per dataset. A match is never
  overwritten by a copy with an older `lastUpdated`.
- When a provider fails and the in-memory copy is gone (after a restart, or older than its
  limit), matches, competitions, teams and match details come from the database, with
  `sources` entries `provider: "database"`, `stale: true` and the provider's error.
- Live scores never come from the database: a saved score of a match in progress is out
  of date, so `/api/sports/live` reports the provider's error instead.
- A database error is logged and never breaks the sports pages.
- `/api/sports/provider-registry` shows each data provider's `lastSync`.
- Every football-data.org and API-Football answer is also saved in the
  `football_api_snapshots` table. After a restart a saved answer still within its cache
  time is used without a call; when the provider fails or the 10-calls-a-minute limit is
  reached, the last saved answer (up to 7 days old) is shown, marked as a saved copy.
  Live scores are never shown from a saved copy. A 404 isn't asked again for 6 hours.
- A background job keeps each competition's teams, standings, scorers, fixtures and
  results saved: one call at most every 20 seconds, only while fewer than half of the
  minute's calls are used, a round every 10 minutes. Finished seasons are fetched once.
- `teamCount` on each competition comes from its saved team list. Missing lists are
  fetched in the background, one every 20 seconds and only while fewer than half of
  football-data.org's 10 calls a minute are in use; until then the card shows no count.
- Saved matches are not deleted yet; the table grows by roughly a thousand matches a month.

- Missing credentials and upstream errors are returned explicitly from API routes and
  shown as an unavailable-data state rather than preventing HomeFlix startup.
- ScoreBat upstream HTTP failures remain gateway errors, include the upstream status,
  and show an official ScoreBat link in the page rather than an empty success state.

## Watching matches (streaming providers)

None of the official providers offers HomeFlix a public streaming API, so HomeFlix never
fetches, builds or guesses a stream URL. `football_streaming.py` defines the providers and
the check every stream must pass; an admin records each way to watch a match.

| Provider | Kind | Playback it allows |
| --- | --- | --- |
| FIFA+ on DAZN (`fifa-plus`) | Official link | Links to `www.fifa.com` or `www.dazn.com` pages. FIFA+ moved into DAZN in 2026; FIFA says its free content stays free. |
| UEFA.tv (`uefa-tv`) | Official link | Links to `uefa.tv` pages |
| SNRT Live / Arryadia (`snrt-live`) | Official link | Links to `snrtlive.ma` pages |
| Official YouTube channels (`youtube-official`) | Official embed | A league's or federation's own video, embedded from `youtube-nocookie.com` or linked |
| Authorized feeds (added by an admin) | Authorized feed | HLS (`.m3u8`) or DASH (`.mpd`) on the hosts its rights-holder supplied |

Each provider follows one contract: `get_available_events`, `get_event_details`,
`check_availability`, `get_playback_options` and `get_provider_information`. A playback
option carries `providerId`, `providerName`, `eventId`, `playbackType`
(`official_external`, `official_embed`, `authorized_hls`, `authorized_dash`),
`playbackUrl`, `availabilityCountries`, `language`, `authorizationStatus` and `expiresAt`.

**The check (`authorize`).** A stream is shown only when all of these hold, on every request:

1. its provider is turned on and allows that playback type;
2. an admin marked it `verified` and wrote who authorized it (`authorizationNote`);
3. it has not expired; HLS and DASH streams must have an expiry;
4. its URL is https on one of the provider's hosts (HLS `.m3u8`, DASH `.mpd`);
5. the viewer's country is on its list, or the list is empty (worldwide). The country
   comes from Cloudflare's `CF-IPCountry` header, only on requests that came through
   Cloudflare; when it is unknown, only worldwide streams are shown.

With `YOUTUBE_API_KEY` set, a YouTube video can be verified only if YouTube says it is
public, embeddable and on a channel in `FOOTBALL_YOUTUBE_CHANNEL_IDS`. The list starts
empty: add only channel ids you have checked are the official league or federation's own.

When no stream passes, the match's `playback` says
"No free authorized stream is currently available for this match." with the official
providers' links, and no watch button is offered.

**Admins.** Usernames in `ADMIN_USERNAMES` may use these routes (JSON only):

| Route | Use |
| --- | --- |
| `GET/POST /api/admin/football/providers` | List providers; add an authorized-feed provider (off until turned on) |
| `PATCH /api/admin/football/providers/<id>` | Turn a provider on or off, edit notes; for added providers also name, links and hosts |
| `GET/POST /api/admin/football/streams` | List streams (`?matchId=`) with whether each is shown and why not; add one (starts `pending`) |
| `PATCH/DELETE /api/admin/football/streams/<id>` | Change, verify, reject or remove a stream |
| `GET /api/admin/football/sync-log` | The last 100 data saves and fallbacks |

Viewers read `GET /api/sports/playback/<match_id>`; match details include the same
`playback` block. `/api/sports/provider-registry` lists data and streaming providers.

The provider adapters and route behavior are covered with mocked tests. The official
ScoreBat free-feed endpoint returned HTTP 403 to the integration environment; HomeFlix
does not bypass that denial and links users to ScoreBat directly when the feed is
unavailable. API-backed fixtures likewise require a valid football-data.org key before
live upstream verification.
