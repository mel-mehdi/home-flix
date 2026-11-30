// Netflix-style Myflix functionality
const homeflixApp = {
    // Play title (movie or series)
    playTitle: function(type, id) {
        if (!id) {
            console.error('No ID provided for playTitle');
            return;
        }
        
        if (type === 'series') {
            // For TV series, go to series details page to see seasons and episodes
            window.location.href = `/series/${id}`;
        } else if (type === 'movie') {
            // For movies, go to movie details page (same as series)
            window.location.href = `/movie/${id}`;
        } else {
            console.error('Unknown type:', type);
        }
    },

    // Toggle My List
    toggleMyList: async function(type, id, tmdbId, title, button) {
        if (!id || !tmdbId) {
            console.error('Missing required parameters for toggleMyList');
            return;
        }

        try {
            // Check current state
            const isAdded = button.dataset.added === 'true';
            
            // Make API call to add/remove from list
            const response = await fetch('/api/my-list', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                },
                body: JSON.stringify({
                    action: isAdded ? 'remove' : 'add',
                    type: type,
                    id: id,
                    tmdb_id: tmdbId,
                    title: title
                })
            });

            if (!response.ok) {
                throw new Error('Failed to update My List');
            }

            const data = await response.json();
            
            // Update button state based on action performed
            if (data.success) {
                // Keep the hero banner's cached My List in sync (hero-banner.js, home page only)
                if (typeof heroMyListIds !== 'undefined' && heroMyListIds) {
                    isAdded ? heroMyListIds.delete(id) : heroMyListIds.add(id);
                }
                if (!isAdded) {
                    // Added to list
                    button.innerHTML = `
                        <svg width="24" height="24" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                            <path d="M9 16.2L4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4L9 16.2z" fill="currentColor"/>
                        </svg>
                    `;
                    button.dataset.added = 'true';
                    button.title = 'Remove from My List';
                    this.showNotification(`Added "${title}" to My List`, 'success');
                } else {
                    // Removed from list
                    button.innerHTML = `
                        <svg width="24" height="24" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                            <path d="M19 13h-6v6h-2v-6H5v-2h6V5h2v6h6v2z" fill="currentColor"/>
                        </svg>
                    `;
                    button.dataset.added = 'false';
                    button.title = 'Add to My List';
                    this.showNotification(`Removed "${title}" from My List`, 'info');
                }
            }
        } catch (error) {
            console.error('Error toggling My List:', error);
            // Fallback to simple toggle for now
            const isAdded = button.dataset.added === 'true';
            
            if (isAdded) {
                button.innerHTML = `
                    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                        <path d="M19 13h-6v6h-2v-6H5v-2h6V5h2v6h6v2z" fill="currentColor"/>
                    </svg>
                `;
                button.dataset.added = 'false';
                button.title = 'Add to My List';
            } else {
                button.innerHTML = `
                    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                        <path d="M9 16.2L4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4L9 16.2z" fill="currentColor"/>
                    </svg>
                `;
                button.dataset.added = 'true';
                button.title = 'Remove from My List';
            }
        }
    },

    // Toggle Like
    toggleLike: async function(type, id, title, button) {
        if (!id) {
            console.error('Missing required parameters for toggleLike');
            return;
        }

        // For now, just toggle locally without backend (like feature is visual only)
        const isLiked = button.dataset.liked === 'true';
        
        if (isLiked) {
            // Unlike
            button.innerHTML = `
                <svg width="24" height="24" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                    <path d="M1 21h4V9H1v12zm22-11c0-1.1-.9-2-2-2h-6.31l.95-4.57.03-.32c0-.41-.17-.79-.44-1.06L14.17 1 7.59 7.59C7.22 7.95 7 8.45 7 9v10c0 1.1.9 2 2 2h9c.83 0 1.54-.5 1.84-1.22l3.02-7.05c.09-.23.14-.47.14-.73v-2z" fill="currentColor" stroke="currentColor" stroke-width="1"/>
                </svg>
            `;
            button.dataset.liked = 'false';
            button.title = 'Rate';
            this.showNotification(`Removed rating for "${title}"`, 'info');
        } else {
            // Like
            button.innerHTML = `
                <svg width="24" height="24" viewBox="0 0 24 24" fill="currentColor" xmlns="http://www.w3.org/2000/svg">
                    <path d="M1 21h4V9H1v12zm22-11c0-1.1-.9-2-2-2h-6.31l.95-4.57.03-.32c0-.41-.17-.79-.44-1.06L14.17 1 7.59 7.59C7.22 7.95 7 8.45 7 9v10c0 1.1.9 2 2 2h9c.83 0 1.54-.5 1.84-1.22l3.02-7.05c.09-.23.14-.47.14-.73v-2z"/>
                </svg>
            `;
            button.dataset.liked = 'true';
            button.title = 'Rated';
            this.showNotification(`You rated "${title}"`, 'success');
        }
    },

    // Show notification
    showNotification: function(message, type = 'info') {
        // Remove existing notifications
        const existing = document.querySelector('.homeflix-notification');
        if (existing) {
            existing.remove();
        }

        // Create notification element
        const notification = document.createElement('div');
        notification.className = `homeflix-notification homeflix-notification-${type}`;
        notification.textContent = message;
        
        // Add styles
        notification.style.cssText = `
            position: fixed;
            top: 80px;
            right: 20px;
            background: rgba(0, 0, 0, 0.95);
            color: white;
            padding: 16px 24px;
            border-radius: 4px;
            box-shadow: 0 4px 12px rgba(0, 0, 0, 0.5);
            z-index: 10000;
            font-size: 14px;
            font-weight: 500;
            animation: slideIn 0.3s ease-out;
            border-left: 4px solid ${type === 'success' ? '#46d369' : type === 'error' ? '#e50914' : '#fff'};
        `;

        // Add animation styles if not already present
        if (!document.getElementById('notification-styles')) {
            const style = document.createElement('style');
            style.id = 'notification-styles';
            style.textContent = `
                @keyframes slideIn {
                    from {
                        transform: translateX(400px);
                        opacity: 0;
                    }
                    to {
                        transform: translateX(0);
                        opacity: 1;
                    }
                }
                @keyframes slideOut {
                    from {
                        transform: translateX(0);
                        opacity: 1;
                    }
                    to {
                        transform: translateX(400px);
                        opacity: 0;
                    }
                }
            `;
            document.head.appendChild(style);
        }

        document.body.appendChild(notification);

        // Auto remove after 3 seconds
        setTimeout(() => {
            notification.style.animation = 'slideOut 0.3s ease-in';
            setTimeout(() => {
                notification.remove();
            }, 300);
        }, 3000);
    }
};

