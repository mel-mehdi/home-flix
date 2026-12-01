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
        return `
            <article class="anime-card">
                <a href="${openUrl}" class="anime-poster" aria-label="${escapeHtml(card.title)}">
                    ${poster}
                    <span class="anime-badges"><span class="anime-badge">${card.kind === 'tv' ? 'TV' : 'Movie'}</span></span>
                    <span class="anime-play" aria-hidden="true"><svg width="22" height="22" viewBox="0 0 24 24"><path d="M8 5v14l11-7z" fill="currentColor"/></svg></span>
                </a>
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

    document.addEventListener('DOMContentLoaded', () => {
        initSpotlight();
        initRows();
        initBrowse();
    });
})();
