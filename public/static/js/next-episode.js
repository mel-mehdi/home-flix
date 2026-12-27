// "Next episode" line on the details pages (_details_extras.html) and in the More Info popup.
// data-date, data-label and data-airs-at hold what the server knows (TMDB or AniList);
// data-lookup is the address that adds the exact time from TVmaze, or a date when there was none.

function startNextEpisode(line) {
    const { date, label, airsAt, lookup } = line.dataset;
    const DAY = 86400000;

    function show(when, withTime) {
        const options = { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' };
        // A time is shown on the viewer's clock; a day alone must not move with their time zone
        const text = withTime
            ? when.toLocaleDateString('en-GB', options) + ' at ' + when.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })
            : when.toLocaleDateString('en-GB', { ...options, timeZone: 'UTC' });
        line.querySelector('.next-episode-when').textContent = (label ? label + ' · ' : '') + text;
        line.hidden = false;
    }

    if (airsAt) show(new Date(airsAt), true);
    else if (date) show(new Date(date), false);
    if (!lookup) return;
    fetch(lookup).then(response => (response.ok ? response.json() : {})).then(({ episode }) => {
        if (!episode) return;
        // More than a day apart: probably not the same episode, so keep the date already shown
        if (date && Math.abs(Date.parse(episode.date) - Date.parse(date)) > DAY) return;
        if (episode.airs_at) {
            if (Date.parse(episode.airs_at) < Date.now()) return;
            show(new Date(episode.airs_at), true);
        } else if (!date) {
            show(new Date(episode.date), false);
        } else {
            return;
        }
        const credit = line.querySelector('.next-episode-credit');
        credit.href = episode.url || 'https://www.tvmaze.com/';
        credit.hidden = false;
    }).catch(() => {});  // extra information only: the page works without it
}

// The same line built in the browser, for the popup
function createNextEpisodeLine(known, lookup) {
    const line = document.createElement('p');
    line.className = 'next-episode';
    line.hidden = true;
    line.innerHTML = '<strong>Next episode</strong> <span class="next-episode-when"></span> ' +
        '<a class="next-episode-credit" target="_blank" rel="noopener noreferrer" hidden>TVmaze</a>';
    Object.assign(line.dataset, { date: known?.date || '', label: known?.label || '',
                                  airsAt: known?.airs_at || '', lookup: lookup || '' });
    startNextEpisode(line);
    return line;
}
