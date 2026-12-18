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
        if (!response.ok) {
            const error = new Error(payload.error || 'Football data is unavailable.');
            error.status = response.status;
            throw error;
        }
        // When this answer arrived: a clock sent as "seconds played when Sportmonks answered" runs from here
        const receivedAt = Date.now();
        [payload, ...(Array.isArray(payload.matches) ? payload.matches : [])].forEach(match => {
            if (match && match.clock && typeof match.clock === 'object') match.clock.receivedAt = receivedAt;
        });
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

    // ---------- Match clock in minutes and seconds ----------
    // Sportmonks sends when the half being played started (periodStartedAt) and the minute it starts at
    // (countsFrom: 0, 45, 90, 105), so the page counts the seconds itself. Without a start time it
    // sends the seconds played when it answered (elapsedSeconds), counted on from the answer's arrival.
    const CLOCK_LIMIT_SECONDS = 135 * 60;  // past extra time and its added minutes: data that is out of date

    // Two ways to the moment the clock read 00:00. The half's start time is exact, but is used only
    // when it agrees (within 2 minutes) with the minute Sportmonks itself reports; otherwise the clock
    // counts on from the seconds played when Sportmonks answered (asOf, else this answer's arrival).
    const CLOCK_AGREEMENT_MS = 120000;

    function clockStart(match) {
        const clock = match && match.status === 'LIVE' && match.clock;
        if (!clock || typeof clock !== 'object') return null;
        const periodStart = clock.periodStartedAt ? Date.parse(clock.periodStartedAt) : NaN;
        const fromPeriod = !Number.isNaN(periodStart) && Number.isInteger(clock.countsFrom)
            ? periodStart - clock.countsFrom * 60000 : null;
        const asOf = clock.asOf ? Date.parse(clock.asOf) : NaN;
        const measuredAt = Number.isNaN(asOf) ? clock.receivedAt : asOf;
        const fromSeconds = Number.isInteger(clock.elapsedSeconds) && measuredAt
            ? measuredAt - clock.elapsedSeconds * 1000 : null;
        let start = fromPeriod;
        if (start === null || (fromSeconds !== null && Math.abs(start - fromSeconds) > CLOCK_AGREEMENT_MS)) {
            start = fromSeconds;
        }
        if (start === null) return null;
        const elapsed = (Date.now() - start) / 1000;
        return elapsed >= 0 && elapsed < CLOCK_LIMIT_SECONDS ? start : null;
    }

    function formatClock(start) {
        const seconds = Math.max(0, Math.floor((Date.now() - start) / 1000));
        return `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
    }

    // Minute of play when the provider sends it; otherwise what the status says, never a guess
    function liveLabel(match) {
        const start = clockStart(match);
        if (start !== null) return formatClock(start);
        if (Number.isInteger(match.minute)) return `${match.minute}'`;
        const detail = String(match.statusDetail || '').toUpperCase().replace(/[\s_-]/g, '');
        if (detail === 'PAUSED' || detail === 'HT' || detail === 'HALFTIME') return 'Half time';
        return 'Live';
    }

    // The live time as a node the ticker below keeps running, one second at a time
    function createLiveTime(match, className) {
        const node = document.createElement('span');
        if (className) node.className = className;
        node.dataset.clockMatch = match.id || '';
        setLiveTime(node, match);
        return node;
    }

    function setLiveTime(node, match) {
        const start = clockStart(match);
        if (start !== null) node.dataset.clockStart = String(start);
        else delete node.dataset.clockStart;
        node.textContent = liveLabel(match);
    }

    // Live data is fetched again every minute (the server caches it as long), never while the tab is hidden
    const LIVE_REFRESH_MS = 60000;

    function whenVisibleIn(delay, task) {
        window.setTimeout(() => {
            if (!document.hidden) {
                task();
                return;
            }
            document.addEventListener('visibilitychange', function shown() {
                if (document.hidden) return;
                document.removeEventListener('visibilitychange', shown);
                task();
            });
        }, delay);
    }

    // Live times outside the live list (the hero carousel) follow the latest answer; a match that has
    // left the live list has ended
    function syncLiveTimes(items) {
        const byId = new Map((items || []).map(match => [match.id, match]));
        document.querySelectorAll('[data-clock-match]').forEach(node => {
            if (node.closest('#liveMatches')) return;
            const match = byId.get(node.dataset.clockMatch);
            if (match) {
                setLiveTime(node, match);
            } else if (!node.closest('#matchDetail')) {
                delete node.dataset.clockStart;
                node.textContent = 'Full time';
            }
        });
    }

    window.setInterval(() => {
        document.querySelectorAll('[data-clock-start]').forEach(node => {
            const start = Number(node.dataset.clockStart);
            if ((Date.now() - start) / 1000 >= CLOCK_LIMIT_SECONDS) delete node.dataset.clockStart;
            else node.textContent = formatClock(start);
        });
    }, 1000);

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
        score.append(scoreValue);
        // No time line when the provider sends no minute: the LIVE badge already says it
        if (liveLabel(match) !== 'Live') {
            const minute = document.createElement('span');
            minute.className = 'sports-live-minute';
            minute.innerHTML = CLOCK_SVG;
            minute.append(createLiveTime(match));
            score.append(minute);
        }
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
        // "LIVE · 83:24", or just "LIVE" when the provider sends no minute (football-data.org's free plan)
        if (isLive && liveLabel(match) === 'Live') when.textContent = 'LIVE';
        else if (isLive) when.append('LIVE · ', createLiveTime(match));
        else when.textContent = formatKickoff(match.kickoff);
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

    // ---------- Competitions ----------

    const competitionState = { items: [], type: 'all', query: '', current: null, tab: 'standings', cache: new Map() };
    // Names people search for that differ from the provider's (search only; cards keep the provider's name)
    const COMPETITION_ALIASES = {
        PD: 'la liga laliga', BSA: 'brasileirao brasileirão', CL: 'ucl', ELC: 'efl',
        PPL: 'liga portugal', EC: 'euro', WC: 'mondial', BL1: 'german', SA: 'italy calcio',
    };

    function seasonLabel(season) {
        if (!season || !season.startDate) return null;
        const start = Number(String(season.startDate).slice(0, 4));
        const end = Number(String(season.endDate || season.startDate).slice(0, 4));
        if (!start) return null;
        return end && end !== start ? `${start}/${String(end).slice(-2)}` : String(start);
    }

    function seasonEnded(season) {
        if (!season || !season.endDate) return false;
        const end = new Date(`${season.endDate}T23:59:59Z`);
        return !Number.isNaN(end.getTime()) && end < new Date();
    }

    function competitionTypeLabel(type) {
        return type === 'CUP' ? 'Cup' : type === 'LEAGUE' ? 'League' : type === 'PLAYOFFS' ? 'Play-offs' : null;
    }

    // White tile behind the emblem: many emblems are dark and vanish on the black theme
    function createEmblemTile(url, className) {
        const tile = document.createElement('span');
        tile.className = className;
        tile.setAttribute('aria-hidden', 'true');
        const image = createLogo(url, '');
        if (image) {
            image.addEventListener('error', () => tile.classList.add('is-empty'));
            tile.append(image);
        } else {
            tile.classList.add('is-empty');
        }
        return tile;
    }

    function showCompetitionSkeletons() {
        const container = document.getElementById('competitions');
        container.replaceChildren(...Array.from({ length: 8 }, () => {
            const card = document.createElement('div');
            card.className = 'sports-competition-card is-skeleton';
            card.setAttribute('aria-hidden', 'true');
            card.innerHTML = '<span class="sports-cc-emblem"></span><span class="sports-skeleton-line"></span>' +
                '<span class="sports-skeleton-line is-short"></span>';
            return card;
        }));
        container.setAttribute('aria-busy', 'true');
    }

    function renderCompetitions(items) {
        competitionState.items = Array.isArray(items) ? items : [];
        const container = document.getElementById('competitions');
        container.removeAttribute('aria-busy');
        container.replaceChildren(...competitionState.items.map(createCompetitionCard));
        document.getElementById('competitionsEmpty').hidden = competitionState.items.length > 0;
        filterCompetitions();
        const wanted = /^#competition-(.+)$/.exec(window.location.hash);
        if (wanted) {
            const match = competitionState.items.find(item => String(item.id) === decodeURIComponent(wanted[1]));
            if (match) openCompetition(match, 'standings');
        }
    }

    function renderCompetitionsUnavailable(error) {
        const container = document.getElementById('competitions');
        container.removeAttribute('aria-busy');
        container.replaceChildren();
        const empty = document.getElementById('competitionsEmpty');
        empty.textContent = error && error.message ? error.message : 'Competition data is unavailable right now.';
        empty.hidden = false;
    }

    function createCompetitionCard(competition) {
        const card = document.createElement('article');
        card.className = 'sports-competition-card';
        card.dataset.type = competition.type || '';
        card.dataset.search = [competition.name, competition.code, competition.area && competition.area.name,
            COMPETITION_ALIASES[competition.code]].filter(Boolean).join(' ').toLowerCase();

        const top = document.createElement('div');
        top.className = 'sports-cc-top';
        const title = document.createElement('div');
        title.className = 'sports-cc-title';
        const name = document.createElement('h3');
        name.textContent = escapeText(competition.name) || 'Competition';
        const area = document.createElement('p');
        area.className = 'sports-cc-area';
        const flag = competition.area && createLogo(competition.area.flag, 'sports-cc-flag');
        if (flag) area.append(flag);
        area.append(escapeText(competition.area && competition.area.name) || 'International');
        title.append(name, area);
        top.append(createEmblemTile(competition.emblem, 'sports-cc-emblem'), title);

        const facts = document.createElement('ul');
        facts.className = 'sports-cc-facts';
        const season = competition.currentSeason || {};
        const ended = seasonEnded(season);
        [
            competitionTypeLabel(competition.type),
            seasonLabel(season) && `Season ${seasonLabel(season)}`,
            Number.isInteger(competition.teamCount) ? `${competition.teamCount} teams` : null,
            !ended && Number.isInteger(season.currentMatchday) && competition.type === 'LEAGUE'
                ? `Matchday ${season.currentMatchday}` : null,
        ].filter(Boolean).forEach(text => {
            const item = document.createElement('li');
            item.textContent = text;
            facts.append(item);
        });
        if (ended) {
            const item = document.createElement('li');
            item.className = 'is-muted';
            item.textContent = 'Season ended';
            facts.append(item);
        }

        const action = document.createElement('button');
        action.type = 'button';
        action.className = 'sports-cc-button';
        action.textContent = 'View standings';
        action.setAttribute('aria-label', `View ${escapeText(competition.name) || 'competition'} standings`);
        action.addEventListener('click', event => {
            event.stopPropagation();
            openCompetition(competition, 'standings');
        });
        // The whole card opens it too; the button is the keyboard and screen-reader target
        card.addEventListener('click', () => openCompetition(competition, 'standings'));

        card.append(top, facts, action);
        return card;
    }

    function filterCompetitions() {
        const cards = Array.from(document.querySelectorAll('#competitions .sports-competition-card:not(.is-skeleton)'));
        let shown = 0;
        cards.forEach(card => {
            const visible = (competitionState.type === 'all' || card.dataset.type === competitionState.type) &&
                (!competitionState.query || card.dataset.search.includes(competitionState.query));
            card.hidden = !visible;
            if (visible) shown += 1;
        });
        document.getElementById('competitionsNoMatch').hidden = !cards.length || shown > 0;
    }

    function bindCompetitionControls() {
        const search = document.getElementById('competitionSearch');
        if (search) search.addEventListener('input', () => {
            competitionState.query = search.value.trim().toLowerCase();
            filterCompetitions();
        });
        document.querySelectorAll('#competitionFilter button').forEach(button => {
            button.addEventListener('click', () => {
                competitionState.type = button.dataset.type;
                document.querySelectorAll('#competitionFilter button').forEach(other => {
                    other.setAttribute('aria-pressed', String(other === button));
                });
                filterCompetitions();
            });
        });

        const dialog = document.getElementById('competitionDialog');
        if (!dialog) return;
        // Tidy up on every way out; the close event alone isn't fired by every browser shell
        function closeCompetition() {
            if (dialog.open) dialog.close();
            competitionState.current = null;
            document.body.classList.remove('sports-dialog-open');
            if (window.location.hash.startsWith('#competition-')) {
                history.replaceState(null, '', window.location.pathname + window.location.search);
            }
        }
        document.getElementById('competitionDialogClose').addEventListener('click', closeCompetition);
        // A click on the backdrop (the dialog element itself, outside its content) closes it
        dialog.addEventListener('click', event => { if (event.target === dialog) closeCompetition(); });
        dialog.addEventListener('cancel', event => {  // Escape
            event.preventDefault();
            closeCompetition();
        });
        dialog.addEventListener('close', closeCompetition);
        const tabs = Array.from(dialog.querySelectorAll('[role="tab"]'));
        tabs.forEach((tab, index) => {
            tab.addEventListener('click', () => selectCompetitionTab(tab.dataset.tab));
            tab.addEventListener('keydown', event => {
                const step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
                if (!step) return;
                event.preventDefault();
                const next = tabs[(index + step + tabs.length) % tabs.length];
                next.focus();
                selectCompetitionTab(next.dataset.tab);
            });
        });
    }

    function openCompetition(competition, tab) {
        const dialog = document.getElementById('competitionDialog');
        if (!dialog || !competition || competition.id == null) return;
        competitionState.current = competition;
        document.getElementById('competitionDialogTitle').textContent = escapeText(competition.name) || 'Competition';
        const season = competition.currentSeason || {};
        document.getElementById('competitionDialogMeta').textContent = [
            competition.area && competition.area.name,
            competitionTypeLabel(competition.type),
            seasonLabel(season) && `Season ${seasonLabel(season)}`,
            seasonEnded(season) ? 'Season ended' : null,
        ].filter(Boolean).join(' · ');
        document.getElementById('competitionDialogEmblem')
            .replaceChildren(createEmblemTile(competition.emblem, 'sports-cc-emblem is-large'));
        history.replaceState(null, '', `${window.location.pathname}${window.location.search}#competition-${encodeURIComponent(competition.id)}`);
        if (!dialog.open) {
            dialog.showModal();
            document.body.classList.add('sports-dialog-open');
        }
        selectCompetitionTab(tab || 'standings');
    }

    const COMPETITION_TABS = {
        standings: {
            url: id => `/api/sports/standings/${encodeURIComponent(id)}`,
            render: renderStandingsTab,
            unavailable: 'Standings are not available for this competition from the football data provider.',
        },
        fixtures: {
            url: id => `/api/sports/competitions/${encodeURIComponent(id)}/matches?kind=upcoming`,
            render: payload => renderCompetitionMatches(payload.matches, 'upcoming'),
            unavailable: 'Fixtures are not available for this competition from the football data provider.',
        },
        results: {
            url: id => `/api/sports/competitions/${encodeURIComponent(id)}/matches?kind=recent`,
            render: payload => renderCompetitionMatches(payload.matches, 'recent'),
            unavailable: 'Results are not available for this competition from the football data provider.',
        },
        scorers: {
            url: id => `/api/sports/competitions/${encodeURIComponent(id)}/scorers`,
            render: payload => renderScorers(payload.scorers),
            unavailable: 'Top scorers are not available for this competition from the football data provider.',
        },
    };

    async function selectCompetitionTab(tab) {
        const competition = competitionState.current;
        if (!competition || !COMPETITION_TABS[tab]) return;
        competitionState.tab = tab;
        document.querySelectorAll('#competitionDialog [role="tab"]').forEach(button => {
            const selected = button.dataset.tab === tab;
            button.setAttribute('aria-selected', String(selected));
            button.tabIndex = selected ? 0 : -1;
        });
        const panel = document.getElementById('competitionDialogPanel');
        panel.setAttribute('aria-labelledby', `cdTab-${tab}`);
        panel.setAttribute('aria-busy', 'true');
        panel.replaceChildren(createPanelSkeleton(tab));

        // Each tab is fetched once per competition while the page is open (the server caches too)
        const key = `${competition.id}:${tab}`;
        if (!competitionState.cache.has(key)) {
            competitionState.cache.set(key, getJson(COMPETITION_TABS[tab].url(competition.id)));
        }
        let content;
        let retryIn = 0;
        try {
            const payload = await competitionState.cache.get(key);
            content = withSavedCopyNote(COMPETITION_TABS[tab].render(payload, competition), payload);
        } catch (error) {
            competitionState.cache.delete(key);
            if (error.status === 404) {
                content = tab === 'standings' ? createNoTableMessage() : createPanelMessage(COMPETITION_TABS[tab].unavailable);
            } else if (error.status === 429) {
                // Nothing saved yet and the free plan's 10 requests a minute are used up: try again by itself
                retryIn = 20;
                content = createPanelMessage(
                    'The football data provider allows 10 requests a minute and they are used up. ' +
                    `Trying again in ${retryIn} seconds…`, () => selectCompetitionTab(tab));
            } else {
                content = createPanelMessage(
                    `This couldn't load right now${error.message ? ` (${error.message})` : ''}.`,
                    () => selectCompetitionTab(tab));
            }
        }
        // The visitor may have switched tab or competition while this loaded
        if (competitionState.current !== competition || competitionState.tab !== tab) return;
        panel.removeAttribute('aria-busy');
        panel.replaceChildren(content);
        if (retryIn) {
            window.setTimeout(() => {
                if (competitionState.current === competition && competitionState.tab === tab) selectCompetitionTab(tab);
            }, retryIn * 1000);
        }
    }

    // A saved copy (the provider failed or its limit was reached) says so, with when it was fetched
    function withSavedCopyNote(content, payload) {
        const stale = (payload && Array.isArray(payload.sources) ? payload.sources : []).filter(source => source.stale);
        if (!stale.length) return content;
        const times = stale.map(source => new Date(source.fetchedAt)).filter(date => !Number.isNaN(date.getTime()));
        const oldest = times.length ? new Date(Math.min(...times)) : null;
        const note = document.createElement('p');
        note.className = 'sports-cd-saved';
        note.textContent = `Saved copy${oldest ? ` from ${formatKickoff(oldest.toISOString())}` : ''}. ` +
            'The football data provider is busy right now; this updates by itself.';
        const wrap = document.createElement('div');
        wrap.append(note, content);
        return wrap;
    }

    function createPanelSkeleton(tab) {
        const wrap = document.createElement('div');
        wrap.className = 'sports-cd-skeleton';
        wrap.setAttribute('aria-label', 'Loading');
        for (let index = 0; index < (tab === 'standings' ? 10 : 6); index += 1) {
            const line = document.createElement('span');
            line.className = 'sports-skeleton-line';
            wrap.append(line);
        }
        return wrap;
    }

    function createPanelMessage(text, retry) {
        const box = document.createElement('div');
        box.className = 'sports-cd-message';
        const message = document.createElement('p');
        message.textContent = text;
        box.append(message);
        if (retry) {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'sports-cc-button';
            button.textContent = 'Try again';
            button.addEventListener('click', retry);
            box.append(button);
        }
        return box;
    }

    // No table: play-offs and cups are knockout rounds, and a tournament has none between editions
    // (Sportmonks sends an empty list, football-data.org a 404). Its matches are still in the other tabs
    function createNoTableMessage() {
        const box = createPanelMessage('This competition has no league table right now. Play-offs and cups ' +
            'are played as knockout rounds, and tournaments have no table between editions.');
        const actions = document.createElement('div');
        actions.className = 'sports-cd-message-actions';
        [['fixtures', 'See fixtures'], ['results', 'See results']].forEach(([tab, label]) => {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'sports-cc-button';
            button.textContent = label;
            button.addEventListener('click', () => {
                selectCompetitionTab(tab);
                const target = document.getElementById(`cdTab-${tab}`);
                if (target) target.focus();
            });
            actions.append(button);
        });
        box.append(actions);
        return box;
    }

    // Usual places by league format. Cup winners and extra European places can change them,
    // which the legend says. `bottom` counts from the foot of the table.
    const STANDING_ZONES = {
        PL: [['cl', 1, 4], ['el', 5, 5], ['rel', { bottom: 3 }]],
        PD: [['cl', 1, 4], ['el', 5, 5], ['rel', { bottom: 3 }]],
        SA: [['cl', 1, 4], ['el', 5, 5], ['rel', { bottom: 3 }]],
        BL1: [['cl', 1, 4], ['el', 5, 5], ['rel', { bottom: 2 }]],
        FL1: [['cl', 1, 4], ['el', 5, 5], ['rel', { bottom: 2 }]],
        DED: [['cl', 1, 2], ['rel', { bottom: 2 }]],
        PPL: [['cl', 1, 2], ['rel', { bottom: 2 }]],
        ELC: [['promo', 1, 2], ['playoff', 3, 6], ['rel', { bottom: 3 }]],
        BSA: [['rel', { bottom: 4 }]],
        CL: [['r16', 1, 8], ['ko', 9, 24]],
    };
    // In legend order: top of the table first
    const ZONE_LABELS = {
        promo: 'Automatic promotion',
        playoff: 'Promotion play-offs',
        cl: 'Champions League places',
        r16: 'Round of 16',
        el: 'Europa League place',
        ko: 'Knockout play-offs',
        rel: 'Relegation',
    };

    function zoneFor(code, position, size) {
        const rules = STANDING_ZONES[code] || [];
        for (const [zone, from, to] of rules) {
            if (from && typeof from === 'object') {
                if (position > size - from.bottom) return zone;
            } else if (position >= from && position <= to) {
                return zone;
            }
        }
        return null;
    }

    function renderStandingsTab(payload, competition) {
        const tables = (Array.isArray(payload.standings) ? payload.standings : [])
            .filter(table => table.type === 'TOTAL' && Array.isArray(table.table) && table.table.length);
        if (!tables.length) return createNoTableMessage();
        const code = (payload.competition && payload.competition.code) || competition.code;
        const useZones = tables.length === 1;
        const usedZones = new Set();
        const wrap = document.createElement('div');
        wrap.className = 'sports-cd-standings';
        tables.forEach(group => {
            if (tables.length > 1) {
                const heading = document.createElement('h3');
                heading.className = 'sports-cd-group';
                heading.textContent = escapeText(group.group) || 'Group';
                wrap.append(heading);
            } else if (group.group && /phase|stage/i.test(group.group)) {
                const heading = document.createElement('h3');
                heading.className = 'sports-cd-group';
                heading.textContent = group.group;
                wrap.append(heading);
            }
            const scroller = document.createElement('div');
            scroller.className = 'sports-table-scroll';
            const table = document.createElement('table');
            table.className = 'sports-table';
            const head = document.createElement('thead');
            head.innerHTML = '<tr><th scope="col" class="is-pos"><abbr title="Position">#</abbr></th>' +
                '<th scope="col" class="is-team">Team</th>' +
                '<th scope="col"><abbr title="Played">P</abbr></th><th scope="col" class="is-wdl"><abbr title="Won">W</abbr></th>' +
                '<th scope="col" class="is-wdl"><abbr title="Drawn">D</abbr></th><th scope="col" class="is-wdl"><abbr title="Lost">L</abbr></th>' +
                '<th scope="col"><abbr title="Goal difference">GD</abbr></th><th scope="col" class="is-pts"><abbr title="Points">Pts</abbr></th></tr>';
            const body = document.createElement('tbody');
            group.table.forEach(row => {
                const tr = document.createElement('tr');
                const zone = useZones ? zoneFor(code, row.position, group.table.length) : null;
                if (zone) {
                    tr.dataset.zone = zone;
                    tr.title = ZONE_LABELS[zone];
                    usedZones.add(zone);
                }
                const position = document.createElement('td');
                position.className = 'is-pos';
                position.textContent = row.position == null ? '' : String(row.position);
                const team = document.createElement('th');
                team.scope = 'row';
                team.className = 'is-team';
                const crest = createCrest(row.team || {}, 'sports-table-crest');
                const label = document.createElement('span');
                label.textContent = escapeText(row.team && (row.team.shortName || row.team.name)) || 'Unknown team';
                const cell = document.createElement('span');
                cell.className = 'sports-team-cell';
                cell.append(crest, label);
                team.append(cell);
                tr.append(position, team);
                const gd = Number.isInteger(row.goalDifference) ? row.goalDifference : null;
                [[row.playedGames, ''], [row.won, 'is-wdl'], [row.draw, 'is-wdl'], [row.lost, 'is-wdl'],
                 [gd == null ? null : (gd > 0 ? `+${gd}` : String(gd)), ''], [row.points, 'is-pts']]
                    .forEach(([value, className]) => {
                        const cell = document.createElement('td');
                        if (className) cell.className = className;
                        cell.textContent = value == null ? '–' : String(value);
                        tr.append(cell);
                    });
                body.append(tr);
            });
            table.append(head, body);
            scroller.append(table);
            wrap.append(scroller);
        });
        if (usedZones.size) {
            const legend = document.createElement('ul');
            legend.className = 'sports-zone-legend';
            Object.keys(ZONE_LABELS).filter(zone => usedZones.has(zone)).forEach(zone => {
                const item = document.createElement('li');
                item.dataset.zone = zone;
                item.textContent = ZONE_LABELS[zone];
                legend.append(item);
            });
            wrap.append(legend);
            if (code !== 'CL') {
                const note = document.createElement('p');
                note.className = 'sports-cd-note';
                note.textContent = 'Usual places for this league. Cup winners and extra European places can change them; some Champions League places go through qualifying rounds.';
                wrap.append(note);
            }
        }
        return wrap;
    }

    function renderCompetitionMatches(matches, kind) {
        const items = Array.isArray(matches) ? matches : [];
        if (!items.length) {
            return createPanelMessage(kind === 'upcoming'
                ? 'No upcoming fixtures are scheduled for this competition.'
                : 'No results yet this season.');
        }
        const list = document.createElement('ol');
        list.className = 'sports-cd-matches';
        items.forEach(match => {
            const item = document.createElement('li');
            const link = document.createElement('a');
            link.className = 'sports-cd-match';
            const url = detailsUrl(match);
            if (url) link.href = url;
            const when = document.createElement('span');
            when.className = 'sports-cd-when';
            when.textContent = formatKickoff(match.kickoff);
            const home = document.createElement('span');
            home.className = 'sports-cd-team is-home';
            const homeName = document.createElement('span');
            homeName.textContent = teamName(match.homeTeam, 'Home team');
            home.append(homeName, createCrest(match.homeTeam || {}, 'sports-table-crest'));
            const middle = document.createElement('span');
            middle.className = 'sports-cd-score';
            const score = scoreText(match, ' – ');
            middle.textContent = kind === 'recent' && score ? score : 'vs';
            const away = document.createElement('span');
            away.className = 'sports-cd-team is-away';
            const awayName = document.createElement('span');
            awayName.textContent = teamName(match.awayTeam, 'Away team');
            away.append(createCrest(match.awayTeam || {}, 'sports-table-crest'), awayName);
            link.append(when, home, middle, away);
            item.append(link);
            list.append(item);
        });
        return list;
    }

    function renderScorers(scorers) {
        const items = Array.isArray(scorers) ? scorers : [];
        if (!items.length) return createPanelMessage('No top scorers are listed for this competition yet.');
        const scroller = document.createElement('div');
        scroller.className = 'sports-table-scroll';
        const table = document.createElement('table');
        table.className = 'sports-table is-scorers';
        const head = document.createElement('thead');
        head.innerHTML = '<tr><th scope="col" class="is-pos">#</th><th scope="col" class="is-team">Player</th>' +
            '<th scope="col"><abbr title="Matches played">MP</abbr></th><th scope="col" class="is-wdl"><abbr title="Assists">A</abbr></th>' +
            '<th scope="col" class="is-wdl"><abbr title="Penalty goals">Pen</abbr></th><th scope="col" class="is-pts">Goals</th></tr>';
        const body = document.createElement('tbody');
        items.forEach((scorer, index) => {
            const tr = document.createElement('tr');
            const position = document.createElement('td');
            position.className = 'is-pos';
            position.textContent = String(index + 1);
            const player = document.createElement('th');
            player.scope = 'row';
            player.className = 'is-team';
            const text = document.createElement('span');
            text.className = 'sports-scorer';
            const name = document.createElement('strong');
            name.textContent = scorer.playerName;
            const club = document.createElement('small');
            club.textContent = escapeText(scorer.team && (scorer.team.shortName || scorer.team.name));
            text.append(name, club);
            const cell = document.createElement('span');
            cell.className = 'sports-team-cell';
            cell.append(createCrest(scorer.team || {}, 'sports-table-crest'), text);
            player.append(cell);
            tr.append(position, player);
            [[scorer.playedMatches, ''], [scorer.assists, 'is-wdl'], [scorer.penalties, 'is-wdl'], [scorer.goals, 'is-pts']]
                .forEach(([value, className]) => {
                    const cell = document.createElement('td');
                    if (className) cell.className = className;
                    cell.textContent = value == null ? '–' : String(value);
                    tr.append(cell);
                });
            body.append(tr);
        });
        table.append(head, body);
        scroller.append(table);
        return scroller;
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

    // ---------- Match page: scoreboard, events timeline, where to watch, stats and line-ups ----------
    function element(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text != null) node.textContent = text;
        return node;
    }

    const GOAL_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20Zm0 3.3 2.9 2.1-1.1 3.4h-3.6L9.1 7.4 12 5.3Zm-6.7 4.4 1.2-.9 2.9 2.1-1.1 3.4-1.5.5-1.7-1.1.2-4Zm2.2 9.4-.5-1.5 1.1-1.4h3.6l1.1 3.4-.7 1.3a8 8 0 0 1-4.6-1.8Zm9 0a8 8 0 0 1-4.6 1.8l-.7-1.3 1.1-3.4h3.6l1.1 1.4-.5 1.5Zm1.2-5.4-1.7 1.1-1.5-.5-1.1-3.4 2.9-2.1 1.2.9.2 4Z"/></svg>';
    const SUB_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M7 4 3 8l4 4V9h10V7H7V4Zm10 8v3H7v2h10v3l4-4-4-4Z"/></svg>';

    // What the provider calls a match's state, in words a viewer reads
    function matchState(match) {
        if (match.status === 'LIVE') return { label: liveLabel(match), tone: 'live' };
        if (match.status === 'FINISHED') return { label: 'Full time', tone: 'done' };
        if (match.status === 'UPCOMING') return { label: 'Upcoming', tone: 'soon' };
        const detail = escapeText(match.statusDetail).replace(/_/g, ' ').toLowerCase();
        return { label: detail ? detail.charAt(0).toUpperCase() + detail.slice(1) : 'Status unknown', tone: 'other' };
    }

    function createScoreboard(match) {
        const state = matchState(match);
        const board = element('article', `sports-md-board is-${state.tone}`);

        const top = element('div', 'sports-md-top');
        const pill = element('span', `sports-md-state is-${state.tone}`, state.tone === 'live' ? null : state.label);
        if (state.tone === 'live') pill.append(createLiveTime(match));
        top.append(createCompetition(match, 'sports-md-competition', 'sports-md-emblem'), pill);

        const center = element('div', 'sports-md-center');
        const score = scoreText(match, ' – ');
        if (score && (match.status === 'LIVE' || match.status === 'FINISHED')) {
            center.append(element('strong', 'sports-md-score', score));
        } else if (match.status === 'UPCOMING' && match.kickoff && !Number.isNaN(new Date(match.kickoff).getTime())) {
            const when = new Date(match.kickoff);
            center.append(
                element('strong', 'sports-md-time',
                    new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit' }).format(when)),
                element('span', 'sports-md-day',
                    new Intl.DateTimeFormat(undefined, { weekday: 'short', day: 'numeric', month: 'short' }).format(when)),
            );
        } else {
            center.append(element('strong', 'sports-md-vs', 'vs'));
        }

        const teams = element('div', 'sports-md-teams');
        // Full names here: the board has room, and short names can be codes
        const fullName = team => team && team.name ? { ...team, shortName: team.name } : team;
        teams.append(
            createTeamBlock(fullName(match.homeTeam), 'Home', 'sports-md-crest', 'sports-md-team'),
            center,
            createTeamBlock(fullName(match.awayTeam), 'Away', 'sports-md-crest', 'sports-md-team'),
        );

        const kickoff = element('p', 'sports-md-kickoff');
        kickoff.innerHTML = CLOCK_SVG;
        kickoff.append(formatKickoff(match.kickoff));

        board.append(top, teams, kickoff);
        return board;
    }

    function createPanel(title, className) {
        const panel = element('section', `sports-md-panel${className ? ` ${className}` : ''}`);
        panel.append(element('h3', 'sports-md-panel-title', title));
        return panel;
    }

    // Which side an event belongs to: by team id, else by name; home when the provider says neither
    function eventSide(event, match) {
        const home = match.homeTeam || {};
        const away = match.awayTeam || {};
        if (event.teamId != null && away.id != null && String(event.teamId) === String(away.id)) return 'away';
        if (event.teamId != null && home.id != null && String(event.teamId) === String(home.id)) return 'home';
        const name = escapeText(event.teamName).toLowerCase();
        if (name && name === escapeText(away.name).toLowerCase()) return 'away';
        return 'home';
    }

    // Card colour from any provider's wording: YELLOW_RED (football-data.org), "Yellow/Red card" (Sportmonks)...
    const CARD_LABELS = { yellow: 'Yellow card', red: 'Red card', 'second-yellow': 'Second yellow' };
    function cardKind(detail) {
        const words = escapeText(detail).toLowerCase().replace(/[_\s-]+/g, '/');
        if (words.includes('yellow/red') || words.includes('second')) return 'second-yellow';
        return words.includes('red') ? 'red' : 'yellow';
    }

    function eventIcon(event) {
        const icon = element('span', 'sports-md-icon');
        if (event.type === 'goal') {
            icon.classList.add('is-goal');
            icon.innerHTML = GOAL_SVG;
        } else if (event.type === 'card') {
            icon.classList.add(`is-${cardKind(event.detail)}`);
        } else if (event.type === 'substitution') {
            icon.classList.add('is-sub');
            icon.innerHTML = SUB_SVG;
        } else if (event.type === 'var') {
            icon.classList.add('is-var');
            icon.textContent = 'VAR';
        } else {
            icon.classList.add('is-other');
        }
        return icon;
    }

    function eventLabel(event) {
        const detail = escapeText(event.detail);
        const lower = detail.toLowerCase();
        if (event.type === 'goal') {
            if (lower.includes('own')) return 'Own goal';
            if (lower.includes('penalty')) return 'Penalty';
            return 'Goal';
        }
        if (event.type === 'card') return CARD_LABELS[cardKind(detail)];
        if (event.type === 'substitution') return 'Substitution';
        if (event.type === 'var') return detail || 'VAR check';
        return detail || 'Event';
    }

    function createEventsPanel(match) {
        const panel = createPanel('Match events', 'sports-md-events');
        const events = Array.isArray(match.events) ? match.events : [];
        if (!events.length) {
            panel.append(element('p', 'sports-md-empty', match.status === 'UPCOMING'
                ? 'Goals, cards and substitutions appear here once the match starts.'
                : 'The data provider has not sent goals, cards or substitutions for this match.'));
            return panel;
        }
        const list = element('ol', 'sports-md-timeline');
        events.forEach(event => {
            const row = element('li', `sports-md-event is-${eventSide(event, match)}`);
            const minute = Number.isInteger(event.minute)
                ? `${event.minute}'${Number.isInteger(event.extraMinute) && event.extraMinute > 0 ? `+${event.extraMinute}` : ''}`
                : '–';
            const body = element('div', 'sports-md-event-body');
            const text = element('div', 'sports-md-event-text');
            const player = escapeText(event.playerName);
            text.append(element('strong', null, player || eventLabel(event)));
            if (player) text.append(element('span', null, eventLabel(event)));
            body.append(eventIcon(event), text);
            row.append(element('span', 'sports-md-minute', minute), body);
            list.append(row);
        });
        panel.append(list);
        return panel;
    }

    function createWatchPanel(match) {
        const panel = createPanel('Where to watch', 'sports-md-watch');
        const playback = match.playback || {};
        panel.append(element('p', 'sports-md-note', playback.available
            ? 'A verified way to watch this match is available.'
            : escapeText(playback.message) || 'No free authorized stream is currently available for this match.'));
        const links = element('div', 'sports-md-links');
        (playback.officialViewingLinks || []).forEach(provider => {
            const url = trustedOfficialUrl(provider.url);
            if (!url) return;
            const link = element('a', 'sports-md-link', escapeText(provider.name) || 'Official platform');
            link.href = url;
            link.target = '_blank';
            link.rel = 'noopener noreferrer';
            links.append(link);
        });
        if (links.children.length) panel.append(links);
        panel.append(element('p', 'sports-md-fineprint',
            'Broadcast rights vary by country. HomeFlix does not embed these platforms; check each official schedule.'));
        return panel;
    }

    // API-Football statistics: [{team, statistics: [{type, value}]}], one entry per team
    function createStatsPanel(match) {
        const sides = Array.isArray(match.statistics) ? match.statistics : [];
        if (sides.length < 2) return null;
        const [home, away] = sides;
        const value = (side, type) => ((side.statistics || []).find(item => item.type === type) || {}).value;
        const number = raw => {
            const parsed = parseFloat(String(raw == null ? '' : raw).replace('%', ''));
            return Number.isFinite(parsed) ? parsed : 0;
        };
        const panel = createPanel('Statistics', 'sports-md-stats');
        const list = element('ul', 'sports-md-stat-list');
        (home.statistics || []).forEach(item => {
            const homeRaw = item.value;
            const awayRaw = value(away, item.type);
            if (homeRaw == null && awayRaw == null) return;
            const total = number(homeRaw) + number(awayRaw);
            const share = total ? Math.round((number(homeRaw) / total) * 100) : 50;
            const row = element('li', 'sports-md-stat');
            const labels = element('div', 'sports-md-stat-labels');
            labels.append(element('strong', null, homeRaw == null ? '0' : String(homeRaw)),
                element('span', null, escapeText(item.type)),
                element('strong', null, awayRaw == null ? '0' : String(awayRaw)));
            const bar = element('div', 'sports-md-stat-bar');
            const fill = element('span');
            fill.style.width = `${share}%`;
            bar.append(fill);
            row.append(labels, bar);
            list.append(row);
        });
        if (!list.children.length) return null;
        panel.append(list);
        return panel;
    }

    // API-Football line-ups: [{team, formation, startXI: [{player: {number, name, pos}}]}]
    function createLineupsPanel(match) {
        const sides = Array.isArray(match.lineups) ? match.lineups : [];
        if (!sides.length) return null;
        const panel = createPanel('Line-ups', 'sports-md-lineups');
        const columns = element('div', 'sports-md-lineup-columns');
        sides.slice(0, 2).forEach(side => {
            const column = element('div', 'sports-md-lineup');
            const head = element('p', 'sports-md-lineup-head');
            head.append(element('strong', null, escapeText(side.team && side.team.name) || 'Team'));
            if (side.formation) head.append(element('span', null, escapeText(side.formation)));
            const list = element('ol', 'sports-md-lineup-list');
            (side.startXI || []).forEach(entry => {
                const player = (entry && entry.player) || {};
                const item = element('li');
                item.append(element('span', 'sports-md-shirt', player.number != null ? String(player.number) : ''),
                    element('span', null, escapeText(player.name) || 'Unknown player'));
                list.append(item);
            });
            column.append(head, list);
            columns.append(column);
        });
        panel.append(columns);
        return panel;
    }

    // A live match is fetched again every minute (quietly: no loading line, and a failed refresh keeps
    // what is shown) so the score, events and clock follow the match, and stop at half time
    async function renderMatchDetail(id, quiet) {
        const sectionNode = document.getElementById('matchDetailSection');
        const detail = document.getElementById('matchDetail');
        const title = document.getElementById('matchDetailTitle');
        const heading = sectionNode.querySelector('.sports-section-heading');
        sectionNode.hidden = false;
        if (!quiet) detail.replaceChildren(element('p', 'sports-md-loading', 'Loading match information…'));
        try {
            const match = await getJson(`/api/sports/matches/${encodeURIComponent(id)}`);
            if (match.status === 'LIVE') whenVisibleIn(LIVE_REFRESH_MS, () => renderMatchDetail(id, true));
            heading.hidden = true;  // the scoreboard names both teams
            document.title = `${teamName(match.homeTeam, 'Home')} vs ${teamName(match.awayTeam, 'Away')} - HOME FLIX`;
            const back = element('a', 'sports-md-back', 'All fixtures');
            back.href = match.status === 'FINISHED' ? '/sports#recentSection' : '/sports#upcomingSection';

            const grid = element('div', 'sports-md-grid');
            grid.append(createEventsPanel(match), createWatchPanel(match));
            const extras = [createStatsPanel(match), createLineupsPanel(match)].filter(Boolean);
            detail.replaceChildren(back, createScoreboard(match), grid, ...extras);
        } catch (error) {
            if (quiet) {
                whenVisibleIn(LIVE_REFRESH_MS, () => renderMatchDetail(id, true));
                return;
            }
            heading.hidden = false;
            title.textContent = 'Match';
            const message = element('p', 'sports-empty', error.message);
            const back = element('a', 'sports-md-back', 'Back to fixtures');
            back.href = '/sports#upcomingSection';
            detail.replaceChildren(message, back);
        }
    }

    function applySectionVisibility() {
        const sections = {
            live: ['liveSection', 'providersSection'],
            competitions: ['competitionsSection', 'providersSection'],
            match: ['matchDetailSection'],  // its "Where to watch" panel lists the official destinations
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
            showCompetitionSkeletons();
            tasks.push(getJson('/api/sports/competitions')
                .then(data => renderCompetitions(data.competitions))
                .catch(error => {
                    renderCompetitionsUnavailable(error);
                    throw error;
                }));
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
            // The server's own reasons (which provider refused, and why), each once
            const reasons = [...new Set(failures.map(result => result.reason && result.reason.message).filter(Boolean))];
            const detail = reasons.length ? ` Reason: ${reasons.slice(0, 2).join(' · ')}` : '';
            setStatus(`Some football data is unavailable.${detail} Official video destinations remain available.`, true);
        } else if (scoreBatUnavailable) {
            setStatus('Football data loaded, but ScoreBat highlights are unavailable right now.', true);
        } else {
            setStatus('Football data updated. Live scores do not mean a live video stream is available.', false);
        }
        if (section !== 'competitions' && section !== 'match') whenVisibleIn(LIVE_REFRESH_MS, refreshLive);
        if (initialMatchId) await renderMatchDetail(initialMatchId);
    }

    // Scores, minutes and the list of live matches move on: fetch them again every minute.
    // A failed refresh keeps what is shown and tries again a minute later
    async function refreshLive() {
        try {
            const data = await getJson('/api/sports/live');
            renderLive(data.matches || []);
            syncLiveTimes(data.matches || []);
        } catch (_error) {
            // keep the last answer on screen
        }
        whenVisibleIn(LIVE_REFRESH_MS, refreshLive);
    }

    const closePlayerButton = document.getElementById('closeScorebatPlayer');
    if (closePlayerButton) closePlayerButton.addEventListener('click', function () {
        if (iframeTimer) window.clearTimeout(iframeTimer);
        iframeTimer = null;
        activeVideoId = null;
        document.getElementById('scorebatFrame').src = 'about:blank';
        document.getElementById('scorebatPlayer').hidden = true;
    });

    bindCompetitionControls();
    load();
}());
