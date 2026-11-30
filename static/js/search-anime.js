// Search page: an "Anime" row with AniList results, loaded after the page so a slow AniList
// never holds up the movie and TV results. Anime already shown in those rows are left out.
(function () {
    function normalize(text) {
        return String(text || '').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
    }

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
        if (anime.anilist_url) {
            top.appendChild(iconButton('title-card-expand-button', 'Open on AniList', 'M19 9l-7 7-7-7', false,
                () => { window.open(anime.anilist_url, '_blank', 'noopener'); }));
        }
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
        let shown = [];
        try { shown = JSON.parse(row.dataset.shown || '[]'); } catch (e) { /* show everything */ }
        const already = new Set(shown.map(normalize));

        let results = [];
        try {
            const response = await fetch(`/api/search/anime?q=${encodeURIComponent(row.dataset.query || '')}`);
            if (!response.ok) return;
            results = (await response.json()).results || [];
        } catch (e) {
            return; // AniList unreachable: the page simply has no Anime row
        }

        const others = results.filter(a => !(a.names || [a.title]).some(n => already.has(normalize(n))));
        if (!others.length) return;

        const slider = document.getElementById('search-anime-slider');
        others.forEach(anime => slider.appendChild(card(anime)));
        document.getElementById('search-anime-count').textContent = `(${others.length})`;
        row.hidden = false;
        const empty = document.getElementById('search-empty');
        if (empty) empty.hidden = true;
    }

    document.addEventListener('DOMContentLoaded', load);
})();
