// Mark as watched on the home page: a button in every card's hover bar and one in the
// banner. Same behaviour as on the anime page (anime.js): a movie gets its mark, a series
// gets every episode marked; /api/tmdb_watched lists what is watched by TMDB ID.

(function () {
    const EYE = '<svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4.5C7 4.5 2.73 7.61 1 12c1.73 4.39 6 7.5 11 7.5s9.27-3.11 11-7.5c-1.73-4.39-6-7.5-11-7.5zM12 17c-2.76 0-5-2.24-5-5s2.24-5 5-5 5 2.24 5 5-2.24 5-5 5zm0-8c-1.66 0-3 1.34-3 3s1.34 3 3 3 3-1.34 3-3-1.34-3-3-3z" fill="currentColor"/></svg>';
    const DONE = '<svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm-2 15-5-5 1.41-1.41L10 14.17l7.59-7.59L19 8l-9 9z" fill="currentColor"/></svg>';
    const watched = new Set();  // "movie:<tmdb id>" / "series:<tmdb id>"

    // Cards and the banner keep type ('movie' | 'series') and TMDB ID in data attributes
    function keyOf(el) {
        const type = el.dataset.type === 'movie' ? 'movie' : 'series';
        return el.dataset.tmdbId ? `${type}:${el.dataset.tmdbId}` : null;
    }

    function heroData() { return document.querySelector('[data-hero="true"]'); }

    function paint(button, key) {
        const isWatched = Boolean(key) && watched.has(key);
        button.innerHTML = isWatched ? DONE : EYE;
        button.classList.toggle('is-watched', isWatched);
        const label = isWatched ? 'Mark as unwatched' : 'Mark as watched';
        button.title = label;
        button.setAttribute('aria-label', label);
    }

    // Every card has the same hover bar (index.html, title-cards.js, navigation.js):
    // the button goes right after "Add to My List"
    function addCardButtons(root) {
        root.querySelectorAll('.title-card .metadata-top').forEach(bar => {
            if (bar.querySelector('.title-card-watch-button')) return;
            const card = bar.closest('.title-card');
            if (!keyOf(card)) return;  // no TMDB ID: nothing to mark by
            const button = document.createElement('div');
            button.className = 'title-card-watch-button';
            button.setAttribute('role', 'button');
            button.tabIndex = 0;
            paint(button, keyOf(card));
            const add = bar.querySelector('.title-card-add-button');
            if (add) add.after(button); else bar.append(button);
        });
    }

    function repaintAll() {
        document.querySelectorAll('.title-card-watch-button').forEach(button => {
            paint(button, keyOf(button.closest('.title-card')));
        });
        const hero = heroData();
        const heroButton = document.getElementById('heroWatchBtn');
        if (hero && heroButton) paint(heroButton, keyOf(hero));
    }

    function notify(message, type) {
        if (typeof homeflixApp !== 'undefined') homeflixApp.showNotification(message, type);
    }

    async function toggle(el, button, title) {
        const key = keyOf(el);
        if (!key) return;
        const mark = !watched.has(key);
        const [type, tmdbId] = key.split(':');
        button.classList.add('is-busy');
        try {
            const response = await fetch(`/api/tmdb_watched/${type === 'movie' ? 'movie' : 'tv'}/${tmdbId}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ watched: mark, title }),
            });
            const data = await response.json();
            if (!response.ok || !data.success) throw new Error(data.error || `HTTP ${response.status}`);
            if (mark) watched.add(key); else watched.delete(key);
            repaintAll();
            notify(mark ? `Marked "${title}" as watched` : `Marked "${title}" as unwatched`, mark ? 'success' : 'info');
        } catch (err) {
            notify(`Couldn't update "${title}". Try again.`, 'error');
        } finally {
            button.classList.remove('is-busy');
        }
    }

    function onActivate(event) {
        const cardButton = event.target.closest('.title-card-watch-button');
        if (cardButton) {
            event.stopPropagation();  // not a click on the card (that opens the title)
            event.preventDefault();
            const card = cardButton.closest('.title-card');
            toggle(card, cardButton, card.dataset.title || 'this title');
            return;
        }
        const heroButton = event.target.closest('#heroWatchBtn');
        if (heroButton && heroData()) {
            const title = document.querySelector('.hero-title')?.textContent || 'this title';
            toggle(heroData(), heroButton, title.trim());
        }
    }

    document.addEventListener('DOMContentLoaded', () => {
        // Capture phase: runs before title-cards.js handles the click on the card
        document.addEventListener('click', onActivate, true);
        document.addEventListener('keydown', event => {
            if ((event.key === 'Enter' || event.key === ' ') && event.target.closest?.('.title-card-watch-button')) {
                onActivate(event);
            }
        });

        addCardButtons(document);
        repaintAll();
        // Cards added later (Load More, filters, My List...) and the banner changing title
        new MutationObserver(mutations => {
            if (mutations.some(m => m.addedNodes.length)) addCardButtons(document);
            if (mutations.some(m => m.type === 'attributes')) repaintAll();
        }).observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['data-tmdb-id'] });

        fetch('/api/tmdb_watched')
            .then(r => r.json())
            .then(data => { (data.watched || []).forEach(key => watched.add(key)); repaintAll(); })
            .catch(() => { /* buttons keep the unwatched look */ });
    });
})();
