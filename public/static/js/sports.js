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

    // "Dec 11, 2026 • 21:00" in the visitor's own time zone
    function formatKickoff(value) {
        if (!value) return 'Kickoff time unavailable';
        const date = new Date(value);
        if (Number.isNaN(date.getTime())) return 'Kickoff time unavailable';
        const day = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric', year: 'numeric' }).format(date);
        const time = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit' }).format(date);
        return `${day} • ${time}`;
    }

    function teamName(team, fallback) {
        return escapeText(team && (team.shortName || team.name)) || fallback;
    }

    function scoreText(match, separator) {
        return match.score && Number.isInteger(match.score.home) && Number.isInteger(match.score.away)
            ? `${match.score.home}${separator}${match.score.away}` : null;
    }

    // Minute of play when the provider sends it; otherwise what the status says, never a guess
    function liveLabel(match) {
        if (Number.isInteger(match.minute)) return `${match.minute}'`;
        const detail = String(match.statusDetail || '').toUpperCase();
        if (detail === 'PAUSED' || detail === 'HT' || detail === 'HALFTIME') return 'Half time';
        return 'Live';
    }

    function detailsUrl(match) {
        return match.id ? `/sports/match/${encodeURIComponent(match.id)}` : null;
    }

    // Team crest, or the team's initials in a circle when there is no crest or it fails to load
    function createCrest(team, className) {
        const initials = document.createElement('span');
        initials.className = `${className} sports-crest-initials`;
        initials.textContent = (escapeText(team && (team.shortName || team.name)) || '?')
            .split(/\s+/).filter(Boolean).slice(0, 2).map(word => word.charAt(0)).join('').toUpperCase();
        const url = team && team.crest;
        if (typeof url !== 'string' || !url.startsWith('https://')) return initials;
        const image = document.createElement('img');
        image.className = className;
        image.src = url;
        image.alt = '';
        image.loading = 'lazy';
        image.decoding = 'async';
        image.referrerPolicy = 'no-referrer';
        image.addEventListener('error', () => image.replaceWith(initials));
        return image;
    }

    function createTeamBlock(team, fallback, crestClass, blockClass) {
        const node = document.createElement('div');
        node.className = blockClass;
        const name = document.createElement('span');
        name.className = `${blockClass}-name`;
        name.textContent = teamName(team, fallback);
        if (team && team.name) node.title = team.name;
        node.append(createCrest(team, crestClass), name);
        return node;
    }

    function createCompetition(match, className, emblemClass) {
        const node = document.createElement('p');
        node.className = className;
        const emblem = createLogo(match.competition && match.competition.emblem, emblemClass);
        if (emblem) node.append(emblem);
        const name = document.createElement('span');
        name.textContent = escapeText(match.competition && match.competition.name) || 'Competition';
        node.append(name);
        return node;
    }

    // Invisible link over the whole card; buttons inside the card sit above it
    function createCardLink(match, className) {
        const url = detailsUrl(match);
        if (!url) return null;
        const link = document.createElement('a');
        link.className = className;
        link.href = url;
        link.setAttribute('aria-label',
            `${teamName(match.homeTeam, 'Home')} vs ${teamName(match.awayTeam, 'Away')}: match details`);
        return link;
    }

    const CLOCK_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20Zm0 18a8 8 0 1 1 0-16 8 8 0 0 1 0 16Zm.5-13H11v6l5.2 3.2.8-1.3-4.5-2.7V7Z"/></svg>';
    const BELL_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 22a2 2 0 0 0 2-2h-4a2 2 0 0 0 2 2Zm6-6V11a6 6 0 0 0-5-5.9V4a1 1 0 0 0-2 0v1.1A6 6 0 0 0 6 11v5l-2 2v1h16v-1l-2-2Zm-2 1H8v-6a4 4 0 0 1 8 0v6Z"/></svg>';
    const BELL_ON_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 22a2 2 0 0 0 2-2h-4a2 2 0 0 0 2 2Zm6-6V11a6 6 0 0 0-5-5.9V4a1 1 0 0 0-2 0v1.1A6 6 0 0 0 6 11v5l-2 2v1h16v-1l-2-2Z"/></svg>';

    // ---------- Live Matches: one wide scoreboard card per live match ----------
    function createLiveCard(match) {
        const card = document.createElement('article');
        card.className = 'sports-live-card';

        const badge = document.createElement('span');
        badge.className = 'sports-live-badge';
        badge.textContent = 'LIVE';

        const teams = document.createElement('div');
        teams.className = 'sports-live-teams';
        const score = document.createElement('div');
        score.className = 'sports-live-score';
        const scoreValue = document.createElement('strong');
        scoreValue.textContent = scoreText(match, ' - ') || 'vs';
        const minute = document.createElement('span');
        minute.className = 'sports-live-minute';
        minute.innerHTML = CLOCK_SVG;
        minute.append(liveLabel(match));
        score.append(scoreValue, minute);
        teams.append(
            createTeamBlock(match.homeTeam, 'Home', 'sports-live-crest', 'sports-live-team'),
            score,
            createTeamBlock(match.awayTeam, 'Away', 'sports-live-crest', 'sports-live-team'),
        );

        const competition = createCompetition(match, 'sports-live-competition', 'sports-live-emblem');
        const link = createCardLink(match, 'sports-card-link');
        card.append(badge, teams, competition);
        if (link) card.append(link);
        return card;
    }

    // ---------- Upcoming and recent: compact cards in a scrolling row ----------
    function createFixtureCard(match, kind) {
        const card = document.createElement('article');
        card.className = 'sports-fixture-card';

        const teams = document.createElement('div');
        teams.className = 'sports-fixture-teams';
        const middle = document.createElement('span');
        const finalScore = kind === 'recent' ? scoreText(match, ' - ') : null;
        middle.className = finalScore ? 'sports-fixture-score' : 'sports-fixture-vs';
        middle.textContent = finalScore || 'vs';
        teams.append(
            createTeamBlock(match.homeTeam, 'Home', 'sports-fixture-crest', 'sports-fixture-team'),
            middle,
            createTeamBlock(match.awayTeam, 'Away', 'sports-fixture-crest', 'sports-fixture-team'),
        );

        const date = document.createElement('p');
        date.className = 'sports-fixture-date';
        date.textContent = kind === 'recent' ? `Full time · ${formatKickoff(match.kickoff)}` : formatKickoff(match.kickoff);

        const link = createCardLink(match, 'sports-card-link');
        card.append(createCompetition(match, 'sports-fixture-competition', 'sports-fixture-emblem'), teams, date);
        if (link) card.append(link);
        if (kind === 'upcoming') {
            card.append(createReminderButton(match));
        } else {
            const details = document.createElement('span');
            details.className = 'sports-fixture-action is-passive';
            details.textContent = 'Match details';
            if (link) card.append(details);
        }
        return card;
    }

    function renderLive(items) {
        const container = document.getElementById('liveMatches');
        container.replaceChildren(...(items || []).map(createLiveCard));
        document.getElementById('liveEmpty').hidden = Boolean(items && items.length);
    }

    function renderFixtures(id, items, emptyId, kind) {
        const container = document.getElementById(id);
        container.replaceChildren(...(items || []).map(match => createFixtureCard(match, kind)));
        document.getElementById(emptyId).hidden = Boolean(items && items.length);
        updateRowArrows(id);
    }

    // ---------- Row arrows: scroll one screen of cards, disabled at either end ----------
    function updateRowArrows(rowId) {
        const row = document.getElementById(rowId);
        const arrows = document.querySelector(`.sports-row-arrows[data-row="${rowId}"]`);
        if (!row || !arrows) return;
        const [prev, next] = arrows.querySelectorAll('button');
        const overflow = row.scrollWidth > row.clientWidth + 4;
        arrows.hidden = !overflow;
        prev.disabled = row.scrollLeft <= 4;
        next.disabled = row.scrollLeft + row.clientWidth >= row.scrollWidth - 4;
    }

    document.querySelectorAll('.sports-row-arrows').forEach(arrows => {
        const row = document.getElementById(arrows.dataset.row);
        if (!row) return;
        arrows.hidden = true;
        arrows.querySelectorAll('button').forEach(button => button.addEventListener('click', () => {
            row.scrollBy({ left: Number(button.dataset.dir) * row.clientWidth * 0.85, behavior: 'smooth' });
        }));
        row.addEventListener('scroll', () => updateRowArrows(row.id), { passive: true });
        window.addEventListener('resize', () => updateRowArrows(row.id));
    });

    // ---------- Remind Me: kept in this browser; a notification 10 minutes before kickoff while a Football page is open ----------
    const REMINDER_KEY = 'hf-football-reminders';
    const REMINDER_LEAD_MS = 10 * 60 * 1000;
    const reminderTimers = new Map();

    function readReminders() {
        try {
            const saved = JSON.parse(localStorage.getItem(REMINDER_KEY) || '{}');
            return saved && typeof saved === 'object' ? saved : {};
        } catch (_error) {
            return {};
        }
    }

    function writeReminders(reminders) {
        try {
            localStorage.setItem(REMINDER_KEY, JSON.stringify(reminders));
        } catch (_error) {
            // Private mode or full storage: the reminder lasts for this visit only
        }
    }

    // Drops reminders for matches that kicked off more than 3 hours ago
    function pruneReminders() {
        const reminders = readReminders();
        const cutoff = Date.now() - 3 * 60 * 60 * 1000;
        Object.keys(reminders).forEach(id => {
            const kickoff = Date.parse(reminders[id].kickoff);
            if (!Number.isFinite(kickoff) || kickoff < cutoff) delete reminders[id];
        });
        writeReminders(reminders);
        return reminders;
    }

    function scheduleReminder(id, reminder) {
        if (reminderTimers.has(id)) window.clearTimeout(reminderTimers.get(id));
        const wait = Date.parse(reminder.kickoff) - REMINDER_LEAD_MS - Date.now();
        if (!Number.isFinite(wait) || wait < 0 || wait > 24 * 60 * 60 * 1000) return;
        reminderTimers.set(id, window.setTimeout(() => {
            reminderTimers.delete(id);
            const text = `${reminder.title} kicks off in 10 minutes.`;
            if ('Notification' in window && Notification.permission === 'granted') {
                new Notification('HomeFlix Football', { body: text, icon: '/static/favicon.svg' });
            } else {
                setStatus(text, false);
            }
        }, wait));
    }

    function setReminderButton(button, on) {
        button.setAttribute('aria-pressed', on ? 'true' : 'false');
        button.classList.toggle('is-on', on);
        button.innerHTML = on ? BELL_ON_SVG : BELL_SVG;
        button.append(on ? 'Reminder Set' : 'Remind Me');
    }

    function createReminderButton(match) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'sports-fixture-action sports-remind';
        const id = match.id || `${teamName(match.homeTeam, 'Home')}-${teamName(match.awayTeam, 'Away')}-${match.kickoff}`;
        const title = `${teamName(match.homeTeam, 'Home')} vs ${teamName(match.awayTeam, 'Away')}`;
        setReminderButton(button, Boolean(readReminders()[id]));
        button.addEventListener('click', async () => {
            const reminders = readReminders();
            if (reminders[id]) {
                delete reminders[id];
                writeReminders(reminders);
                if (reminderTimers.has(id)) window.clearTimeout(reminderTimers.get(id));
                reminderTimers.delete(id);
                setReminderButton(button, false);
                return;
            }
            reminders[id] = { title, kickoff: match.kickoff };
            writeReminders(reminders);
            setReminderButton(button, true);
            if ('Notification' in window && Notification.permission === 'default') {
                try { await Notification.requestPermission(); } catch (_error) { /* older Safari */ }
            }
            scheduleReminder(id, reminders[id]);
        });
        return button;
    }

    Object.entries(pruneReminders()).forEach(([id, reminder]) => scheduleReminder(id, reminder));

    // ---------- Hero carousel: live matches first, then the next kickoffs; auto-advances every 7 s ----------
    function createHeroSlide(match) {
        const slide = document.createElement('article');
        slide.className = 'sports-hero-slide';
        const isLive = match.status === 'LIVE';
        const center = document.createElement('div');
        center.className = 'sports-hero-center';
        const scoreValue = document.createElement('strong');
        scoreValue.textContent = scoreText(match, ' - ') || 'vs';
        const when = document.createElement('span');
        when.className = isLive ? 'sports-hero-when is-live' : 'sports-hero-when';
        when.textContent = isLive ? `LIVE · ${liveLabel(match)}` : formatKickoff(match.kickoff);
        center.append(scoreValue, when);

        const teams = document.createElement('div');
        teams.className = 'sports-hero-teams';
        teams.append(
            createTeamBlock(match.homeTeam, 'Home', 'sports-hero-crest', 'sports-hero-team'),
            center,
            createTeamBlock(match.awayTeam, 'Away', 'sports-hero-crest', 'sports-hero-team'),
        );
        slide.append(createCompetition(match, 'sports-hero-competition', 'sports-hero-emblem'), teams);
        const url = detailsUrl(match);
        if (url) {
            const link = document.createElement('a');
            link.className = 'sports-hero-details';
            link.href = url;
            link.textContent = 'Match details';
            slide.append(link);
        }
        return slide;
    }

    let heroTimer = null;
    function renderHero(liveItems, upcomingItems) {
        const slidesBox = document.getElementById('sportsHeroSlides');
        const controls = document.getElementById('sportsHeroControls');
        const dotsBox = document.getElementById('sportsHeroDots');
        const ball = document.getElementById('sportsHeroBall');
        const hero = document.getElementById('sportsHero');
        if (!slidesBox || !controls || !dotsBox || !hero) return;
        const featured = [...(liveItems || []), ...(upcomingItems || [])].slice(0, 5);
        slidesBox.replaceChildren(...featured.map(createHeroSlide));
        ball.hidden = featured.length > 0;
        controls.hidden = featured.length < 2;
        if (!featured.length) return;

        const slides = slidesBox.children;
        dotsBox.replaceChildren(...featured.map((_match, index) => {
            const dot = document.createElement('button');
            dot.type = 'button';
            dot.className = 'sports-hero-dot';
            dot.setAttribute('aria-label', `Show featured match ${index + 1}`);
            dot.addEventListener('click', () => { show(index); start(); });
            return dot;
        }));
        let current = 0;
        function show(index) {
            current = (index + slides.length) % slides.length;
            Array.from(slides).forEach((slide, i) => {
                slide.classList.toggle('active', i === current);
                slide.setAttribute('aria-hidden', i === current ? 'false' : 'true');
                slide.inert = i !== current;
            });
            Array.from(dotsBox.children).forEach((dot, i) => dot.classList.toggle('active', i === current));
        }
        function stop() { if (heroTimer) window.clearInterval(heroTimer); heroTimer = null; }
        function start() { stop(); if (slides.length > 1) heroTimer = window.setInterval(() => show(current + 1), 7000); }
        controls.querySelectorAll('.sports-hero-arrows button').forEach(button => {
            button.onclick = () => { show(current + Number(button.dataset.dir)); start(); };
        });
        hero.onmouseenter = stop;
        hero.onmouseleave = start;
        show(0);
        start();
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
            const hosts = ['www.fifa.com', 'www.dazn.com', 'plus.fifa.com', 'www.plus.fifa.com', 'uefa.tv', 'www.uefa.tv', 'snrtlive.ma', 'www.snrtlive.ma'];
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
        // Kept for the hero carousel, which is filled once everything has answered
        let liveItems = [];
        let upcomingItems = [];
        if (section !== 'live' && section !== 'competitions' && section !== 'match') {
            tasks.push(
                getJson('/api/sports/matches?window=upcoming')
                    .then(data => {
                        upcomingItems = data.matches || [];
                        renderFixtures('upcomingMatches', upcomingItems, 'upcomingEmpty', 'upcoming');
                    }),
                // The server sorts by kickoff, oldest first; results read best newest first
                getJson('/api/sports/matches?window=recent')
                    .then(data => renderFixtures('recentMatches', (data.matches || []).slice().reverse(), 'recentEmpty', 'recent')),
            );
        }
        if (section !== 'competitions' && section !== 'match') {
            tasks.push(
                getJson('/api/sports/live')
                    .then(data => {
                        liveItems = data.matches || [];
                        renderLive(liveItems);
                    }),
            );
        }
        if (section === 'competitions' || section === 'sports') {
            tasks.push(getJson('/api/sports/competitions').then(data => renderCompetitions(data.competitions)));
        }
        const results = await Promise.allSettled(tasks);
        renderHero(liveItems, upcomingItems);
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
