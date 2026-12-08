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
is hidden and `/api/sports/videos` returns 404. When enabled, the feed URL below is used.
ScoreBat's documented public free-feed URL is used without a token. The free feed is
historical content (at least seven days old), not a live-stream source. HomeFlix only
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
| `/api/sports/matches?window=live\|upcoming\|recent\|week` | Normalized fixtures/results |
| `/api/sports/live` | Normalized live scores, with optional API-Football fallback |
| `/api/sports/matches/<provider:id>` | Match information and honest playback availability |
| `/api/sports/standings/<competition_id>` | Standings |
| `/api/sports/videos` | ScoreBat historical video feed |

The normalized match response contains `id`, `homeTeam`, `awayTeam`, `competition`,
`kickoff`, `status`, `score`, `videos`, and `playback`. A fixture or score alone never
sets `playback.available`.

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

- Competitions and standings are cached for six hours.
- Fixtures are cached for two minutes; match details for five minutes. Date windows
  longer than football-data.org's 10-day limit are split into non-overlapping chunks.
- ScoreBat's free feed is cached for six hours.
- API-Football results are cached for 30 minutes and additionally use the shared daily
  request budget.
- Requests have the existing HomeFlix timeout. Transient 5xx responses from
  football-data.org are retried once; rate-limit responses are not retried.
- Missing credentials and upstream errors are returned explicitly from API routes and
  shown as an unavailable-data state rather than preventing HomeFlix startup.
- ScoreBat upstream HTTP failures remain gateway errors, include the upstream status,
  and show an official ScoreBat link in the page rather than an empty success state.

## Free live video

HomeFlix currently has **no verified, match-specific, authorized live embed**. UEFA.tv
offers selected free live content on its own platform, subject to registration and
territory rights; viewers are sent to its official destination to check the match.
FIFA+ and SNRT are also external destinations only until their match availability and
embedding permissions can be verified. ScoreBat's free feed is historical highlights,
not live video.

The provider adapters and route behavior are covered with mocked tests. The official
ScoreBat free-feed endpoint returned HTTP 403 to the integration environment; HomeFlix
does not bypass that denial and links users to ScoreBat directly when the feed is
unavailable. API-backed fixtures likewise require a valid football-data.org key before
live upstream verification.
