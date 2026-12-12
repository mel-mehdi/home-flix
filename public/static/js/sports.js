(function () {
    'use strict';

    const page = document.querySelector('.sports-page');
    if (!page) return;

    const section = page.dataset.section || 'sports';
    const initialMatchId = page.dataset.matchId || '';
    const statusNode = document.getElementById('sportsStatus');
    let iframeTimer = null;
    let activeVideoId = null;

    function setStatus(message, isError) {
        statusNode.textContent = message;
        if (isError) statusNode.dataset.error = 'true';
        else delete statusNode.dataset.error;
    }

    async function getJson(url) {
        const response = await fetch(url, { credentials: 'same-origin' });
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.error || 'Football data is unavailable.');
        return payload;
    }

    function escapeText(value) {
        return typeof value === 'string' ? value : '';
    }

    function formatDate(value) {
        if (!value) return 'Kickoff time unavailable';
        const date = new Date(value);
        if (Number.isNaN(date.getTime())) return 'Kickoff time unavailable';
        return new Intl.DateTimeFormat(undefined, {
            dateStyle: 'medium',
            timeStyle: 'short',
        }).format(date);
    }

    // Team crests and competition emblems: only https images, hidden if they fail to load
    function createLogo(url, className) {
        if (typeof url !== 'string' || !url.startsWith('https://')) return null;
        const image = document.createElement('img');
        image.className = className;
        image.src = url;
        image.alt = '';
        image.loading = 'lazy';
        image.decoding = 'async';
        image.referrerPolicy = 'no-referrer';
        image.addEventListener('error', () => image.remove());
        return image;
    }

    function createTeam(team, fallback, side) {
        const node = document.createElement('span');
        node.className = `sports-match-team is-${side}`;
        const name = document.createElement('span');
        name.className = 'sports-match-team-name';
        name.textContent = escapeText(team && (team.shortName || team.name)) || fallback;
        if (team && team.name) node.title = team.name;
        const crest = createLogo(team && team.crest, 'sports-crest');
        if (crest) node.append(crest);
        node.append(name);
        return node;
    }

    function createMatchCard(match) {
        const article = document.createElement('article');
        article.className = 'sports-match-card';

        const topline = document.createElement('div');
        topline.className = 'sports-match-topline';
        const competition = document.createElement('span');
        competition.className = 'sports-match-competition';
        const emblem = createLogo(match.competition && match.competition.emblem, 'sports-emblem');
        if (emblem) competition.append(emblem);
        competition.append(escapeText(match.competition && match.competition.name) || 'Competition');
        const matchStatus = document.createElement('span');
        matchStatus.className = 'sports-match-status';
        matchStatus.textContent = match.status === 'LIVE' ? 'LIVE' :
            match.status === 'FINISHED' ? 'FULL TIME' : 'UPCOMING';
        if (match.status === 'LIVE') matchStatus.classList.add('is-live');
        topline.append(competition, matchStatus);

        const teams = document.createElement('div');
        teams.className = 'sports-match-teams';
        const home = createTeam(match.homeTeam, 'Home', 'home');
        const score = document.createElement('span');
        score.className = 'sports-match-score';
        score.textContent = match.score && Number.isInteger(match.score.home) &&
            Number.isInteger(match.score.away) ? `${match.score.home} – ${match.score.away}` : 'vs';
        const away = createTeam(match.awayTeam, 'Away', 'away');
        teams.append(home, score, away);

        const bottom = document.createElement('div');
        bottom.className = 'sports-match-bottom';
        const date = document.createElement('span');
        date.className = 'sports-match-date';
        date.textContent = formatDate(match.kickoff);
        bottom.append(date);
        if (match.id) {
            const details = document.createElement('a');
            details.className = 'sports-match-link';
            details.href = `/sports/match/${encodeURIComponent(match.id)}`;
            details.textContent = 'Match details';
            bottom.append(details);
        }

        const availability = document.createElement('p');
        availability.className = 'sports-match-note';
        availability.textContent = match.status === 'LIVE'
            ? 'Live score only. No authorized live stream is available through HomeFlix.'
            : 'No match-specific stream has been verified.';

        article.append(topline, teams, bottom, availability);
        return article;
    }

    function renderMatches(id, items, emptyId) {
        const container = document.getElementById(id);
        container.replaceChildren();
        (items || []).forEach(match => container.append(createMatchCard(match)));
        document.getElementById(emptyId).hidden = Boolean(items && items.length);
    }

    function renderCompetitions(items) {
        const container = document.getElementById('competitions');
        container.replaceChildren();
        (items || []).forEach(competition => {
            const card = document.createElement('article');
            card.className = 'sports-competition-card';
            const name = document.createElement('h3');
            name.className = 'sports-competition-name';
            const emblem = createLogo(competition.emblem, 'sports-emblem is-large');
            if (emblem) name.append(emblem);
            name.append(escapeText(competition.name) || 'Competition');
            const info = document.createElement('p');
            const areaName = competition.area && competition.area.name;
            info.textContent = [areaName, competition.plan, competition.currentSeason && competition.currentSeason.startDate]
                .filter(Boolean).join(' · ');
            const toggle = document.createElement('button');
            toggle.type = 'button';
            toggle.className = 'sports-standings-toggle';
            toggle.textContent = 'Load standings';
            const standings = document.createElement('div');
            standings.className = 'sports-standings';
            toggle.addEventListener('click', async function () {
                if (!competition.id) return;
                toggle.disabled = true;
                toggle.textContent = 'Loading…';
                try {
                    const payload = await getJson(`/api/sports/standings/${encodeURIComponent(competition.id)}`);
                    renderStandings(standings, payload);
                    toggle.hidden = true;
                } catch (error) {
                    standings.textContent = error.message;
                    toggle.disabled = false;
                    toggle.textContent = 'Retry standings';
                }
            });
            card.append(name, info, toggle, standings);
            container.append(card);
        });
        document.getElementById('competitionsEmpty').hidden = Boolean(items && items.length);
    }

    function renderStandings(container, payload) {
        const tables = Array.isArray(payload.standings) ? payload.standings : [];
        const total = tables.find(table => table.type === 'TOTAL') || tables[0];
        const rows = total && Array.isArray(total.table) ? total.table : [];
        if (!rows.length) {
            container.textContent = 'No standings are available for this competition.';
            return;
        }
        const table = document.createElement('table');
        const head = document.createElement('thead');
        const headRow = document.createElement('tr');
        ['#', 'Team', 'P', 'Pts'].forEach(label => {
            const th = document.createElement('th');
            th.textContent = label;
            headRow.append(th);
        });
        head.append(headRow);
        const body = document.createElement('tbody');
        rows.forEach(row => {
            const tr = document.createElement('tr');
            [row.position, null, row.playedGames, row.points].forEach((value, index) => {
                const td = document.createElement('td');
                if (index === 1) {
                    td.className = 'sports-standings-team';
                    const crest = createLogo(row.team && row.team.crest, 'sports-crest');
                    if (crest) td.append(crest);
                    td.append(escapeText(row.team && (row.team.shortName || row.team.name)));
                } else {
                    td.textContent = value == null ? '' : String(value);
                }
                tr.append(td);
            });
            body.append(tr);
        });
        table.append(head, body);
        container.replaceChildren(table);
    }

    function trustedScoreBatUrl(value) {
        try {
            const parsed = new URL(value);
            return parsed.protocol === 'https:' &&
                ['scorebat.com', 'www.scorebat.com'].includes(parsed.hostname.toLowerCase())
                ? parsed.href : null;
        } catch (_error) {
            return null;
        }
    }

    function trustedScoreBatEmbedUrl(value) {
        const url = trustedScoreBatUrl(value);
        if (!url) return null;
        try {
            return new URL(url).pathname.startsWith('/embed/') ? url : null;
        } catch (_error) {
            return null;
        }
    }

    function renderVideos(items) {
        const container = document.getElementById('scorebatVideos');
        container.replaceChildren();
        (items || []).forEach(video => {
            const card = document.createElement('article');
            card.className = 'sports-video-card';
            if (video.thumbnail) {
                const image = document.createElement('img');
                image.className = 'sports-video-thumb';
                image.src = video.thumbnail;
                image.alt = '';
                image.loading = 'lazy';
                image.referrerPolicy = 'no-referrer';
                card.append(image);
            } else {
                const placeholder = document.createElement('div');
                placeholder.className = 'sports-video-placeholder';
                placeholder.textContent = 'Historical football video';
                card.append(placeholder);
            }

            const info = document.createElement('div');
            info.className = 'sports-video-info';
            const title = document.createElement('h3');
            title.textContent = escapeText(video.title) || 'Football highlight';
            const meta = document.createElement('div');
            meta.className = 'sports-video-meta';
            meta.textContent = [escapeText(video.competition), formatDate(video.date)]
                .filter(Boolean).join(' · ');
            const actions = document.createElement('div');
            actions.className = 'sports-video-actions';
            const embedUrl = trustedScoreBatEmbedUrl(video.embedUrl);
            if (embedUrl && video.isLive !== true) {
                const play = document.createElement('button');
                play.type = 'button';
                play.className = 'sports-highlight-button';
                play.textContent = 'Watch highlight';
                play.addEventListener('click', function () {
                    openVideo(video, embedUrl);
                });
                actions.append(play);
            }
            const videoUrl = trustedScoreBatUrl(video.url);
            if (videoUrl) {
                const link = document.createElement('a');
                link.className = 'sports-scorebat-link';
                link.href = videoUrl;
                link.target = '_blank';
                link.rel = 'noopener noreferrer';
                link.textContent = 'Open on ScoreBat';
                actions.append(link);
            }
            info.append(title, meta, actions);
            card.append(info);
            container.append(card);
        });
        document.getElementById('videosEmpty').hidden = Boolean(items && items.length);
    }

    function renderVideosUnavailable(error) {
        const empty = document.getElementById('videosEmpty');
        const message = document.createElement('span');
        message.textContent = `ScoreBat's historical highlights feed is unavailable: ${error.message}. `;
        const link = document.createElement('a');
        link.href = 'https://www.scorebat.com/';
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.textContent = 'Visit ScoreBat';
        empty.replaceChildren(message, link);
        empty.hidden = false;
    }

    function openVideo(video, url) {
        const player = document.getElementById('scorebatPlayer');
        const frame = document.getElementById('scorebatFrame');
        const error = document.getElementById('scorebatError');
        const fallbackLink = document.getElementById('scorebatFallbackLink');
        const playerStatus = document.getElementById('scorebatPlayerStatus');
        const title = document.getElementById('scorebatPlayerTitle');
        if (iframeTimer) window.clearTimeout(iframeTimer);
        activeVideoId = video.id;
        error.hidden = true;
        const providerUrl = trustedScoreBatUrl(video.url);
        fallbackLink.hidden = !providerUrl;
        if (providerUrl) fallbackLink.href = providerUrl;
        playerStatus.hidden = false;
        playerStatus.textContent = 'Loading official ScoreBat player…';
        title.textContent = escapeText(video.title) || 'ScoreBat highlight';
        frame.onload = function () {
            if (iframeTimer) window.clearTimeout(iframeTimer);
            iframeTimer = null;
            playerStatus.textContent = 'Player supplied by ScoreBat. If playback does not start, open the official video page.';
        };
        frame.onerror = function () {
            error.hidden = false;
            playerStatus.hidden = true;
        };
        frame.src = url;
        player.hidden = false;
        player.scrollIntoView({ behavior: 'smooth', block: 'center' });
        iframeTimer = window.setTimeout(function () {
            if (activeVideoId === video.id) {
                error.hidden = false;
                playerStatus.hidden = true;
            }
        }, 12000);
    }

    function renderProviders(items) {
        const container = document.getElementById('officialProviders');
        container.replaceChildren();
        (items || []).filter(provider => provider.type === 'official_viewing_link').forEach(provider => {
            const card = document.createElement('article');
            card.className = 'sports-provider-card';
            const name = document.createElement('h3');
            name.textContent = provider.name;
            const note = document.createElement('p');
            note.textContent = provider.reason || provider.geographicRestrictions || 'Official destination; check availability on the provider site.';
            const geography = document.createElement('p');
            geography.className = 'sports-provider-meta';
            geography.textContent = provider.geographicRestrictions || 'Availability varies.';
            const parsed = trustedOfficialUrl(provider.termsUrl);
            card.append(name, note, geography);
            if (parsed) {
                const link = document.createElement('a');
                link.className = 'sports-provider-link';
                link.href = parsed;
                link.target = '_blank';
                link.rel = 'noopener noreferrer';
                link.textContent = 'Visit official platform';
                card.append(link);
            }
            container.append(card);
        });
    }

    function trustedOfficialUrl(value) {
        try {
            const parsed = new URL(value);
            const hosts = ['plus.fifa.com', 'www.plus.fifa.com', 'uefa.tv', 'www.uefa.tv', 'snrtlive.ma', 'www.snrtlive.ma'];
            return parsed.protocol === 'https:' && hosts.includes(parsed.hostname.toLowerCase()) ? parsed.href : null;
        } catch (_error) {
            return null;
        }
    }

    async function renderMatchDetail(id) {
        const sectionNode = document.getElementById('matchDetailSection');
        const detail = document.getElementById('matchDetail');
        const title = document.getElementById('matchDetailTitle');
        sectionNode.hidden = false;
        detail.textContent = 'Loading match information…';
        try {
            const match = await getJson(`/api/sports/matches/${encodeURIComponent(id)}`);
            title.textContent = `${match.homeTeam.name} vs ${match.awayTeam.name}`;
            const summary = document.createElement('p');
            const score = match.score && Number.isInteger(match.score.home) &&
                Number.isInteger(match.score.away) ? `${match.score.home} – ${match.score.away}` : 'Score unavailable';
            summary.textContent = `${match.competition.name} · ${formatDate(match.kickoff)} · ${match.status} · ${score}`;
            const unavailable = document.createElement('p');
            unavailable.className = 'sports-match-note';
            unavailable.textContent = match.playback.message;
            const links = document.createElement('div');
            links.className = 'sports-detail-links';
            (match.playback.officialViewingLinks || []).forEach(provider => {
                const url = trustedOfficialUrl(provider.url);
                if (!url) return;
                const link = document.createElement('a');
                link.className = 'sports-provider-link';
                link.href = url;
                link.target = '_blank';
                link.rel = 'noopener noreferrer';
                link.textContent = `${provider.name} official destination`;
                links.append(link);
            });
            const content = [summary, unavailable, links];
            if (match.events || match.lineups || match.statistics) {
                const extra = document.createElement('details');
                const label = document.createElement('summary');
                label.textContent = 'Events, lineups and statistics';
                const data = document.createElement('pre');
                data.textContent = JSON.stringify({
                    events: match.events || [],
                    lineups: match.lineups || [],
                    statistics: match.statistics || [],
                }, null, 2);
                extra.append(label, data);
                content.push(extra);
            }
            detail.replaceChildren(...content);
        } catch (error) {
            detail.textContent = error.message;
        }
    }

    function applySectionVisibility() {
        const sections = {
            live: ['liveSection', 'providersSection'],
            competitions: ['competitionsSection', 'providersSection'],
            match: ['matchDetailSection', 'providersSection'],
        };
        if (!sections[section]) return;
        document.querySelectorAll('.sports-section').forEach(node => {
            node.hidden = !sections[section].includes(node.id);
        });
    }

    async function load() {
        applySectionVisibility();
        let scoreBatUnavailable = false;
        const tasks = [
            getJson('/api/sports/provider-registry').then(data => renderProviders(data.providers)),
        ];
        // ScoreBat is off unless SCOREBAT_ENABLED=true (its free feed now needs a token)
        if (section === 'sports' && page.dataset.scorebat === 'on') {
            tasks.push(
                getJson('/api/sports/videos')
                    .then(data => renderVideos(data.videos))
                    .catch(error => {
                        scoreBatUnavailable = true;
                        renderVideosUnavailable(error);
                    }),
            );
        }
        if (section !== 'live' && section !== 'competitions' && section !== 'match') {
            tasks.push(
                getJson('/api/sports/matches?window=upcoming')
                    .then(data => renderMatches('upcomingMatches', data.matches, 'upcomingEmpty')),
                getJson('/api/sports/matches?window=recent')
                    .then(data => renderMatches('recentMatches', data.matches, 'recentEmpty')),
            );
        }
        if (section !== 'competitions' && section !== 'match') {
            tasks.push(
                getJson('/api/sports/live')
                    .then(data => renderMatches('liveMatches', data.matches, 'liveEmpty')),
            );
        }
        if (section === 'competitions' || section === 'sports') {
            tasks.push(getJson('/api/sports/competitions').then(data => renderCompetitions(data.competitions)));
        }
        const results = await Promise.allSettled(tasks);
        // A section whose request failed would otherwise show only its heading
        [['liveMatches', 'liveEmpty'], ['upcomingMatches', 'upcomingEmpty'],
         ['recentMatches', 'recentEmpty'], ['competitions', 'competitionsEmpty']].forEach(([gridId, emptyId]) => {
            const grid = document.getElementById(gridId);
            const empty = document.getElementById(emptyId);
            if (grid && empty && !grid.children.length) empty.hidden = false;
        });
        const failures = results.filter(result => result.status === 'rejected');
        if (failures.length) {
            setStatus('Some football data is unavailable. Configure FOOTBALL_DATA_API_KEY for fixtures and competitions; official video destinations remain available.', true);
        } else if (scoreBatUnavailable) {
            setStatus('Football data loaded, but ScoreBat highlights are unavailable right now.', true);
        } else {
            setStatus('Football data updated. Live scores do not mean a live video stream is available.', false);
        }
        if (initialMatchId) await renderMatchDetail(initialMatchId);
    }

    const closePlayerButton = document.getElementById('closeScorebatPlayer');
    if (closePlayerButton) closePlayerButton.addEventListener('click', function () {
        if (iframeTimer) window.clearTimeout(iframeTimer);
        iframeTimer = null;
        activeVideoId = null;
        document.getElementById('scorebatFrame').src = 'about:blank';
        document.getElementById('scorebatPlayer').hidden = true;
    });

    load();
}());
