"""Normalized football services used by HomeFlix routes and templates."""
from datetime import datetime, timedelta, timezone
import logging
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import football_providers
from football_providers import (
    APIFootballProvider,
    FIFAProvider,
    FootballDataService,
    FootballProviderError,
    SNRTProvider,
    ScoreBatProvider,
    SportmonksProvider,
    UEFATVProvider,
    collect_sources,
    football_data_limiter,
    note_source,
    provider_registry,
)
from football_store import FootballStore

logger = logging.getLogger(__name__)

_LIVE_STATUSES = {'IN_PLAY', 'PAUSED', 'LIVE', '1H', '2H', 'HT', 'ET', 'P', 'INT'}
_FINISHED_STATUSES = {'FINISHED', 'FT', 'AET', 'PEN'}
_UPCOMING_STATUSES = {'SCHEDULED', 'TIMED', 'NS'}


def _score_value(primary: Any, fallback: Any) -> Optional[int]:
    return primary if isinstance(primary, int) else fallback if isinstance(fallback, int) else None


# A match still marked scheduled this long after its kickoff time is not listed as upcoming
_UPCOMING_GRACE = timedelta(minutes=15)


def _newest_copies(*match_lists: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Merges football-data.org match lists, keeping the most recently updated copy of each match."""
    by_id: Dict[Any, Dict[str, Any]] = {}
    without_id: List[Dict[str, Any]] = []
    for matches in match_lists:
        for match in matches:
            match_id = match.get('id')
            if match_id is None:
                without_id.append(match)
                continue
            existing = by_id.get(match_id)
            if existing is None or (match.get('lastUpdated') or '') >= (existing.get('lastUpdated') or ''):
                by_id[match_id] = match
    return list(by_id.values()) + without_id


def _kicked_off_before(match: Dict[str, Any], moment: datetime) -> bool:
    """True when the match's kickoff time is known and earlier than `moment`."""
    kickoff = match.get('kickoff')
    if not isinstance(kickoff, str):
        return False
    try:
        start = datetime.fromisoformat(kickoff.replace('Z', '+00:00'))
    except ValueError:
        return False
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    return start < moment


def _stamp_clocks(matches: List[Dict[str, Any]], fetched: List[Dict[str, Any]]) -> None:
    """Adds clock.asOf: when Sportmonks' answer was fetched (a cached answer keeps its first fetch
    time). The page counts the clock on from elapsedSeconds at that moment."""
    times = sorted(entry['fetchedAt'] for entry in fetched or []
                   if entry.get('provider') == 'sportmonks' and entry.get('fetchedAt'))
    as_of = times[0] if times else datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    for match in matches:
        if isinstance(match.get('clock'), dict):
            match['clock']['asOf'] = as_of


def _same_game_key(match: Dict[str, Any]) -> Optional[Tuple[str, datetime]]:
    """(competition name, kickoff in UTC): the same game from two providers, whose ids and team names
    differ ('Werder Bremen' and 'SV Werder Bremen'). None when either is unknown."""
    name = ((match.get('competition') or {}).get('name') or '').strip().casefold()
    kickoff = match.get('kickoff')
    if not name or name == 'competition' or not isinstance(kickoff, str):
        return None
    try:
        start = datetime.fromisoformat(kickoff.replace('Z', '+00:00'))
    except ValueError:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    return name, start.astimezone(timezone.utc)


def _live_minute(value: Any) -> Optional[int]:
    """Minute of play reported by the provider (int or digit string), or None when it sent none."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def normalize_football_data_match(match: Dict[str, Any]) -> Dict[str, Any]:
    """Convert football-data.org's v4 match response to HomeFlix's stable model."""
    status = str(match.get('status') or 'UNKNOWN').upper()
    score_data = match.get('score') or {}
    full_time = score_data.get('fullTime') or {}
    half_time = score_data.get('halfTime') or {}
    fallback = half_time if status in _LIVE_STATUSES else {}
    score = {
        'home': _score_value(full_time.get('home'), fallback.get('home')),
        'away': _score_value(full_time.get('away'), fallback.get('away')),
    }
    if status not in _LIVE_STATUSES | _FINISHED_STATUSES:
        score = None
    elif score['home'] is None and score['away'] is None:
        score = None

    home = match.get('homeTeam') or {}
    away = match.get('awayTeam') or {}
    competition = match.get('competition') or {}
    raw_id = match.get('id')
    return {
        'id': f'football-data:{raw_id}' if raw_id is not None else None,
        'provider': 'football-data',
        'homeTeam': {
            'id': home.get('id'),
            'name': home.get('name') or 'Unknown team',
            'shortName': home.get('shortName'),
            'crest': home.get('crest'),
        },
        'awayTeam': {
            'id': away.get('id'),
            'name': away.get('name') or 'Unknown team',
            'shortName': away.get('shortName'),
            'crest': away.get('crest'),
        },
        'competition': {
            'id': competition.get('id'),
            'name': competition.get('name') or 'Competition',
            'code': competition.get('code'),
            'emblem': competition.get('emblem'),
        },
        'kickoff': match.get('utcDate'),
        'status': (
            'LIVE' if status in _LIVE_STATUSES else
            'FINISHED' if status in _FINISHED_STATUSES else
            'UPCOMING' if status in _UPCOMING_STATUSES else 'UNKNOWN'
        ),
        'statusDetail': status,
        'minute': _live_minute(match.get('minute')) if status in _LIVE_STATUSES else None,
        'score': score,
        'source': 'football-data',
        'lastUpdated': match.get('lastUpdated'),
        'events': _football_data_events(match),
        'videos': [],
        'playback': {
            'available': False,
            'type': None,
            'provider': None,
            'url': None,
            'embedAllowed': False,
        },
    }


def normalize_api_football_match(fixture: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize one API-Football fixture without treating its metadata as a stream."""
    record = fixture.get('fixture') or {}
    teams = fixture.get('teams') or {}
    goals = fixture.get('goals') or {}
    league = fixture.get('league') or {}
    status_data = record.get('status') or {}
    raw_status = str(status_data.get('short') or 'UNKNOWN').upper()
    status = 'LIVE' if raw_status in _LIVE_STATUSES else (
        'FINISHED' if raw_status in _FINISHED_STATUSES else
        'UPCOMING' if raw_status in _UPCOMING_STATUSES else 'UNKNOWN'
    )
    return {
        'id': f"api-football:{record.get('id')}" if record.get('id') is not None else None,
        'provider': 'api-football',
        'homeTeam': _normalize_api_team(teams.get('home') or {}),
        'awayTeam': _normalize_api_team(teams.get('away') or {}),
        'competition': {
            'id': league.get('id'),
            'name': league.get('name') or 'Competition',
            'code': None,
            'emblem': league.get('logo'),
        },
        'kickoff': record.get('date'),
        'status': status,
        'statusDetail': status_data.get('long') or raw_status,
        'minute': _live_minute(status_data.get('elapsed')) if status == 'LIVE' else None,
        'source': 'api-football',
        'lastUpdated': None,
        'events': [],
        'score': {
            'home': goals.get('home') if isinstance(goals.get('home'), int) else None,
            'away': goals.get('away') if isinstance(goals.get('away'), int) else None,
        },
        'videos': [],
        'playback': {
            'available': False,
            'type': None,
            'provider': None,
            'url': None,
            'embedAllowed': False,
        },
    }


def _event(event_type: str, minute: Any, team: Dict[str, Any], player: Any,
           detail: Optional[str] = None, extra_minute: Any = None) -> Dict[str, Any]:
    return {
        'type': event_type,
        'detail': detail,
        'minute': minute if isinstance(minute, int) else None,
        'extraMinute': extra_minute if isinstance(extra_minute, int) else None,
        'teamId': (team or {}).get('id'),
        'teamName': (team or {}).get('name'),
        'playerName': player if isinstance(player, str) else None,
    }


def _football_data_events(match: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Goals, cards and substitutions; football-data.org sends them only on plans that include them."""
    events = []
    for goal in match.get('goals') or []:
        events.append(_event('goal', goal.get('minute'), goal.get('team'),
                             (goal.get('scorer') or {}).get('name'), goal.get('type'), goal.get('injuryTime')))
    for booking in match.get('bookings') or []:
        events.append(_event('card', booking.get('minute'), booking.get('team'),
                             (booking.get('player') or {}).get('name'), booking.get('card')))
    for change in match.get('substitutions') or []:
        events.append(_event('substitution', change.get('minute'), change.get('team'),
                             (change.get('playerIn') or {}).get('name'), 'in'))
    return sorted(events, key=lambda event: (event['minute'] is None, event['minute'] or 0, event['extraMinute'] or 0))


def normalize_api_football_events(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """API-Football fixture events in the same shape as football-data.org's."""
    kinds = {'Goal': 'goal', 'Card': 'card', 'subst': 'substitution', 'Var': 'var'}
    normalized = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        timing = event.get('time') or {}
        normalized.append(_event(
            kinds.get(event.get('type'), str(event.get('type') or 'other').lower()),
            timing.get('elapsed'), event.get('team'), (event.get('player') or {}).get('name'),
            event.get('detail'), timing.get('extra'),
        ))
    return normalized


def normalize_football_data_team(team: Dict[str, Any], competition_id: Any = None) -> Dict[str, Any]:
    raw_id = team.get('id')
    return {
        'id': f'football-data:{raw_id}' if raw_id is not None else None,
        'provider': 'football-data',
        'competitionId': competition_id,
        'name': team.get('name') or 'Unknown team',
        'shortName': team.get('shortName'),
        'tla': team.get('tla'),
        'crest': team.get('crest'),
        'venue': team.get('venue'),
        'founded': team.get('founded') if isinstance(team.get('founded'), int) else None,
        'lastUpdated': team.get('lastUpdated'),
    }


def normalize_api_football_team(item: Dict[str, Any], competition_id: Any = None) -> Dict[str, Any]:
    team = item.get('team') or {}
    venue = item.get('venue') or {}
    raw_id = team.get('id')
    return {
        'id': f'api-football:{raw_id}' if raw_id is not None else None,
        'provider': 'api-football',
        'competitionId': competition_id,
        'name': team.get('name') or 'Unknown team',
        'shortName': team.get('code') or team.get('name'),
        'tla': team.get('code'),
        'crest': team.get('logo'),
        'venue': venue.get('name'),
        'founded': team.get('founded') if isinstance(team.get('founded'), int) else None,
        'lastUpdated': None,
    }


def _normalize_api_team(team: Dict[str, Any]) -> Dict[str, Any]:
    return {
        'id': team.get('id'),
        'name': team.get('name') or 'Unknown team',
        'shortName': team.get('name'),
        'crest': team.get('logo'),
    }


# ---------------------------------------------------------------------------
# Sportmonks (API v3). State ids are from docs.sportmonks.com/v3/definitions/states;
# short names are not unique, so matches are classified by id.
# ---------------------------------------------------------------------------
_SM_LIVE_STATES = {2, 3, 4, 6, 9, 21, 22, 23, 25}   # 1st half, HT, break, ET, penalties, ET break, 2nd half, ET 2nd half, pens break
_SM_FINISHED_STATES = {5, 7, 8, 14, 17}              # FT, AET, after penalties, walk over, awarded
_SM_UPCOMING_STATES = {1}                            # not started
_SM_COMPETITION_PREFIX = 'sportmonks:'

# football-data.org competitions left off the Competitions page (by code): tournaments that sit
# between editions most of the time, with no table to show (the API answers 404 for standings).
# EC = European Championship, CLI = Copa Libertadores. Remove a code to list it again.
HIDDEN_COMPETITION_CODES = frozenset({'EC', 'CLI'})


def _sportmonks_ids(competition_id: str) -> Tuple[int, int]:
    """(league id, season id) of a HomeFlix Sportmonks competition id 'sportmonks:<league>:<season>'."""
    parts = competition_id.split(':')
    if len(parts) != 3 or parts[0] != 'sportmonks' or not parts[1].isdigit() or not parts[2].isdigit():
        raise FootballProviderError('Invalid competition identifier', 400)
    return int(parts[1]), int(parts[2])


def _sm_sides(fixture: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """(home, away) participants. Sportmonks gives meta.location, not an order to rely on."""
    home: Dict[str, Any] = {}
    away: Dict[str, Any] = {}
    unplaced = []
    for participant in fixture.get('participants') or []:
        if not isinstance(participant, dict):
            continue
        location = (participant.get('meta') or {}).get('location')
        if location == 'home':
            home = participant
        elif location == 'away':
            away = participant
        else:
            unplaced.append(participant)
    if not home and unplaced:
        home = unplaced.pop(0)
    if not away and unplaced:
        away = unplaced.pop(0)
    return home, away


def _sm_team(participant: Dict[str, Any]) -> Dict[str, Any]:
    name = participant.get('name') or 'Unknown team'
    return {
        'id': participant.get('id'),
        'name': name,
        'shortName': name,
        'tla': participant.get('short_code'),
        'crest': participant.get('image_path'),
    }


def _sm_kickoff(fixture: Dict[str, Any]) -> Optional[str]:
    """Kickoff as an ISO UTC string. The Unix timestamp is preferred: starting_at has no timezone."""
    stamp = fixture.get('starting_at_timestamp')
    if isinstance(stamp, int) and not isinstance(stamp, bool):
        return datetime.fromtimestamp(stamp, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    text = fixture.get('starting_at')
    if isinstance(text, str) and len(text) >= 19:
        return text[:19].replace(' ', 'T') + 'Z'
    return None


def _sm_score(fixture: Dict[str, Any]) -> Optional[Dict[str, Optional[int]]]:
    """The CURRENT score (live, or final including extra time) as {'home', 'away'}."""
    score: Dict[str, Optional[int]] = {'home': None, 'away': None}
    for entry in fixture.get('scores') or []:
        if not isinstance(entry, dict) or entry.get('description') != 'CURRENT':
            continue
        detail = entry.get('score')
        for item in (detail if isinstance(detail, list) else [detail]):  # the docs show both shapes
            if isinstance(item, dict) and item.get('participant') in ('home', 'away') \
                    and isinstance(item.get('goals'), int):
                score[item['participant']] = item['goals']
    return score if score['home'] is not None or score['away'] is not None else None


def _sm_ticking_period(fixture: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return next((period for period in fixture.get('periods') or []
                 if isinstance(period, dict) and period.get('ticking')), None)


def _sm_minute(fixture: Dict[str, Any]) -> Optional[int]:
    """Minute of play from the period that is ticking now; None when the clock is not running."""
    period = _sm_ticking_period(fixture)
    return period['minutes'] if period and isinstance(period.get('minutes'), int) else None


def _sm_clock(fixture: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What the page needs to run the match clock in minutes and seconds, or None when it is stopped.

    periodStartedAt + countsFrom (the period's start, and the minute it starts at: 0, 45, 90, 105)
    give the exact clock at any moment, however old the cached answer is. elapsedSeconds is the
    clock when Sportmonks answered, for a period sent without its start time."""
    period = _sm_ticking_period(fixture)
    if not period:
        return None
    counts_from = period.get('counts_from') if isinstance(period.get('counts_from'), int) else None
    started = period.get('started')
    clock: Dict[str, Any] = {'periodStartedAt': None, 'countsFrom': counts_from, 'elapsedSeconds': None}
    if isinstance(started, (int, float)) and started > 0 and counts_from is not None:
        clock['periodStartedAt'] = datetime.fromtimestamp(started, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    if isinstance(period.get('minutes'), int):
        seconds = period.get('seconds') if isinstance(period.get('seconds'), int) else 0
        clock['elapsedSeconds'] = period['minutes'] * 60 + seconds
    return clock if clock['periodStartedAt'] or clock['elapsedSeconds'] is not None else None


def normalize_sportmonks_match(fixture: Dict[str, Any]) -> Dict[str, Any]:
    """Convert one Sportmonks fixture (with participants, scores, state, league, periods) to HomeFlix's model."""
    state = fixture.get('state') or {}
    state_id = fixture.get('state_id') if isinstance(fixture.get('state_id'), int) else state.get('id')
    status = ('LIVE' if state_id in _SM_LIVE_STATES else
              'FINISHED' if state_id in _SM_FINISHED_STATES else
              'UPCOMING' if state_id in _SM_UPCOMING_STATES else 'UNKNOWN')
    home, away = _sm_sides(fixture)
    league = fixture.get('league') or {}
    raw_id = fixture.get('id')
    return {
        'id': f'sportmonks:{raw_id}' if raw_id is not None else None,
        'provider': 'sportmonks',
        'homeTeam': _sm_team(home),
        'awayTeam': _sm_team(away),
        'competition': {
            'id': league.get('id') if league.get('id') is not None else fixture.get('league_id'),
            'name': league.get('name') or 'Competition',
            'code': league.get('short_code'),
            'emblem': league.get('image_path'),
        },
        'kickoff': _sm_kickoff(fixture),
        'status': status,
        'statusDetail': state.get('name') or state.get('short_name') or 'UNKNOWN',
        'minute': _sm_minute(fixture) if status == 'LIVE' else None,
        'clock': _sm_clock(fixture) if status == 'LIVE' else None,
        'score': _sm_score(fixture) if status in ('LIVE', 'FINISHED') else None,
        'source': 'sportmonks',
        'lastUpdated': None,
        'events': [],
        'videos': [],
        'playback': {
            'available': False,
            'type': None,
            'provider': None,
            'url': None,
            'embedAllowed': False,
        },
    }


# Sportmonks event type ids (docs.sportmonks.com/v3/definitions/types/events)
def normalize_sportmonks_events(fixture: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Goals, cards, substitutions and VAR checks of a fixture fetched with include=events."""
    home, away = _sm_sides(fixture)
    names = {side.get('id'): side.get('name') for side in (home, away) if side.get('id') is not None}
    kinds = {14: ('goal', None), 15: ('goal', 'Own goal'), 16: ('goal', 'Penalty'),
             17: ('other', 'Missed penalty'), 18: ('substitution', 'in'), 19: ('card', 'Yellow card'),
             20: ('card', 'Red card'), 21: ('card', 'Yellow/Red card'), 10: ('var', None)}
    events = []
    for event in fixture.get('events') or []:
        if not isinstance(event, dict) or event.get('type_id') not in kinds:
            continue  # penalty shootout entries and unknown types are left out
        kind, detail = kinds[event['type_id']]
        team_id = event.get('participant_id')
        events.append(_event(kind, event.get('minute'), {'id': team_id, 'name': names.get(team_id)},
                             event.get('player_name'), detail, event.get('extra_minute')))
    return sorted(events, key=lambda event: (event['minute'] is None, event['minute'] or 0, event['extraMinute'] or 0))


def normalize_sportmonks_team(team: Dict[str, Any], competition_id: Any = None) -> Dict[str, Any]:
    raw_id = team.get('id')
    name = team.get('name') or 'Unknown team'
    return {
        'id': f'sportmonks:{raw_id}' if raw_id is not None else None,
        'provider': 'sportmonks',
        'competitionId': competition_id,
        'name': name,
        'shortName': name,
        'tla': team.get('short_code'),
        'crest': team.get('image_path'),
        'venue': (team.get('venue') or {}).get('name'),
        'founded': team.get('founded') if isinstance(team.get('founded'), int) else None,
        'lastUpdated': None,
    }


def _sm_is_play_off(league: Dict[str, Any]) -> bool:
    """A play-off round attached to a league (Scottish Premiership Play-Offs): a few knockout
    matches with no table of its own. Sportmonks marks it with sub_type 'play-offs'; the name check
    covers a league sent without that field."""
    sub_type = str(league.get('sub_type') or '').casefold().replace('_', '-')
    return sub_type in ('play-offs', 'playoffs') or bool(re.search(r'play-?offs?\b', str(league.get('name') or ''), re.I))


def normalize_sportmonks_competition(league: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A competition-card entry, or None for a league without a current season or a play-off
    round (nothing worth a card: no table, and its matches already show with the league's)."""
    if _sm_is_play_off(league):
        return None
    season = league.get('currentSeason') or league.get('currentseason') or {}
    league_id, season_id = league.get('id'), season.get('id')
    if not isinstance(league_id, int) or not isinstance(season_id, int):
        return None
    country = league.get('country') or {}
    return {
        'id': f'sportmonks:{league_id}:{season_id}',
        'provider': 'sportmonks',
        'name': league.get('name') or 'Competition',
        'code': league.get('short_code'),
        'emblem': league.get('image_path'),
        'area': {'name': country.get('name') or '', 'flag': country.get('image_path')},
        'plan': None,
        'currentSeason': {'startDate': season.get('starting_at'), 'endDate': season.get('ending_at')},
    }


# Sportmonks standing-detail type ids (docs.sportmonks.com/v3/definitions/types/standings)
_SM_STANDING_FIELDS = {129: 'playedGames', 130: 'won', 131: 'draw', 132: 'lost', 133: 'goalsFor',
                       134: 'goalsAgainst', 179: 'goalDifference'}


def normalize_sportmonks_standings(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Standing rows (include=participant;details;group) in football-data.org's table shape."""
    groups: Dict[Any, Dict[str, Any]] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        participant = row.get('participant') or {}
        entry = {
            'position': row.get('position'),
            'team': _sm_team(participant),
            'playedGames': None, 'won': None, 'draw': None, 'lost': None,
            'goalsFor': None, 'goalsAgainst': None, 'goalDifference': None,
            'points': row.get('points'),
        }
        for detail in row.get('details') or []:
            field = _SM_STANDING_FIELDS.get((detail or {}).get('type_id'))
            if field and isinstance(detail.get('value'), int):
                entry[field] = detail['value']
        if entry['goalDifference'] is None and entry['goalsFor'] is not None and entry['goalsAgainst'] is not None:
            entry['goalDifference'] = entry['goalsFor'] - entry['goalsAgainst']
        group = groups.setdefault(row.get('group_id'), {'type': 'TOTAL', 'group': None, 'table': []})
        group['group'] = group['group'] or (row.get('group') or {}).get('name')
        group['table'].append(entry)
    tables = list(groups.values())
    for table in tables:
        table['table'].sort(key=lambda entry: (entry['position'] is None, entry['position'] or 0))
    if len(tables) <= 1:  # one table needs no "Group" heading
        for table in tables:
            table['group'] = None
    return {'provider': 'sportmonks', 'standings': tables}


_SM_GOALS_TOPSCORER, _SM_ASSISTS_TOPSCORER = 208, 209


def normalize_sportmonks_scorers(rows: List[Dict[str, Any]], limit: int = 10) -> List[Dict[str, Any]]:
    """Top scorers (include=player;participant): goal rows ranked, with assists matched by player."""
    assists = {row.get('player_id'): row.get('total') for row in rows or []
               if isinstance(row, dict) and row.get('type_id') == _SM_ASSISTS_TOPSCORER}
    goals = [row for row in rows or [] if isinstance(row, dict) and row.get('type_id') == _SM_GOALS_TOPSCORER]
    goals.sort(key=lambda row: (row.get('position') is None, row.get('position') or 0))
    scorers = []
    for row in goals[:limit]:
        player, team = row.get('player') or {}, row.get('participant') or {}
        total = row.get('total')
        assist = assists.get(row.get('player_id'))
        scorers.append({
            'playerName': player.get('display_name') or player.get('common_name') or player.get('name')
                          or 'Unknown player',
            'nationality': None,
            'team': {'id': team.get('id'), 'name': team.get('name'), 'shortName': team.get('name'),
                     'crest': team.get('image_path')},
            'goals': total if isinstance(total, int) else None,
            'assists': assist if isinstance(assist, int) else None,
            'penalties': None,
            'playedMatches': None,
        })
    return scorers


class FootballFixturesService:
    # Yesterday-to-tomorrow carries live scores: one football-data.org call a minute at most
    LIVE_TTL = 60
    # The Competitions page's data (teams, standings, scorers, fixtures, results) is kept saved
    # by a background job: one call at most every 20 seconds, only while fewer than half of
    # football-data.org's 10 calls a minute are in use, a round every 10 minutes
    WARM_PAUSE_SECONDS = 20
    WARM_ROUND_SECONDS = 600

    def __init__(self, football_data: Optional[FootballDataService] = None,
                 api_football: Optional[APIFootballProvider] = None,
                 store: Optional[FootballStore] = None,
                 sportmonks: Optional[SportmonksProvider] = None):
        self.football_data = football_data or FootballDataService()
        self.api_football = api_football or APIFootballProvider()
        # Main source when SPORTMONKS_API_TOKEN is set; football-data.org is the fallback
        self.sportmonks = sportmonks or SportmonksProvider()
        # Saved copies in the database; None (tests) keeps everything in memory
        self.store = store
        self._warm_lock = threading.Lock()
        self._warm_started = False
        self._warmed_once = set()  # (competition, dataset) of finished seasons: fetched once

    # -- saved copies -------------------------------------------------------

    def _save(self, key: str, provider: str, dataset: str, fetched: List[Dict[str, Any]],
              save, items: List[Dict[str, Any]]) -> None:
        """Saves freshly fetched data, at most once a minute per key. A stale copy is only logged."""
        if self.store is None or not items:
            return
        stale = [entry for entry in fetched if entry.get('stale')]
        if not self.store.due(f'{"stale" if stale else "save"}:{key}'):
            return
        if stale:
            self.store.log_sync(provider, dataset, 'stale', len(items), stale[0].get('error'))
            return
        self.store.log_sync(provider, dataset, 'ok', save(items))

    def _from_store(self, key: str, provider: str, dataset: str, load, exc: FootballProviderError):
        """The saved copy when a provider fails; the provider's error when there is none."""
        if self.store is None or exc.status_code in (400, 404):
            raise exc
        saved = load()
        if not saved:
            raise exc
        items = saved if isinstance(saved, list) else [saved]
        saved_at = min((item.get('savedAt') for item in items if item.get('savedAt')), default=None)
        note_source('database', dataset, saved_at, stale=True, error=str(exc))
        if self.store.due(f'failed:{key}'):
            self.store.log_sync(provider, dataset, 'failed', len(items), str(exc))
        logger.info('%s failed (%s); serving %s saved %s', provider, exc, dataset, saved_at)
        return saved

    # -- data ---------------------------------------------------------------

    def teams(self, competition_id: str) -> List[Dict[str, Any]]:
        """Teams of one competition, as its provider lists them."""
        provider = ('sportmonks' if competition_id.startswith(_SM_COMPETITION_PREFIX) else
                    'api-football' if competition_id.startswith('api-football:') else 'football-data')
        try:
            with collect_sources() as fetched:
                teams = self._fetch_teams(competition_id)
        except FootballProviderError as exc:
            return self._from_store(f'teams:{competition_id}', provider, 'teams',
                                    lambda: self.store.load_teams(competition_id), exc)
        self._save(f'teams:{competition_id}', provider, 'teams', fetched,
                   lambda items: self.store.save_teams(competition_id, items), teams)
        return teams

    def _fetch_teams(self, competition_id: str) -> List[Dict[str, Any]]:
        if competition_id.startswith(_SM_COMPETITION_PREFIX):
            _, season_id = _sportmonks_ids(competition_id)
            return [normalize_sportmonks_team(team, competition_id) for team in self.sportmonks.teams(season_id)
                    if isinstance(team, dict)]
        if competition_id.startswith('api-football:'):
            parts = competition_id.split(':')
            if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
                raise FootballProviderError('Invalid competition identifier', 400)
            return [normalize_api_football_team(item, competition_id)
                    for item in self.api_football.teams(int(parts[1]), int(parts[2]))]
        if not competition_id.isdigit():
            raise FootballProviderError('Invalid competition identifier', 400)
        payload = self.football_data.teams(int(competition_id))
        return [normalize_football_data_team(team, competition_id) for team in payload.get('teams') or []]

    def competitions(self) -> List[Dict[str, Any]]:
        try:
            with collect_sources() as fetched:
                competitions = self._fetch_competitions()
        except FootballProviderError as exc:
            competitions = self._from_store('competitions', 'football-data', 'competitions',
                                            self.store.load_competitions if self.store else list, exc)
            return self._with_team_counts(competitions)
        self._save('competitions', 'football-data', 'competitions', fetched,
                   self.store.save_competitions if self.store else None, competitions)
        competitions = self._with_team_counts(competitions)
        self._keep_competitions_saved()
        return competitions

    def _with_team_counts(self, competitions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Adds teamCount (None until the competition's team list has been saved)."""
        counts = self.store.team_counts() if self.store is not None else {}
        enriched = []
        for item in competitions:
            raw_id = str(item.get('id'))
            key = raw_id if raw_id.startswith(('api-football:', _SM_COMPETITION_PREFIX)) else f'football-data:{raw_id}'
            enriched.append({**item, 'teamCount': counts.get(key)})
        return enriched

    def _keep_competitions_saved(self) -> None:
        """Starts, once, the background job that keeps every competition's tabs saved."""
        if self.store is None:
            return
        with self._warm_lock:
            if self._warm_started:
                return
            self._warm_started = True

        def run() -> None:
            while True:
                try:
                    self._save_competitions_round()
                except Exception as exc:  # a background job: log and go on
                    logger.info('Saving competition data paused: %s', exc)
                time.sleep(self.WARM_ROUND_SECONDS)

        threading.Thread(target=run, name='football-competitions', daemon=True).start()

    def _save_competitions_round(self) -> None:
        """One pass: each dataset is fetched only when its saved copy is older than its cache time."""
        today = datetime.now(timezone.utc).date().isoformat()
        for item in self.football_data.competitions():
            competition_id = item.get('id')
            # Hidden ones are never opened: don't spend the free plan's 10 calls a minute on them
            if not isinstance(competition_id, int) or (item.get('code') or '').upper() in HIDDEN_COMPETITION_CODES:
                continue
            key = str(competition_id)
            ended = ((item.get('currentSeason') or {}).get('endDate') or '9999') < today
            jobs = [
                ('teams', lambda: self.teams(key)),
                ('standings', lambda: self.football_data.standings(competition_id)),
                ('scorers', lambda: self.scorers(key)),
                ('recent', lambda: self.competition_matches(key, 'recent')),
            ]
            if not ended:
                jobs.append(('upcoming', lambda: self.competition_matches(key, 'upcoming')))
            for name, job in jobs:
                if (key, name) in self._warmed_once:
                    continue
                # Visitors come first: wait while half of this minute's calls are already used
                for _ in range(30):
                    if football_data_limiter.used() < football_data_limiter.limit // 2:
                        break
                    time.sleep(self.WARM_PAUSE_SECONDS / 2)
                calls_before = football_data_limiter.total
                try:
                    job()
                except Exception as exc:
                    logger.info('Competition %s %s not saved: %s', key, name, exc)
                else:
                    if ended:  # a finished season no longer changes
                        self._warmed_once.add((key, name))
                if football_data_limiter.total != calls_before:
                    time.sleep(self.WARM_PAUSE_SECONDS)

    def competition_matches(self, competition_id: str, kind: str, limit: int = 10) -> List[Dict[str, Any]]:
        """The next (kind='upcoming') or latest (kind='recent') matches of one competition."""
        if kind not in ('upcoming', 'recent'):
            raise FootballProviderError('kind must be upcoming or recent', 400)
        if competition_id.startswith(_SM_COMPETITION_PREFIX):
            league_id, _ = _sportmonks_ids(competition_id)
            today = datetime.now(timezone.utc).date()
            # A season's fixtures are long lists: ask for the 90 days on the side that is wanted
            start, end = (today, today + timedelta(days=90)) if kind == 'upcoming' \
                else (today - timedelta(days=90), today)
            raw = self.sportmonks.fixtures_between(start.isoformat(), end.isoformat(), league_id=league_id)
            return self._pick_competition_matches(
                [normalize_sportmonks_match(fixture) for fixture in raw if isinstance(fixture, dict)], kind, limit)
        if not competition_id.isdigit():
            raise FootballProviderError('Fixtures are only available for football-data.org and Sportmonks competitions', 404)
        raw = self.football_data.competition_matches(
            int(competition_id), 'SCHEDULED,TIMED' if kind == 'upcoming' else 'FINISHED')
        return self._pick_competition_matches([normalize_football_data_match(match) for match in raw], kind, limit)

    @staticmethod
    def _pick_competition_matches(matches: List[Dict[str, Any]], kind: str, limit: int) -> List[Dict[str, Any]]:
        if kind == 'upcoming':
            started_by = datetime.now(timezone.utc) - _UPCOMING_GRACE
            matches = [match for match in matches
                       if match['status'] == 'UPCOMING' and not _kicked_off_before(match, started_by)]
            return sorted(matches, key=lambda match: match.get('kickoff') or '')[:limit]
        matches = [match for match in matches if match['status'] == 'FINISHED']
        return sorted(matches, key=lambda match: match.get('kickoff') or '', reverse=True)[:limit]

    def scorers(self, competition_id: str) -> List[Dict[str, Any]]:
        """Top scorers of one competition, when its provider supplies them."""
        if competition_id.startswith(_SM_COMPETITION_PREFIX):
            _, season_id = _sportmonks_ids(competition_id)
            return normalize_sportmonks_scorers(self.sportmonks.topscorers(season_id))
        if not competition_id.isdigit():
            raise FootballProviderError('Top scorers are only available for football-data.org competitions', 404)
        payload = self.football_data.scorers(int(competition_id))
        scorers = []
        for item in payload.get('scorers') or []:
            player, team = item.get('player') or {}, item.get('team') or {}
            scorers.append({
                'playerName': player.get('name') or 'Unknown player',
                'nationality': player.get('nationality'),
                'team': {'id': team.get('id'), 'name': team.get('name'), 'shortName': team.get('shortName'),
                         'crest': team.get('crest')},
                'goals': item.get('goals') if isinstance(item.get('goals'), int) else None,
                'assists': item.get('assists') if isinstance(item.get('assists'), int) else None,
                'penalties': item.get('penalties') if isinstance(item.get('penalties'), int) else None,
                'playedMatches': item.get('playedMatches') if isinstance(item.get('playedMatches'), int) else None,
            })
        return scorers

    def _fetch_competitions(self) -> List[Dict[str, Any]]:
        """Sportmonks' leagues first (when configured), then the others that it does not list."""
        primary: List[Dict[str, Any]] = []
        if self.sportmonks.enabled:
            try:
                primary = [item for item in map(normalize_sportmonks_competition, self.sportmonks.leagues())
                           if item]
            except FootballProviderError as exc:
                logger.info('Sportmonks competitions unavailable (%s); using the other providers', exc)
        try:
            others = [item for item in self._fetch_other_competitions()
                      if (item.get('code') or '').upper() not in HIDDEN_COMPETITION_CODES]
        except FootballProviderError:
            if not primary:
                raise
            return primary
        listed = {((item.get('name') or '').casefold(), ((item.get('area') or {}).get('name') or '').casefold())
                  for item in primary}
        return primary + [item for item in others
                          if ((item.get('name') or '').casefold(),
                              ((item.get('area') or {}).get('name') or '').casefold()) not in listed]

    def _fetch_other_competitions(self) -> List[Dict[str, Any]]:
        try:
            competitions = self.football_data.competitions()
        except FootballProviderError:
            if not self.api_football.enabled:
                raise
            competitions = []
        if not self.api_football.enabled:
            return competitions
        try:
            secondary = self.api_football.competitions()
        except FootballProviderError as exc:
            if not competitions:
                raise
            logger.info('Using football-data.org competitions only: %s', exc)
            return competitions

        known = {
            ((item.get('name') or '').casefold(), ((item.get('area') or {}).get('name') or '').casefold())
            for item in competitions
        }
        for item in secondary:
            league = item.get('league') or {}
            country = item.get('country') or {}
            seasons = item.get('seasons') or []
            current = next((season for season in seasons if season.get('current')), None)
            name, area = league.get('name') or 'Competition', country.get('name') or ''
            league_id, season_year = league.get('id'), (current or {}).get('year')
            if not isinstance(league_id, int) or not isinstance(season_year, int):
                continue
            key = (name.casefold(), area.casefold())
            if key in known:
                continue
            known.add(key)
            competitions.append({
                'id': f'api-football:{league_id}:{season_year}',
                'provider': 'api-football',
                'name': name,
                'emblem': league.get('logo'),
                'area': {'name': area},
                'plan': None,
                'currentSeason': {
                    'startDate': (current or {}).get('start'),
                    'endDate': (current or {}).get('end'),
                },
            })
        return competitions

    def matches(self, window: str = 'upcoming') -> List[Dict[str, Any]]:
        date_from, date_to = self._date_window(window)
        if not self.sportmonks.enabled:
            return self._other_matches(window, date_from, date_to)
        if window == 'live':
            return self._live_matches(date_from, date_to)
        found, sportmonks_error = self._sportmonks_matches(window, date_from, date_to)
        if found:
            return found
        # Sportmonks failed, is out of plan for these leagues, or has nothing: football-data.org may have some
        try:
            return self._other_matches(window, date_from, date_to)
        except FootballProviderError as exc:
            if sportmonks_error is None:
                # Sportmonks answered and there are none (e.g. no live match right now): that is the answer,
                # whatever the fallback says
                logger.info('Sportmonks has no %s matches; the fallback failed too: %s', window, exc)
                return []
            # Both failed: report Sportmonks first, it is the source that should have answered
            raise FootballProviderError(f'{sportmonks_error} (fallback: {exc})',
                                        sportmonks_error.status_code) from None

    def _live_matches(self, date_from, date_to) -> List[Dict[str, Any]]:
        """Sportmonks' live matches, then the fallback's for the games Sportmonks does not cover.

        football-data.org's free plan is delayed and has no minute: it still says IN_PLAY for a game
        Sportmonks reports finished. So a fallback match is dropped when Sportmonks has a fixture in
        the same competition at the same kickoff (yesterday to tomorrow): Sportmonks' word wins."""
        live, sportmonks_error = self._sportmonks_matches('live', date_from, date_to)
        covered = {_same_game_key(match) for match in live}
        if sportmonks_error is None:
            today = datetime.now(timezone.utc).date()
            try:
                around_today = self.sportmonks.fixtures_between(
                    (today - timedelta(days=1)).isoformat(), (today + timedelta(days=1)).isoformat(),
                    cache_seconds=self.sportmonks.LIVE_TTL)
            except FootballProviderError as exc:
                logger.info("Can't tell which games Sportmonks covers today (%s)", exc)
                around_today = []
            covered |= {_same_game_key(normalize_sportmonks_match(fixture))
                        for fixture in around_today if isinstance(fixture, dict)}
        covered.discard(None)
        try:
            others = self._other_matches('live', date_from, date_to)
        except FootballProviderError as exc:
            if sportmonks_error is None:
                # Sportmonks answered: its live list stands, whatever the fallback says
                logger.info('Live scores from Sportmonks only; the fallback failed: %s', exc)
                return live
            # Both failed: report Sportmonks first, it is the source that should have answered
            raise FootballProviderError(f'{sportmonks_error} (fallback: {exc})',
                                        sportmonks_error.status_code) from None
        others = [match for match in others if _same_game_key(match) not in covered]
        return sorted(live + others, key=lambda match: match.get('kickoff') or '')

    def _other_matches(self, window: str, date_from, date_to) -> List[Dict[str, Any]]:
        """football-data.org's matches for the window, with API-Football for extra live scores."""
        try:
            with collect_sources() as fetched:
                matches = self.football_data.matches(date_from.isoformat(), date_to.isoformat())
                # football-data.org sometimes answers a long date range with a saved copy that is hours or a
                # day old (finished games still "scheduled"). Short ranges come back current, so yesterday to
                # tomorrow is asked for on its own and its newer copies of those matches win.
                today = datetime.now(timezone.utc).date()
                try:
                    around_today = self.football_data.matches(
                        (today - timedelta(days=1)).isoformat(), (today + timedelta(days=1)).isoformat(),
                        cache_seconds=self.LIVE_TTL)
                except FootballProviderError as exc:
                    logger.info('Using the long-range football-data.org answer only: %s', exc)
                    around_today = []
                matches = _newest_copies(matches, around_today)
        except FootballProviderError as exc:
            if window == 'live':
                # A saved live score would be out of date: live scores come from a provider or not at all
                if not self.api_football.enabled:
                    raise
                return [
                    normalize_api_football_match(fixture)
                    for fixture in self.api_football.live_fixtures()
                ]
            normalized = self._from_store(
                'matches', 'football-data', 'matches',
                lambda: self.store.load_matches(date_from, date_to), exc)
        else:
            if window == 'live' and fetched and all(entry.get('stale') for entry in fetched):
                # A saved copy can't tell which matches are being played now
                raise FootballProviderError(
                    'Live scores are unavailable right now: the football data provider limit was reached', 503)
            normalized = [normalize_football_data_match(match) for match in matches]
            self._save('matches', 'football-data', 'matches', fetched,
                       self.store.save_matches if self.store else None, normalized)
        if window == 'live':
            normalized = [match for match in normalized if match['status'] == 'LIVE']
            if self.api_football.enabled:
                try:
                    secondary = [
                        normalize_api_football_match(fixture)
                        for fixture in self.api_football.live_fixtures()
                    ]
                except FootballProviderError as exc:
                    logger.info('Using football-data.org live scores only: %s', exc)
                else:
                    seen = {
                        (match['homeTeam']['name'].casefold(), match['awayTeam']['name'].casefold())
                        for match in normalized
                    }
                    for match in secondary:
                        teams = (
                            match['homeTeam']['name'].casefold(),
                            match['awayTeam']['name'].casefold(),
                        )
                        if teams not in seen:
                            normalized.append(match)
                            seen.add(teams)
        elif window in ('upcoming', 'week'):
            # Never list a match whose kickoff has clearly passed, whatever the provider's status says
            started_by = datetime.now(timezone.utc) - _UPCOMING_GRACE
            normalized = [match for match in normalized
                          if match['status'] == 'UPCOMING' and not _kicked_off_before(match, started_by)]
        elif window == 'recent':
            normalized = [match for match in normalized if match['status'] == 'FINISHED']
        return sorted(normalized, key=lambda match: match.get('kickoff') or '')

    def _sportmonks_matches(self, window: str, date_from,
                            date_to) -> Tuple[List[Dict[str, Any]], Optional[FootballProviderError]]:
        """(the window's matches from Sportmonks, None), or ([], the error) when it failed. Never raises."""
        try:
            with collect_sources() as fetched:
                if window == 'live':
                    raw = self.sportmonks.live_fixtures()
                else:
                    raw = self.sportmonks.fixtures_between(date_from.isoformat(), date_to.isoformat())
                    # The 14-day window is cached for minutes; yesterday to tomorrow is kept fresher so
                    # scores and kickoffs of today's matches are current. Its copies win.
                    today = datetime.now(timezone.utc).date()
                    try:
                        around_today = self.sportmonks.fixtures_between(
                            (today - timedelta(days=1)).isoformat(), (today + timedelta(days=1)).isoformat(),
                            cache_seconds=self.sportmonks.LIVE_TTL)
                    except FootballProviderError as exc:
                        logger.info('Using the long-range Sportmonks answer only: %s', exc)
                        around_today = []
                    fresh = {item.get('id') for item in around_today if isinstance(item, dict)}
                    raw = [item for item in raw if isinstance(item, dict) and item.get('id') not in fresh] \
                        + [item for item in around_today if isinstance(item, dict)]
        except FootballProviderError as exc:
            logger.info('Sportmonks matches unavailable (%s); trying football-data.org', exc)
            return [], exc
        if window == 'live' and fetched and all(entry.get('stale') for entry in fetched):
            # A saved copy can't tell which matches are being played now
            return [], FootballProviderError(
                'Live scores are unavailable right now: the Sportmonks request limit was reached', 503)
        normalized = [normalize_sportmonks_match(fixture) for fixture in raw if isinstance(fixture, dict)]
        if window != 'live':
            self._save('matches', 'sportmonks', 'matches', fetched,
                       self.store.save_matches if self.store else None, normalized)
        if window == 'live':
            normalized = [match for match in normalized if match['status'] == 'LIVE']
            _stamp_clocks(normalized, fetched)
        elif window in ('upcoming', 'week'):
            started_by = datetime.now(timezone.utc) - _UPCOMING_GRACE
            normalized = [match for match in normalized
                          if match['status'] == 'UPCOMING' and not _kicked_off_before(match, started_by)]
        else:  # recent
            normalized = [match for match in normalized if match['status'] == 'FINISHED']
        return sorted(normalized, key=lambda match: match.get('kickoff') or ''), None

    def match(self, provider_match_id: str) -> Dict[str, Any]:
        provider_match_id = provider_match_id.strip()
        if provider_match_id.isdigit():
            # A link with only the number: football-data.org is the main source of match ids
            provider_match_id = f'football-data:{provider_match_id}'
        provider, separator, raw_id = provider_match_id.partition(':')
        if not separator or provider not in ('football-data', 'api-football', 'sportmonks') or not raw_id.isdigit():
            raise FootballProviderError('This match link is not valid. Open the match from the fixtures list.', 404)
        try:
            with collect_sources() as fetched:
                match = self._fetch_match(provider, int(raw_id))
            _stamp_clocks([match], fetched)
        except FootballProviderError as exc:
            return self._from_store(f'match:{provider_match_id}', provider, 'match',
                                    lambda: self.store.load_match(provider_match_id), exc)
        self._save(f'match:{provider_match_id}', provider, 'match', fetched,
                   self.store.save_matches if self.store else None, [match])
        return match

    def _fetch_match(self, provider: str, raw_id: int) -> Dict[str, Any]:
        if provider == 'sportmonks':
            fixture = self.sportmonks.fixture(raw_id)
            match = normalize_sportmonks_match(fixture)
            match['events'] = normalize_sportmonks_events(fixture)
            return match
        if provider == 'api-football':
            details = self.api_football.match_details(raw_id)
            match = normalize_api_football_match(details['fixture'])
            match.update({
                'events': normalize_api_football_events(details['events']),
                'lineups': details['lineups'],
                'statistics': details['statistics'],
            })
            return match
        match = self.football_data.match(raw_id)
        if not match:
            raise FootballProviderError('Match not found', 404)
        return normalize_football_data_match(match)

    def standings(self, competition_id: str) -> Dict[str, Any]:
        if competition_id.startswith(_SM_COMPETITION_PREFIX):
            _, season_id = _sportmonks_ids(competition_id)
            return normalize_sportmonks_standings(self.sportmonks.standings(season_id))
        if competition_id.startswith('api-football:'):
            parts = competition_id.split(':')
            if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
                raise FootballProviderError('Invalid competition identifier', 400)
            payload = self.api_football.standings(int(parts[1]), int(parts[2]))
            league = ((payload[0].get('league') or {}) if payload else {})
            tables = league.get('standings') or []
            rows = tables[0] if tables else []
            return {
                'provider': 'api-football',
                'standings': [{
                    'type': 'TOTAL',
                    'table': [{
                        'position': row.get('rank'),
                        'team': {'name': (row.get('team') or {}).get('name'),
                                 'crest': (row.get('team') or {}).get('logo')},
                        'playedGames': ((row.get('all') or {}).get('played')),
                        'points': row.get('points'),
                    } for row in rows],
                }],
            }
        if not competition_id.isdigit():
            raise FootballProviderError('Invalid competition identifier', 400)
        return self.football_data.standings(int(competition_id))

    @staticmethod
    def _date_window(window: str) -> Tuple[Any, Any]:
        if window not in ('live', 'upcoming', 'recent', 'week'):
            raise FootballProviderError('window must be live, upcoming, recent, or week', 400)
        today = datetime.now(timezone.utc).date()
        # All dashboard panels share the same date window and provider cache entries.
        return today - timedelta(days=7), today + timedelta(days=7)


class LiveScoreService:
    def __init__(self, fixtures_service: Optional[FootballFixturesService] = None):
        self.fixtures_service = fixtures_service or FootballFixturesService()

    def live_matches(self) -> List[Dict[str, Any]]:
        return self.fixtures_service.matches('live')


class VideoProviderService:
    def __init__(self, scorebat: Optional[ScoreBatProvider] = None):
        self.scorebat = scorebat or ScoreBatProvider()

    def videos(self) -> List[Dict[str, Any]]:
        return self.scorebat.feed()


class MatchAvailabilityService:
    """Playback for a match: only streams an admin verified and football_streaming.authorize() accepts."""

    def __init__(self, registry=None):
        self._registry = registry

    @property
    def registry(self):
        if self._registry is None:
            from football_streaming import streaming_registry
            self._registry = streaming_registry
        return self._registry

    def availability(self, match: Dict[str, Any], country: Optional[str] = None) -> Dict[str, Any]:
        return self.registry.availability(match, country)


_football_store = FootballStore()
# Every provider answer is also saved in the database (served after restarts and when limits are reached)
football_providers.snapshot_store = _football_store
football_fixtures_service = FootballFixturesService(store=_football_store)
live_score_service = LiveScoreService(football_fixtures_service)
video_provider_service = VideoProviderService()
match_availability_service = MatchAvailabilityService()


def sports_provider_registry() -> List[Dict[str, Any]]:
    providers = [provider for provider in provider_registry()
                 if provider.get('type') != 'official_viewing_link']  # listed by streamingProviders
    store = football_fixtures_service.store
    if store is not None:
        for provider in providers:
            if provider.get('id') in ('football-data', 'api-football', 'sportmonks'):
                provider['lastSync'] = store.last_sync(provider['id'])
    return providers