// Initialize on page load
document.addEventListener('DOMContentLoaded', function() {
  
});

// Drag to scroll: hold the left mouse button on any sideways-scrolling row and move.
// Works on rows added later (delegated). Touch and pen keep their native swipe.
(function enableDragScroll() {
    const DRAG_THRESHOLD = 6; // px moved before a press counts as a drag, so clicks still work

    function findScrollableRow(el) {
        while (el && el !== document.body) {
            if (el.scrollWidth > el.clientWidth + 1) {
                const overflowX = getComputedStyle(el).overflowX;
                if (overflowX === 'auto' || overflowX === 'scroll') return el;
            }
            el = el.parentElement;
        }
        return null;
    }

    let row = null, startX = 0, startScroll = 0, dragging = false, pointerId = null;
    let savedSnap = '', savedBehavior = '';

    document.addEventListener('pointerdown', function(e) {
        if (e.pointerType !== 'mouse' || e.button !== 0) return;
        if (e.target.closest('input, textarea, select, [contenteditable="true"]')) return;
        row = findScrollableRow(e.target);
        if (!row) return;
        startX = e.clientX;
        startScroll = row.scrollLeft;
        pointerId = e.pointerId;
        dragging = false;
    });

    document.addEventListener('pointermove', function(e) {
        if (!row || e.pointerId !== pointerId) return;
        const dx = e.clientX - startX;
        if (!dragging) {
            if (Math.abs(dx) < DRAG_THRESHOLD) return;
            dragging = true;
            // Snap and smooth scrolling fight a live drag; turn them off until release
            savedSnap = row.style.scrollSnapType;
            savedBehavior = row.style.scrollBehavior;
            row.style.scrollSnapType = 'none';
            row.style.scrollBehavior = 'auto';
            row.style.cursor = 'grabbing';
            document.body.style.userSelect = 'none';
        }
        row.scrollLeft = startScroll - dx;
        e.preventDefault();
    });

    function endDrag() {
        if (!row) return;
        if (dragging) {
            const r = row;
            r.style.cursor = '';
            document.body.style.userSelect = '';
            // Restore snapping on the next frame so the row settles on the nearest card
            requestAnimationFrame(() => {
                r.style.scrollSnapType = savedSnap;
                r.style.scrollBehavior = savedBehavior;
            });
            // Swallow the click that follows a drag so a card is not opened by accident
            const swallow = (ev) => { ev.stopPropagation(); ev.preventDefault(); };
            window.addEventListener('click', swallow, { capture: true, once: true });
            // If no click follows (released outside the window), stop waiting for one
            setTimeout(() => window.removeEventListener('click', swallow, { capture: true }), 50);
            dragging = false;
        }
        row = null;
        pointerId = null;
    }

    document.addEventListener('pointerup', endDrag);
    document.addEventListener('pointercancel', endDrag);
    window.addEventListener('blur', endDrag);

    // Stop the browser's native image/link drag from hijacking the gesture
    document.addEventListener('dragstart', function(e) {
        if (findScrollableRow(e.target)) e.preventDefault();
    });
})();
