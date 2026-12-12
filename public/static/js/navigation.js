// Navigation functionality

// Mobile menu toggle
function toggleMobileMenu() {
    const mobileMenu = document.getElementById('mobileNavMenu');
    const menuToggle = document.getElementById('mobileMenuToggle');
    
    if (mobileMenu) {
        mobileMenu.classList.toggle('active');
        
        // Update icon
        const isActive = mobileMenu.classList.contains('active');
        menuToggle.innerHTML = isActive 
            ? '<svg width="24" height="24" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z" fill="currentColor"/></svg>'
            : '<svg width="24" height="24" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M3 18h18v-2H3v2zm0-5h18v-2H3v2zm0-7v2h18V6H3z" fill="currentColor"/></svg>';
    }
}

// Close mobile menu when clicking outside
document.addEventListener('click', function(event) {
    const mobileMenu = document.getElementById('mobileNavMenu');
    const menuToggle = document.getElementById('mobileMenuToggle');
    
    if (mobileMenu && menuToggle) {
        if (!mobileMenu.contains(event.target) && !menuToggle.contains(event.target)) {
            if (mobileMenu.classList.contains('active')) {
                toggleMobileMenu();
            }
        }
    }
});

// Close mobile menu on scroll
let lastScrollTop = 0;
window.addEventListener('scroll', function() {
    const mobileMenu = document.getElementById('mobileNavMenu');
    if (mobileMenu && mobileMenu.classList.contains('active')) {
        const scrollTop = window.pageYOffset || document.documentElement.scrollTop;
        if (Math.abs(scrollTop - lastScrollTop) > 50) {
            toggleMobileMenu();
        }
        lastScrollTop = scrollTop;
    }
}, { passive: true });

let currentFilter = 'all'; // Track current filter state
let currentGenreFilter = 'all'; // Track current genre filter
let currentPage = 1; // Track current page for pagination
let currentGenre = null; // Track current genre name
let currentType = null; // Track current type (movie/series)

// Genre dropdown toggle
function selectGenre(genre, displayText) {
    // Update the trigger button text (if it exists)
    const genreLabel = document.getElementById('genreListLabel');
    if (genreLabel) {
        genreLabel.textContent = displayText;
    }
    
    // Fallback for old ID if it exists
    const oldLabel = document.getElementById('currentGenreText');
    if (oldLabel) {
        oldLabel.textContent = displayText;
    }
    
    // Update active state
    const allGenreItems = document.querySelectorAll('.genre-item');
    allGenreItems.forEach(item => item.classList.remove('active'));
    event.target.classList.add('active');
    
    // Apply the filter
    filterByGenre(genre);
}

