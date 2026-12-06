// Search page: an "Anime" row with paginated AniList results, loaded independently so a slow
// AniList never holds up the movie and TV results.
(function () {
    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text != null) node.textContent = text;
        return node;
    }

    function iconButton(className, label, path, filled, onClick) {
        const button = el('button', className);
        button.setAttribute('aria-label', label);
        button.innerHTML = filled
            ? `<svg viewBox="0 0 24 24" fill="currentColor"><path d="${path}"/></svg>`
            : `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><path d="${path}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
        button.addEventListener('click', onClick);
        return button;
    }

    function card(anime) {
        const root = el('div', 'title-card loaded');
        root.dataset.type = 'anime';
        root.dataset.id = anime.anilist_id;
        const image = el('div', 'title-card-image');
        if (anime.poster) {
            const img = el('img');
            img.src = anime.poster;
            img.alt = anime.title;
            img.loading = 'lazy';
            image.appendChild(img);
        } else {
            image.appendChild(el('div', 'placeholder-image', (anime.title || '?').charAt(0)));
        }

        const meta = el('div', 'title-card-metadata');
        const top = el('div', 'metadata-top');
        top.appendChild(iconButton('title-card-play-button', 'Play', 'M8 5v14l11-7z', true,
            () => { window.location.href = anime.watch_url; }));
        top.appendChild(iconButton('title-card-expand-button', 'More Info', 'M19 9l-7 7-7-7', false,
            () => { window.location.href = anime.details_url; }));
        meta.appendChild(top);

        const bottom = el('div', 'metadata-bottom');
        bottom.appendChild(el('h3', 'title-card-title', anime.title));
        const details = [anime.format === 'MOVIE' ? 'Movie' : anime.format, anime.year,
            anime.episodes && anime.format !== 'MOVIE' ? `${anime.episodes} ep` : null,
            anime.score ? `★ ${(anime.score / 10).toFixed(1)}` : null].filter(Boolean);
        const genres = el('div', 'title-card-genres');
        details.concat(anime.genres || []).slice(0, 4).forEach(text => genres.appendChild(el('span', 'genre-tag', text)));
        bottom.appendChild(genres);
        meta.appendChild(bottom);

        image.appendChild(meta);
        root.appendChild(image);
        return root;
    }

    async function load() {
        const row = document.getElementById('search-anime');
        if (!row) return;
        const slider = document.getElementById('search-anime-slider');
        const count = document.getElementById('search-anime-count');
        const status = document.getElementById('search-anime-status');
        const more = document.getElementById('search-anime-more');
        let page = 0;
        let loaded = 0;
        let loading = false;

        async function loadPage(nextPage) {
            if (loading) return;
            loading = true;
            more.disabled = true;
            more.textContent = 'Loading Anime...';
            status.hidden = true;

            try {
                const params = new URLSearchParams({
                    q: row.dataset.query || '',
                    page: String(nextPage),
                });
                const response = await fetch(`/api/search/anime?${params}`);
                if (!response.ok) throw new Error(`Anime search failed with status ${response.status}`);
                const data = await response.json();
                if (data.error) throw new Error(data.error);

                const results = data.results || [];
                results.forEach(anime => slider.appendChild(card(anime)));
                loaded += results.length;
                page = nextPage;
                count.textContent = `(${loaded})`;
                more.hidden = !data.has_next;
                more.textContent = 'Load More Anime';
                if (loaded) {
                    row.hidden = false;
                    const empty = document.getElementById('search-empty');
                    if (empty) empty.hidden = true;
                }
            } catch (error) {
                console.error('Error loading anime search results:', error);
                row.hidden = false;
                status.textContent = 'Could not load anime. Try again.';
                status.hidden = false;
                more.hidden = false;
                more.textContent = 'Retry Anime Search';
            } finally {
                loading = false;
                more.disabled = false;
            }
        }

        more.addEventListener('click', () => loadPage(page + 1));
        loadPage(1);
    }

    document.addEventListener('DOMContentLoaded', load);
})();
