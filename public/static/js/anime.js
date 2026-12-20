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

    // A Browse card: an AniList title, opened through /anime/details/<AniList id>
    function browseCardHtml(card) {
        const poster = card.poster
            ? `<img src="${escapeHtml(card.poster)}" alt="" loading="lazy">`
            : `<span class="anime-poster-placeholder">${escapeHtml((card.title || '?').charAt(0))}</span>`;
        const meta = [
            card.rating ? `<span class="anime-score">★ ${Number(card.rating).toFixed(1)}</span>` : '',
            card.year ? `<span>${escapeHtml(card.year)}</span>` : '',
        ].join('');
        const badge = card.badge ? `<span class="anime-badges"><span class="anime-badge">${escapeHtml(card.badge)}</span></span>` : '';
        return `
            <article class="anime-card">
                <div class="anime-poster-box">
                    <a href="${escapeHtml(card.url)}" class="anime-poster" aria-label="${escapeHtml(card.title)}">
                        ${poster}
                        ${badge}
                    </a>
                </div>
                <a href="${escapeHtml(card.url)}" class="anime-card-title">${escapeHtml(card.title)}</a>
                <div class="anime-card-meta">${meta}</div>
            </article>`;
    }

    function initBrowse() {
        const grid = document.getElementById('animeGrid');
        if (!grid) return;
        const filtersBox = document.getElementById('animeFilters');
        const sentinel = document.getElementById('animeScrollSentinel');
        const status = document.getElementById('animeBrowseStatus');
        const formatTabs = document.querySelectorAll('.anime-kind-tabs .genre-tab');
        // One choice per filter dropdown (demographic, genre, theme); '' = All
        const filters = {};
        filtersBox.querySelectorAll('[data-group]').forEach(row => { filters[row.dataset.group] = ''; });
        const state = { format: '', sort: 'popular', page: 1, loading: false, hasMore: false, request: 0 };

        async function load(reset) {
            if (reset) { state.page = 1; grid.innerHTML = ''; }
            const requestId = ++state.request;  // a newer filter click wins over a slow older answer
            let failed = false;
            state.loading = true;
            state.hasMore = false;
            status.textContent = 'Loading…';
            try {
                const params = new URLSearchParams({ format: state.format, sort: state.sort, page: state.page, ...filters });
                const response = await fetch(`/api/anime/browse?${params}`);
                if (!response.ok) throw new Error(`HTTP ${response.status}`);
                const data = await response.json();
                if (requestId !== state.request) return;
                grid.insertAdjacentHTML('beforeend', data.items.map(browseCardHtml).join(''));
                status.textContent = grid.children.length ? '' : 'No anime found for these filters.';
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

        formatTabs.forEach(tab => tab.addEventListener('click', () => {
            if (tab.dataset.format === state.format) return;
            state.format = tab.dataset.format;
            formatTabs.forEach(t => t.classList.toggle('active', t === tab));
            load(true);
        }));
        // The filter dropdowns sit on the format line while everything fits; when the line is too
        // long (the format pills would be cut) they take a line of their own (.stacked, anime.css).
        // Their width changes with the choice, so this runs after each pick as well as on resize.
        const controls = formatTabs[0].closest('.anime-browse-controls');
        const formatRow = formatTabs[0].parentElement;
        function fitControls() {
            controls.classList.remove('stacked');
            if (formatRow.scrollWidth > formatRow.clientWidth + 1) controls.classList.add('stacked');
        }
        fitControls();
        window.addEventListener('resize', fitControls);
        if (document.fonts) document.fonts.ready.then(fitControls);

        // The controls stick under the navbar while the grid scrolls (anime.css); once stuck they
        // get .is-stuck, which draws a line under them. Checked at most once a frame.
        let stuckCheck = 0;
        function markStuck() {
            stuckCheck = 0;
            const stickyTop = parseFloat(getComputedStyle(controls).top) || 0;
            controls.classList.toggle('is-stuck', controls.getBoundingClientRect().top <= stickyTop + 0.5);
        }
        window.addEventListener('scroll', () => {
            if (!stuckCheck) stuckCheck = requestAnimationFrame(markStuck);
        }, { passive: true });
        markStuck();

        // Sort and the three filters are the same dropdown; the Sort one has the group 'sort'
        initDropdowns(document.getElementById('animeBrowse'), (group, value) => {
            fitControls();
            if (group === 'sort') {
                if (value === state.sort) return;
                state.sort = value;
            } else {
                if (value === filters[group]) return;
                filters[group] = value;
            }
            load(true);
        });

        load(true);
    }

    // ---------- Browse dropdowns (Sort, Demographic, Genre, Theme) ----------
    // A button that opens a listbox whose options each show an icon (templates/anime.html).
    // Mouse: click to open and pick, click elsewhere to close. Keyboard: Enter, Space or an arrow
    // opens it; the arrows, Home and End move; Enter or Space picks; Escape and Tab close it.
    // onChoose(group, value) gets every pick; in a filter, value '' means All.
    function initDropdowns(box, onChoose) {
        let openDropdown = null;
        const optionsOf = dropdown => [...dropdown.querySelectorAll('[role="option"]')];

        // Focuses an option without scrolling the page, scrolling only the menu to show it
        function focusOption(menu, option) {
            option.focus({ preventScroll: true });
            if (option.offsetTop < menu.scrollTop) {
                menu.scrollTop = option.offsetTop - 6;
            } else if (option.offsetTop + option.offsetHeight > menu.scrollTop + menu.clientHeight) {
                menu.scrollTop = option.offsetTop + option.offsetHeight - menu.clientHeight + 6;
            }
        }

        function close(dropdown, focusToggle) {
            if (!dropdown || dropdown !== openDropdown) return;
            const toggle = dropdown.querySelector('.anime-dropdown-toggle');
            dropdown.querySelector('[role="listbox"]').hidden = true;
            dropdown.classList.remove('open', 'align-right');
            toggle.setAttribute('aria-expanded', 'false');
            openDropdown = null;
            if (focusToggle) toggle.focus();
        }

        function open(dropdown) {
            close(openDropdown, false);
            const menu = dropdown.querySelector('[role="listbox"]');
            menu.hidden = false;
            dropdown.classList.add('open');
            dropdown.querySelector('.anime-dropdown-toggle').setAttribute('aria-expanded', 'true');
            openDropdown = dropdown;
            // A menu that would run off the right edge of the screen opens leftwards instead
            const right = menu.getBoundingClientRect().right;
            dropdown.classList.toggle('align-right', right > document.documentElement.clientWidth - 8);
            const options = optionsOf(dropdown);
            const selected = options.find(o => o.getAttribute('aria-selected') === 'true') || options[0];
            menu.scrollTop = selected.offsetTop - (menu.clientHeight - selected.offsetHeight) / 2;
            selected.focus({ preventScroll: true });
        }

        function choose(dropdown, option) {
            const value = option.dataset.value;
            const group = dropdown.dataset.label;
            const label = value ? option.textContent.trim() : group;  // a filter's All shows the group's name
            optionsOf(dropdown).forEach(o => o.setAttribute('aria-selected', String(o === option)));
            const text = document.createElement('span');
            text.className = 'anime-dropdown-text';
            text.textContent = label;
            const toggle = dropdown.querySelector('.anime-dropdown-toggle');
            toggle.replaceChildren(option.querySelector('svg').cloneNode(true), text);
            toggle.setAttribute('aria-label', `${group}: ${value ? label : 'All'}`);
            dropdown.classList.toggle('active', value !== '' && dropdown.dataset.group !== 'sort');  // a filter is red while it holds a choice
            close(dropdown, true);
            onChoose(dropdown.dataset.group, value);
        }

        box.querySelectorAll('.anime-dropdown').forEach(dropdown => {
            const toggle = dropdown.querySelector('.anime-dropdown-toggle');
            const menu = dropdown.querySelector('[role="listbox"]');

            toggle.addEventListener('click', () => {
                if (openDropdown === dropdown) close(dropdown, false);
                else open(dropdown);
            });
            toggle.addEventListener('keydown', event => {
                if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
                event.preventDefault();
                open(dropdown);
            });
            menu.addEventListener('click', event => {
                const option = event.target.closest('[role="option"]');
                if (option) choose(dropdown, option);
            });
            menu.addEventListener('keydown', event => {
                const options = optionsOf(dropdown);
                const index = options.indexOf(document.activeElement);
                let next;
                switch (event.key) {
                    case 'ArrowDown': next = options[Math.min(index + 1, options.length - 1)]; break;
                    case 'ArrowUp': next = options[Math.max(index - 1, 0)]; break;
                    case 'Home': next = options[0]; break;
                    case 'End': next = options[options.length - 1]; break;
                    case 'Enter':
                        event.preventDefault();
                        if (index >= 0) choose(dropdown, options[index]);
                        return;
                    case ' ':
                        event.preventDefault();  // no page scroll; the pick happens on keyup, below
                        return;
                    case 'Escape':
                        event.preventDefault();
                        close(dropdown, true);
                        return;
                    case 'Tab':
                        // Back on the toggle before the browser moves focus, so Tab goes on to the next control
                        close(dropdown, true);
                        return;
                    default:
                        return;
                }
                event.preventDefault();
                focusOption(menu, next);
            });
            // Space picks on keyup: a button acts on Space's keyup, so picking on keydown would hand
            // that keyup to the toggle (focused again after the pick) and reopen the menu
            menu.addEventListener('keyup', event => {
                if (event.key !== ' ') return;
                const option = document.activeElement.closest('[role="option"]');
                if (option && menu.contains(option)) choose(dropdown, option);
            });
        });

        document.addEventListener('click', event => {
            if (openDropdown && !openDropdown.contains(event.target)) close(openDropdown, false);
        });
        window.addEventListener('resize', () => close(openDropdown, false));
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
            const data = await (await fetch('/api/tmdb_watched')).json();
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
            const response = await fetch(`/api/tmdb_watched/${box.dataset.kind}/${box.dataset.tmdbId}`, {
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
