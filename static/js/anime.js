// Anime page (templates/anime.html): spotlight carousel, row arrows and the Browse grid.

(function () {
    // ---------- Spotlight carousel: auto-advances every 7 s, pauses while hovered ----------
    function initSpotlight() {
        const root = document.getElementById('animeSpotlight');
        if (!root) return;
        const slides = root.querySelectorAll('.anime-slide');
        const dots = root.querySelectorAll('.anime-dot');
        if (slides.length < 2) return;
        let current = 0;
        let timer = null;

        function show(index) {
            current = (index + slides.length) % slides.length;
            slides.forEach((s, i) => {
                s.classList.toggle('active', i === current);
                s.setAttribute('aria-hidden', i === current ? 'false' : 'true');
            });
            dots.forEach((d, i) => d.classList.toggle('active', i === current));
        }
        function start() { stop(); timer = setInterval(() => show(current + 1), 7000); }
        function stop() { if (timer) clearInterval(timer); timer = null; }

        dots.forEach(dot => dot.addEventListener('click', () => { show(Number(dot.dataset.index)); start(); }));
        root.addEventListener('mouseenter', stop);
        root.addEventListener('mouseleave', start);
        start();
    }

    // ---------- Row arrows: scroll one screen of cards, disabled at either end ----------
    function initRows() {
        document.querySelectorAll('.anime-row').forEach(row => {
            const track = row.querySelector('.anime-track');
            const [prev, next] = row.querySelectorAll('.anime-arrow');
            if (!track || !prev || !next) return;
            function update() {
                prev.disabled = track.scrollLeft <= 4;
                next.disabled = track.scrollLeft + track.clientWidth >= track.scrollWidth - 4;
            }
            [prev, next].forEach(btn => btn.addEventListener('click', () => {
                track.scrollBy({ left: Number(btn.dataset.dir) * track.clientWidth * 0.85 });
            }));
            track.addEventListener('scroll', update, { passive: true });
            window.addEventListener('resize', update);
            update();
        });
    }

    // ---------- Browse grid ----------
    function escapeHtml(text) {
        const div = document.createElement('div');
        div.textContent = text == null ? '' : String(text);
        return div.innerHTML;
    }

    function cardHtml(card) {
        const openUrl = `/anime/open/${card.kind}/${card.tmdb_id}`;
        const poster = card.poster
            ? `<img src="${escapeHtml(card.poster)}" alt="" loading="lazy">`
            : `<span class="anime-poster-placeholder">${escapeHtml((card.title || '?').charAt(0))}</span>`;
        const meta = [
            card.rating ? `<span class="anime-score">★ ${Number(card.rating).toFixed(1)}</span>` : '',
            card.year ? `<span>${escapeHtml(card.year)}</span>` : '',
        ].join('');
        const actions = document.getElementById('animeActionsTemplate');
        return `
            <article class="anime-card">
                <div class="anime-poster-box" data-kind="${card.kind}" data-tmdb-id="${card.tmdb_id}"
                     data-title="${escapeHtml(card.title)}" data-play-url="${openUrl}?play=1" data-open-url="${openUrl}">
                    <a href="${openUrl}" class="anime-poster" aria-label="${escapeHtml(card.title)}">
                        ${poster}
                        <span class="anime-badges"><span class="anime-badge">${card.kind === 'tv' ? 'TV' : 'Movie'}</span></span>
                    </a>
                    ${actions ? actions.innerHTML : ''}
                </div>
                <a href="${openUrl}" class="anime-card-title">${escapeHtml(card.title)}</a>
                <div class="anime-card-meta">${meta}</div>
            </article>`;
    }

    function initBrowse() {
        const grid = document.getElementById('animeGrid');
        if (!grid) return;
        const genresBox = document.getElementById('animeGenres');
        const sortSelect = document.getElementById('animeSort');
        const sentinel = document.getElementById('animeScrollSentinel');
        const status = document.getElementById('animeBrowseStatus');
        const kindTabs = document.querySelectorAll('.anime-kind-tabs .genre-tab');
        const genres = { tv: JSON.parse(genresBox.dataset.tv), movie: JSON.parse(genresBox.dataset.movie) };
        const state = { kind: 'tv', sort: 'popular', genre: '', page: 1, loading: false, hasMore: false, request: 0 };

        function renderGenres() {
            const chips = [['', 'All']].concat(genres[state.kind]);
            genresBox.innerHTML = chips.map(([id, label]) =>
                `<button class="anime-chip${id === state.genre ? ' active' : ''}" data-genre="${id}">${escapeHtml(label)}</button>`
            ).join('');
        }

        async function load(reset) {
            if (reset) { state.page = 1; grid.innerHTML = ''; }
            const requestId = ++state.request;  // a newer filter click wins over a slow older answer
            let failed = false;
            state.loading = true;
            state.hasMore = false;
            status.textContent = 'Loading…';
            try {
                const params = new URLSearchParams({ kind: state.kind, sort: state.sort, genre: state.genre, page: state.page });
                const response = await fetch(`/api/anime/browse?${params}`);
                if (!response.ok) throw new Error(`HTTP ${response.status}`);
                const data = await response.json();
                if (requestId !== state.request) return;
                grid.insertAdjacentHTML('beforeend', data.items.map(cardHtml).join(''));
                markListButtons(grid);
                status.textContent = grid.children.length ? '' : 'No anime found for this filter.';
                state.hasMore = Boolean(data.has_more);
            } catch (err) {
                if (requestId !== state.request) return;
                status.textContent = "Couldn't load anime. Scroll down to try again.";
                state.hasMore = true;  // scrolling back to the bottom retries this page
                state.page -= 1;  // the retry (loadNext) adds it back and asks for the same page
                failed = true;
            } finally {
                if (requestId === state.request) {
                    state.loading = false;
                    // A short page can leave the bottom on screen, which fires no new scroll event: keep filling it.
                    if (!failed && nearBottom()) loadNext();
                }
            }
        }

        // Loads the next page when the bottom of the grid comes within 600 px of the screen.
        const MARGIN = 600;
        function nearBottom() {
            return sentinel.getBoundingClientRect().top < window.innerHeight + MARGIN;
        }
        function loadNext() {
            if (state.loading || !state.hasMore) return;
            state.page += 1;
            load(false);
        }
        new IntersectionObserver(entries => {
            if (entries[entries.length - 1].isIntersecting) loadNext();
        }, { rootMargin: `0px 0px ${MARGIN}px 0px` }).observe(sentinel);

        kindTabs.forEach(tab => tab.addEventListener('click', () => {
            if (tab.dataset.kind === state.kind) return;
            state.kind = tab.dataset.kind;
            state.genre = '';  // genre IDs differ between series and movies
            kindTabs.forEach(t => t.classList.toggle('active', t === tab));
            renderGenres();
            load(true);
        }));
        genresBox.addEventListener('click', event => {
            const chip = event.target.closest('.anime-chip');
            if (!chip || chip.dataset.genre === state.genre) return;
            state.genre = chip.dataset.genre;
            renderGenres();
            load(true);
        });
        sortSelect.addEventListener('change', () => { state.sort = sortSelect.value; load(true); });

        renderGenres();
        load(true);
    }

    // ---------- Poster hover buttons: Play, My List, Like, More info (same as the home cards) ----------
    const ADD_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M19 13h-6v6h-2v-6H5v-2h6V5h2v6h6v2z" fill="currentColor"/></svg>';
    const CHECK_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 16.2L4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4L9 16.2z" fill="currentColor"/></svg>';
    const WATCH_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4.5C7 4.5 2.73 7.61 1 12c1.73 4.39 6 7.5 11 7.5s9.27-3.11 11-7.5c-1.73-4.39-6-7.5-11-7.5zM12 17c-2.76 0-5-2.24-5-5s2.24-5 5-5 5 2.24 5 5-2.24 5-5 5zm0-8c-1.66 0-3 1.34-3 3s1.34 3 3 3 3-1.34 3-3-1.34-3-3-3z" fill="currentColor"/></svg>';
    const WATCHED_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm-2 15-5-5 1.41-1.41L10 14.17l7.59-7.59L19 8l-9 9z" fill="currentColor"/></svg>';
    const inMyList = new Set();     // "movie:<tmdb id>" / "series:<tmdb id>"
    const watched = new Set();      // same keys, marked as watched
    const titleLookups = new Map(); // same key -> promise of /api/anime/title answer

    function listKey(box) {
        return `${box.dataset.kind === 'tv' ? 'series' : 'movie'}:${box.dataset.tmdbId}`;
    }

    function notify(message, type) {
        if (typeof homeflixApp !== 'undefined') homeflixApp.showNotification(message, type);
    }

    // A title's buttons sit in an element with data-kind / data-tmdb-id / data-title:
    // the poster box (round icon buttons) or the Spotlight's button row (icon + text)
    const TITLE_BOX = '.anime-poster-box, .anime-slide-buttons';

    function setButton(button, icon, label, text) {
        button.innerHTML = icon + (button.classList.contains('anime-btn') ? `<span>${text}</span>` : '');
        button.setAttribute('aria-label', label);
        button.title = label;
    }

    // Show the state of every My List and Watched button of the page (a title can be in several rows)
    function markListButtons(root) {
        (root || document).querySelectorAll(TITLE_BOX).forEach(box => {
            const key = listKey(box);
            const list = box.querySelector('[data-action="list"]');
            if (list) {
                const added = inMyList.has(key);
                setButton(list, added ? CHECK_ICON : ADD_ICON, added ? 'Remove from My List' : 'Add to My List', 'My List');
            }
            const seen = box.querySelector('[data-action="watched"]');
            if (seen) {
                const isWatched = watched.has(key);
                setButton(seen, isWatched ? WATCHED_ICON : WATCH_ICON,
                    isWatched ? 'Mark as unwatched' : 'Mark as watched', isWatched ? 'Watched' : 'Mark Watched');
                seen.classList.toggle('is-watched', isWatched);
            }
        });
    }

    async function loadWatched() {
        try {
            const data = await (await fetch('/api/anime/watched')).json();
            (data.watched || []).forEach(key => watched.add(key));
            markListButtons();
        } catch (err) { /* buttons keep their unwatched look */ }
    }

    async function toggleWatched(box, button) {
        const key = listKey(box);
        const title = box.dataset.title;
        const mark = !watched.has(key);
        button.disabled = true;
        try {
            const response = await fetch(`/api/anime/watched/${box.dataset.kind}/${box.dataset.tmdbId}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ watched: mark, title }),
            });
            const data = await response.json();
            if (!response.ok || !data.success) throw new Error(data.error || `HTTP ${response.status}`);
            if (mark) watched.add(key); else watched.delete(key);
            markListButtons();
            notify(mark ? `Marked "${title}" as watched` : `Marked "${title}" as unwatched`, mark ? 'success' : 'info');
        } catch (err) {
            notify(`Couldn't update "${title}". Try again.`, 'error');
        } finally {
            button.disabled = false;
        }
    }

    async function loadMyList() {
        try {
            const response = await fetch('/api/my-list');
            const data = await response.json();
            (data.items || []).forEach(item => {
                if (item.tmdb_id) inMyList.add(`${item.type}:${item.tmdb_id}`);
            });
            markListButtons();
        } catch (err) { /* buttons keep their + */ }
    }

    function lookupTitle(box) {
        const key = listKey(box);
        if (!titleLookups.has(key)) {
            const lookup = fetch(`/api/anime/title/${box.dataset.kind}/${box.dataset.tmdbId}`).then(r => r.json());
            lookup.catch(() => titleLookups.delete(key));  // a failed lookup is tried again next click
            titleLookups.set(key, lookup);
        }
        return titleLookups.get(key);
    }

    async function toggleMyList(box, button) {
        const key = listKey(box);
        const title = box.dataset.title;
        button.disabled = true;
        try {
            const info = await lookupTitle(box);
            if (!info.success) { notify(`"${title}" can't be added: it has no IMDb ID yet`, 'info'); return; }
            const action = inMyList.has(key) ? 'remove' : 'add';
            const response = await fetch('/api/my-list', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ action, type: key.split(':')[0], id: info.imdb_id, tmdb_id: Number(box.dataset.tmdbId), title }),
            });
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            if (action === 'add') inMyList.add(key); else inMyList.delete(key);
            markListButtons();
            notify(action === 'add' ? `Added "${title}" to My List` : `Removed "${title}" from My List`,
                action === 'add' ? 'success' : 'info');
        } catch (err) {
            notify("Couldn't update My List. Try again.", 'error');
        } finally {
            button.disabled = false;
        }
    }

    function initActions() {
        document.addEventListener('click', event => {
            const button = event.target.closest('[data-action]');
            if (!button) return;
            const box = button.closest(TITLE_BOX);
            if (!box) return;
            event.preventDefault();
            switch (button.dataset.action) {
                case 'play':
                    window.location.href = box.dataset.playUrl;
                    break;
                case 'more':
                    window.location.href = box.dataset.openUrl;
                    break;
                case 'list':
                    toggleMyList(box, button);
                    break;
                case 'watched':
                    toggleWatched(box, button);
                    break;
                case 'like': {
                    // Like on the home cards is only on this screen too: nothing is saved
                    const liked = button.getAttribute('aria-pressed') !== 'true';
                    button.setAttribute('aria-pressed', String(liked));
                    notify(liked ? `You liked "${box.dataset.title}"` : `You unliked "${box.dataset.title}"`,
                        liked ? 'success' : 'info');
                    break;
                }
            }
        });
        markListButtons();  // icons before the lists arrive
        loadMyList();
        loadWatched();
    }

    document.addEventListener('DOMContentLoaded', () => {
        initSpotlight();
        initRows();
        initActions();
        initBrowse();
    });
})();