function filterByType(type) {
    currentFilter = type;
    
    // Reset genre filter when changing type filter
    currentGenreFilter = 'all';
    updateActiveGenreChip('all');
    removeGenreFilterIndicator();

    // Update active state on nav links
    updateActiveNavLink(type);
    
    // Get all content rows
    const allRows = document.querySelectorAll('.content-row');
    
    if (type === 'all') {
        stopFilteredScroll();
        // Remove filtered container if it exists
        const filteredContainer = document.querySelector('.filtered-content-row');
        if (filteredContainer) {
            filteredContainer.remove();
        }
        
        // Show all content normally
        allRows.forEach(row => {
            row.style.display = 'block';
            row.classList.remove('filtered-view');
            // Undo the renaming done by showNewPopular()
            const title = row.querySelector('.row-title');
            if (title && title.dataset.originalTitle) {
                title.textContent = title.dataset.originalTitle;
            }
            const cards = row.querySelectorAll('.title-card');
            cards.forEach(card => {
                card.style.display = '';
            });
        });
        
        // Remove filter indicator
        removeFilterIndicator();
        
        // Scroll to top of content
        const firstRow = document.querySelector('.content-row');
        if (firstRow) {
            firstRow.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
    } else if (type === 'movie' || type === 'tv') {
        // Fetch from database
        fetchFilteredContent(type);
    }
}

function filterByGenre(genre) {
    currentGenreFilter = genre;
    currentGenre = genre;
    currentPage = 1; // Reset page when changing genre
    
    updateActiveGenreChip(genre);
    
    if (genre === 'all') {
        // Reset to showing all content
        filterByType('all');
        removeGenreFilterIndicator();
        return;
    }
    
    // Fetch content by genre from both movies and series
    fetchGenreFilteredContent(genre, currentPage);
}

function updateActiveNavLink(type) {
    // Remove active class from all nav links
    const allNavLinks = document.querySelectorAll('.nav-link');
    allNavLinks.forEach(link => {
        link.classList.remove('active');
    });
    
    // Add active class to current filter
    if (type === 'all') {
        const homeLinks = document.querySelectorAll('.nav-link[onclick*="filterByType(\'all\')"]');
        homeLinks.forEach(link => link.classList.add('active'));
    } else if (type === 'movie') {
        const movieLinks = document.querySelectorAll('.nav-link[onclick*="filterByType(\'movie\')"]');
        movieLinks.forEach(link => link.classList.add('active'));
    } else if (type === 'tv') {
        const tvLinks = document.querySelectorAll('.nav-link[onclick*="filterByType(\'tv\')"]');
        tvLinks.forEach(link => link.classList.add('active'));
    }
}

function showNewPopular() {
    // Clear any Movies/TV/genre filter first, so all rows are back
    filterByType('all');
    removeGenreFilterIndicator();

    // Show all content and highlight as "New & Popular"
    const allSections = document.querySelectorAll('.content-row');
    allSections.forEach(section => {
        const title = section.querySelector('.row-title');
        if (!title) return;
        // Keep the original title so filterByType('all') can restore it
        if (!title.dataset.originalTitle) {
            title.dataset.originalTitle = title.textContent;
        }
        if (title.dataset.originalTitle.includes('Movies')) {
            title.textContent = 'New & Popular Movies';
        } else if (title.dataset.originalTitle.includes('TV')) {
            title.textContent = 'New & Popular TV Shows';
        }
    });

    // filterByType('all') highlighted Home; move the highlight to New & Popular
    document.querySelectorAll('.nav-link').forEach(link => {
        link.classList.toggle('active', (link.getAttribute('onclick') || '').includes('showNewPopular'));
    });

    // Scroll to top of content
    const firstRow = document.querySelector('.content-row');
    if (firstRow) {
        firstRow.scrollIntoView({ behavior: 'smooth' });
    }
}

// Insert filter results and status strips below the genre tabs, in the order
// tabs -> status strips (filter, genre, loading, errors) -> results. Falls back to
// right after the hero on pages without the tab bar.
function insertBelowFilters(element) {
    const anchor = document.getElementById('genreFilterBar') || document.querySelector('.hero-banner');
    if (!anchor) {
        const mainContent = document.querySelector('.main-content');
        if (mainContent) mainContent.insertBefore(element, mainContent.firstChild);
        return;
    }
    // Status strips stack in the order they were added; results go after all of them
    let after = anchor;
    while (after.nextElementSibling && after.nextElementSibling.classList.contains('filter-indicator')) {
        after = after.nextElementSibling;
    }
    after.parentNode.insertBefore(element, after.nextSibling);
}

function addFilterIndicator(filterType) {
    // Remove existing indicator if present
    removeFilterIndicator();
    
    // Create filter indicator
    const indicator = document.createElement('div');
    indicator.id = 'filter-indicator';
    indicator.className = 'filter-indicator';
    indicator.innerHTML = `
        <div class="filter-indicator-content">
            <span class="filter-indicator-text">Showing: ${filterType}</span>
            <button class="filter-indicator-close" onclick="filterByType('all')">
                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                    <path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z" fill="currentColor"/>
                </svg>
            </button>
        </div>
    `;
    
    insertBelowFilters(indicator);
}

function removeFilterIndicator() {
    const existingIndicator = document.getElementById('filter-indicator');
    if (existingIndicator) {
        existingIndicator.remove();
    }
}

function updateActiveGenreChip(genre) {
    // Genre tab bar under the hero (index.html)
    document.querySelectorAll('.genre-tab').forEach(tab => {
        tab.classList.toggle('active', tab.dataset.genre === genre);
    });

    const allItems = document.querySelectorAll('.genre-item');
    allItems.forEach(item => {
        item.classList.remove('active');
    });
    
    // Find and activate the matching item
    allItems.forEach(item => {
        const itemText = item.textContent.trim().replace('✓ ', '');
        if ((genre === 'all' && itemText === 'All Genres') || itemText === genre) {
            item.classList.add('active');
        }
    });
    
    // Update dropdown trigger text
    const triggerText = document.getElementById('currentGenreText');
    if (triggerText) {
        if (genre === 'all') {
            triggerText.textContent = 'Genres';
        } else {
            triggerText.textContent = genre;
        }
    }
}

function addGenreFilterIndicator(genre) {
    removeGenreFilterIndicator();
    
    const indicator = document.createElement('div');
    indicator.id = 'genre-filter-indicator';
    indicator.className = 'filter-indicator';
    indicator.innerHTML = `
        <div class="filter-indicator-content">
            <span class="filter-indicator-text">Genre: ${genre}</span>
            <button class="filter-indicator-close" onclick="filterByGenre('all')">
                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                    <path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z" fill="currentColor"/>
                </svg>
            </button>
        </div>
    `;
    
    insertBelowFilters(indicator);
}

function removeGenreFilterIndicator() {
    const indicator = document.getElementById('genre-filter-indicator');
    if (indicator) {
        indicator.remove();
    }
}

// ---------- Movies / TV Shows / genre grid: scrolling near the bottom loads the next page (same as the anime page) ----------
const FILTER_SCROLL_MARGIN = 600; // the next page starts loading when the bottom of the grid is this many px below the screen
const filterScroll = {
    loading: false,   // a page is being fetched
    hasMore: false,   // the server has another page for the current filter
    loadNext: null,   // loads the next page of the current filter
    request: 0,       // a newer filter click wins over a slow older answer
    observed: null    // the marker the observer is watching
};

// Status line and invisible marker under the grid; reaching the marker loads the next page
function filteredScrollFooterHtml() {
    return `
                <p class="filtered-scroll-status" id="filtered-scroll-status" aria-live="polite"></p>
                <div class="filtered-scroll-sentinel" id="filtered-scroll-sentinel" aria-hidden="true"></div>`;
}

function setFilteredScrollStatus(text) {
    const status = document.getElementById('filtered-scroll-status');
    if (status) status.textContent = text;
}

function filteredGridNearBottom() {
    const sentinel = document.getElementById('filtered-scroll-sentinel');
    return Boolean(sentinel && sentinel.offsetParent !== null)
        && sentinel.getBoundingClientRect().top < window.innerHeight + FILTER_SCROLL_MARGIN;
}

function loadNextFilteredPage() {
    if (filterScroll.loading || !filterScroll.hasMore || !filterScroll.loadNext) return;
    filterScroll.loadNext();
}

const filteredScrollObserver = 'IntersectionObserver' in window
    ? new IntersectionObserver(entries => {
        if (entries[entries.length - 1].isIntersecting) loadNextFilteredPage();
    }, { rootMargin: `0px 0px ${FILTER_SCROLL_MARGIN}px 0px` })
    : null;

function watchFilteredScroll() {
    const sentinel = document.getElementById('filtered-scroll-sentinel');
    if (!filteredScrollObserver || !sentinel || sentinel === filterScroll.observed) return;
    if (filterScroll.observed) filteredScrollObserver.unobserve(filterScroll.observed);
    filteredScrollObserver.observe(sentinel);
    filterScroll.observed = sentinel;
}

// Stops scroll loading and drops any answer still on its way (back to Home, New & Popular)
function stopFilteredScroll() {
    filterScroll.request += 1;
    filterScroll.loading = false;
    filterScroll.hasMore = false;
    filterScroll.loadNext = null;
}

// Starts a request; returns its id
function beginFilteredRequest() {
    filterScroll.request += 1;
    filterScroll.loading = true;
    filterScroll.hasMore = false;
    return filterScroll.request;
}

// Ends a request: a short page can leave the bottom on screen, which fires no new scroll event, so keep filling it
function endFilteredRequest(requestId, failed) {
    if (requestId !== filterScroll.request) return;
    filterScroll.loading = false;
    if (!failed && filteredGridNearBottom()) loadNextFilteredPage();
}

// A page that could not be added: scrolling back to the bottom retries it
function failFilteredAppend(loadNext) {
    setFilteredScrollStatus("Couldn't load more. Scroll down to try again.");
    filterScroll.hasMore = true;
    filterScroll.loadNext = loadNext;
}

// Fetch filtered content from database (Movies / TV Shows tabs).
// append=true adds the next page below the current cards (scroll loading).
async function fetchFilteredContent(type, page = 1, append = false) {
    const targetType = type === 'movie' ? 'movie' : 'series';
    const filterLabel = type === 'movie' ? 'Movies' : 'TV Shows';
    
    currentType = targetType;
    currentGenre = null;
    
    const requestId = beginFilteredRequest();
    let failed = false;
    if (append) {
        setFilteredScrollStatus('Loading more…');
    } else {
        showLoadingIndicator(`Loading ${filterLabel}...`);
    }
    
    try {
        // Make API call to get filtered data
        const response = await fetch(`/api/filter?type=${targetType}&page=${page}`);
        
        if (!response.ok) {
            throw new Error(`HTTP error! status: ${response.status}`);
        }
        
        const data = await response.json();
        if (requestId !== filterScroll.request) return;
        
        // Create or get filtered view container
        let filteredContainer = document.querySelector('.filtered-content-row');
        
        if (!filteredContainer) {
            // Create new filtered container
            filteredContainer = document.createElement('section');
            filteredContainer.className = 'content-row filtered-content-row';
            filteredContainer.innerHTML = `
                <div class="row-header">
                    <h2 class="row-title" id="filtered-row-title"></h2>
                </div>
                <div class="row-slider">
                    <div class="slider-container home-grid filtered-grid" id="filtered-slider"></div>
                </div>${filteredScrollFooterHtml()}
            `;
            
            insertBelowFilters(filteredContainer);
        }
        
        // Hide all original rows
        const allRows = document.querySelectorAll('.content-row');
        allRows.forEach(row => {
            if (!row.classList.contains('filtered-content-row')) {
                row.style.display = 'none';
            }
        });
        
        // Show filtered container
        filteredContainer.style.display = 'block';
        
        // Populate filtered slider (cleared first unless appending)
        const filteredSlider = document.getElementById('filtered-slider');
        if (filteredSlider) {
            if (!append) {
                filteredSlider.innerHTML = '';
            }
            
            // Create cards from API data
            data.items.forEach(item => {
                const card = createTitleCard(item);
                filteredSlider.appendChild(card);
            });
        }
        const shown = filteredSlider ? filteredSlider.children.length : data.items.length;
        currentPage = page;
        
        // Update title
        const titleElement = document.getElementById('filtered-row-title');
        if (titleElement) {
            titleElement.textContent = `${filterLabel} (${shown} of ${data.total})`;
        }
        
        // Next page loads when the bottom of the grid comes near the screen
        filterScroll.hasMore = Boolean(data.has_more) && data.items.length > 0;
        filterScroll.loadNext = loadMoreFilteredContent;
        setFilteredScrollStatus(shown ? '' : `No ${filterLabel.toLowerCase()} found.`);
        watchFilteredScroll();
        
        // Remove loading indicator
        removeLoadingIndicator();
        
        // Add filter indicator
        addFilterIndicator(`${filterLabel} - Showing ${shown} of ${data.total} total`);
        
        // Scroll to filtered section (only if not appending)
        if (!append) {
            setTimeout(() => {
                (document.getElementById('genreFilterBar') || filteredContainer).scrollIntoView({ behavior: 'smooth', block: 'start' });
            }, 100);
        }
        
    } catch (error) {
        if (requestId !== filterScroll.request) return;
        console.error('Error fetching filtered content:', error);
        failed = true;
        removeLoadingIndicator();
        if (append) {
            failFilteredAppend(loadMoreFilteredContent);
        } else {
            showErrorMessage(`Failed to load ${filterLabel}. Please try again.`);
        }
    } finally {
        endFilteredRequest(requestId, failed);
    }
}

// Load the next page for the current Movies / TV Shows tab
function loadMoreFilteredContent() {
    if (currentFilter !== 'movie' && currentFilter !== 'tv') return;
    fetchFilteredContent(currentFilter, currentPage + 1, true);
}

// Fetch genre-filtered content from database
async function fetchGenreFilteredContent(genre, page = 1, append = false) {
    currentGenre = genre;
    
    const requestId = beginFilteredRequest();
    let failed = false;
    if (append) {
        setFilteredScrollStatus('Loading more…');
    } else {
        showLoadingIndicator(`Loading ${genre} content...`);
    }
    
    try {
        // Fetch both movies and series with this genre
        const movieResponse = await fetch(`/api/filter?type=movie&genre=${encodeURIComponent(genre)}&page=${page}`);
        const seriesResponse = await fetch(`/api/filter?type=series&genre=${encodeURIComponent(genre)}&page=${page}`);
        
        if (!movieResponse.ok || !seriesResponse.ok) {
            throw new Error('Failed to fetch genre content');
        }
        
        const movieData = await movieResponse.json();
        const seriesData = await seriesResponse.json();
        if (requestId !== filterScroll.request) return;
        
        // Combine and sort by popularity (if available)
        const allItems = [...movieData.items, ...seriesData.items];
        const totalCount = movieData.total + seriesData.total;
        const hasMore = movieData.has_more || seriesData.has_more;
        
        // Create or get filtered view container
        let filteredContainer = document.querySelector('.filtered-content-row');
        
        if (!filteredContainer || !append) {
            // Remove existing container if not appending
            if (filteredContainer && !append) {
                filteredContainer.remove();
            }
            
            // Create new filtered container
            filteredContainer = document.createElement('section');
            filteredContainer.className = 'content-row filtered-content-row';
            filteredContainer.innerHTML = `
                <div class="row-header">
                    <h2 class="row-title" id="filtered-row-title"></h2>
                </div>
                <div class="row-slider">
                    <div class="slider-container home-grid filtered-grid" id="filtered-slider"></div>
                </div>${filteredScrollFooterHtml()}
            `;
            
            insertBelowFilters(filteredContainer);
        }
        
        // Hide all original rows
        const allRows = document.querySelectorAll('.content-row');
        allRows.forEach(row => {
            if (!row.classList.contains('filtered-content-row')) {
                row.style.display = 'none';
            }
        });
        
        // Show filtered container
        filteredContainer.style.display = 'block';
        
        // Update title
        const titleElement = document.getElementById('filtered-row-title');
        if (titleElement) {
            const currentCount = append ? 
                document.querySelectorAll('#filtered-slider .title-card').length + allItems.length : 
                allItems.length;
            titleElement.textContent = `${genre} (${currentCount} of ${totalCount})`;
        }
        
        // Get or clear filtered slider
        const filteredSlider = document.getElementById('filtered-slider');
        if (filteredSlider) {
            if (!append) {
                filteredSlider.innerHTML = '';
            }
            
            // Create cards from API data
            allItems.forEach(item => {
                const card = createTitleCard(item);
                filteredSlider.appendChild(card);
            });
        }
        currentPage = page;
        
        // Next page loads when the bottom of the grid comes near the screen
        const shown = filteredSlider ? filteredSlider.children.length : allItems.length;
        filterScroll.hasMore = Boolean(hasMore) && allItems.length > 0;
        filterScroll.loadNext = loadMoreGenreContent;
        setFilteredScrollStatus(shown ? '' : `Nothing found for ${genre}.`);
        watchFilteredScroll();
        
        // Remove loading indicator
        removeLoadingIndicator();
        
        // Add genre filter indicator
        addGenreFilterIndicator(genre);
        
        // Scroll to filtered section (only if not appending)
        if (!append) {
            setTimeout(() => {
                (document.getElementById('genreFilterBar') || filteredContainer).scrollIntoView({ behavior: 'smooth', block: 'start' });
            }, 100);
        }
        
    } catch (error) {
        if (requestId !== filterScroll.request) return;
        console.error('Error fetching genre content:', error);
        failed = true;
        removeLoadingIndicator();
        if (append) {
            failFilteredAppend(loadMoreGenreContent);
        } else {
            showErrorMessage(`Failed to load ${genre} content. Please try again.`);
        }
    } finally {
        endFilteredRequest(requestId, failed);
    }
}

// Load more content for current genre
function loadMoreGenreContent() {
    if (!currentGenre || currentGenre === 'all') return;
    fetchGenreFilteredContent(currentGenre, currentPage + 1, true);
}

// Create title card from item data
function createTitleCard(item) {
    const card = document.createElement('div');
    card.className = 'title-card';
    card.dataset.title = item.title;
    card.dataset.type = item.type;
    card.dataset.id = item.imdb_id || item.id;
    card.dataset.tmdbId = item.tmdb_id || '';
    card.dataset.genres = item.genres ? item.genres.join(',') : '';
    
    const posterUrl = item.poster_url || '';
    const posterHTML = posterUrl 
        ? `<img src="${posterUrl}" alt="${item.title}" loading="lazy">`
        : `<div class="placeholder-image"><span>${item.title.charAt(0)}</span></div>`;
    
    card.innerHTML = `
        <div class="title-card-image">
            ${posterHTML}
        </div>
        <div class="title-card-metadata">
            <div class="metadata-top">
                <div class="title-card-play-button">
                    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                        <path d="M8 5v14l11-7z" fill="currentColor"/>
                    </svg>
                </div>
                <div class="title-card-add-button">
                    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                        <path d="M19 13h-6v6h-2v-6H5v-2h6V5h2v6h6v2z" fill="currentColor"/>
                    </svg>
                </div>
                <div class="title-card-like-button">
                    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                        <path d="M1 21h4V9H1v12zm22-11c0-1.1-.9-2-2-2h-6.31l.95-4.57.03-.32c0-.41-.17-.79-.44-1.06L14.17 1 7.59 7.59C7.22 7.95 7 8.45 7 9v10c0 1.1.9 2 2 2h9c.83 0 1.54-.5 1.84-1.22l3.02-7.05c.09-.23.14-.47.14-.73v-2z" fill="currentColor"/>
                    </svg>
                </div>
                <div class="title-card-expand-button">
                    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                        <path d="M16.59 8.59L12 13.17 7.41 8.59 6 10l6 6 6-6z" fill="currentColor"/>
                    </svg>
                </div>
            </div>
            <div class="metadata-bottom">
                <div class="title-card-title">${item.title}</div>
                <div class="title-card-genres">
                    <span class="genre-tag">${item.quality || (item.type === 'series' ? 'Series' : 'HD')}</span>
                </div>
            </div>
        </div>
    `;
    
    return card;
}

// Show loading indicator
function showLoadingIndicator(message) {
    removeLoadingIndicator();
    
    const indicator = document.createElement('div');
    indicator.id = 'loading-indicator';
    indicator.className = 'filter-indicator loading';
    indicator.innerHTML = `
        <div class="filter-indicator-content">
            <span class="filter-indicator-text">${message}</span>
			</div>
			`;
    insertBelowFilters(indicator);
}

// Remove loading indicator
function removeLoadingIndicator() {
    const indicator = document.getElementById('loading-indicator');
    if (indicator) {
        indicator.remove();
    }
}

// Show error message
function showErrorMessage(message) {
    const indicator = document.createElement('div');
    indicator.className = 'filter-indicator error';
    indicator.innerHTML = `
        <div class="filter-indicator-content">
            <span class="filter-indicator-text">${message}</span>
            <button class="filter-indicator-close" onclick="this.parentElement.parentElement.remove()">
                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                    <path d="M19 6.41L17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z" fill="currentColor"/>
                </svg>
            </button>
        </div>
    `;
    
    insertBelowFilters(indicator);
    
    // Auto-remove after 5 seconds
    setTimeout(() => {
        if (indicator.parentNode) {
            indicator.remove();
        }
    }, 5000);
}
