// Home page sideways rows (.scroll-row): left/right arrows, and loading more titles
// automatically when the row is scrolled near its end.
//
// Auto-load reuses the row's hidden Load More button: clicking it runs the existing
// loader (loadMoreMovies, loadMoreSeries, loadMoreTrending). The loader disables the
// button while fetching and hides it (display: none) once the server has nothing more,
// so the button doubles as the "loading" and "finished" flag.

(function initHomeRows() {
    const NEAR_END = 1.5;       // start loading when less than 1.5 row-widths remain
    const RETRY_DELAY = 3000;   // ms to wait before retrying after a load that added nothing

    const ARROW_ICON = {
        prev: '<svg width="28" height="28" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M15.41 7.41L14 6l-6 6 6 6 1.41-1.41L10.83 12z" fill="currentColor"/></svg>',
        next: '<svg width="28" height="28" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M10 6L8.59 7.41 13.17 12l-4.58 4.59L10 18l6-6z" fill="currentColor"/></svg>'
    };

    function makeArrow(dir) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = `row-arrow row-arrow-${dir}`;
        btn.setAttribute('aria-label', dir === 'prev' ? 'Scroll left' : 'Scroll right');
        btn.innerHTML = ARROW_ICON[dir];
        return btn;
    }

    function setupRow(row) {
        const wrapper = row.parentElement;
        const loadMore = wrapper.querySelector('.load-more-button');
        const prev = makeArrow('prev');
        const next = makeArrow('next');
        wrapper.append(prev, next);

        let lastAttempt = 0;
        let cardsAtAttempt = -1;

        function canLoadMore() {
            return loadMore && loadMore.style.display !== 'none' && !loadMore.disabled;
        }

        function update() {
            const maxScroll = row.scrollWidth - row.clientWidth;
            prev.hidden = row.scrollLeft <= 4;
            // Keep the right arrow while more titles can still be fetched
            next.hidden = row.scrollLeft >= maxScroll - 4 && !canLoadMore();

            const remaining = row.scrollWidth - (row.scrollLeft + row.clientWidth);
            if (remaining < row.clientWidth * NEAR_END && canLoadMore()) {
                const cards = row.children.length;
                const now = Date.now();
                // If the last attempt added no cards (network error), wait before retrying
                if (cards === cardsAtAttempt && now - lastAttempt < RETRY_DELAY) return;
                lastAttempt = now;
                cardsAtAttempt = cards;
                loadMore.click();
            }
        }

        prev.addEventListener('click', () => row.scrollBy({ left: -row.clientWidth * 0.85, behavior: 'smooth' }));
        next.addEventListener('click', () => row.scrollBy({ left: row.clientWidth * 0.85, behavior: 'smooth' }));
        row.addEventListener('scroll', update, { passive: true });
        window.addEventListener('resize', update);
        // New cards (auto-load, Continue Watching removals) change the row's length
        new MutationObserver(update).observe(row, { childList: true });
        // The loader re-enables or hides its button when a fetch ends
        if (loadMore) {
            new MutationObserver(update).observe(loadMore, { attributes: true, attributeFilter: ['disabled', 'style'] });
        }
        update();
    }

    function init() {
        document.querySelectorAll('.slider-container.scroll-row').forEach(setupRow);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
