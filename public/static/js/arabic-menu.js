// Arabic subtitles button and menu on the watch page.
// The source's own page (anipub_player.html) finds, times and draws the subtitles. It hands
// this page a small controller in a 'homeflix:subtitles' event; the menu only shows its state
// and passes choices back. Sources that send no controller never show the button.
window.ArabicMenu = (() => {
    const button = document.getElementById('arabicButton');
    const menu = document.getElementById('arabicMenu');
    let controller = null;

    function element(tag, props = {}, ...children) {
        const el = Object.assign(document.createElement(tag), props);
        el.append(...children);
        return el;
    }

    function option(label, active, onclick, disabled) {
        const el = element('button', { type: 'button', className: 'menu-option', disabled: !!disabled, onclick });
        el.innerHTML = '<svg class="menu-check" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 16.17 4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z" fill="currentColor"/></svg>';
        el.append(element('span', { textContent: label }));
        el.classList.toggle('active', active);
        el.setAttribute('aria-pressed', String(active));
        el.dataset.key = label;
        return el;
    }

    function choices(title, items) {
        const group = element('div', { className: 'arabic-choices' });
        for (const item of items) {
            if (item.value !== undefined) {
                group.append(element('output', { textContent: item.value }));
                continue;
            }
            const el = element('button', { type: 'button', textContent: item.text, onclick: item.onclick });
            el.setAttribute('aria-label', item.label);
            if (item.active !== undefined) el.setAttribute('aria-pressed', String(item.active));
            el.dataset.key = item.label;
            group.append(el);
        }
        return element('div', { className: 'arabic-row' }, element('span', { textContent: title }), group);
    }

    const STATE_TEXT = { loading: ' – loading…', none: ' – not found' };

    function render() {
        if (!controller || menu.hidden) return;
        const s = controller.state;
        const focused = menu.contains(document.activeElement) ? document.activeElement.dataset.key : null;
        const rows = [element('h3', { textContent: 'Arabic subtitles' }),
                      option('Off', !s.source && !s.searching, () => controller.choose(null))];
        for (const v of s.versions) {
            rows.push(option(v.label + (STATE_TEXT[v.state] || ''), v.source === s.source,
                             () => controller.choose(v.source), v.state === 'none' || v.state === 'loading'));
        }
        if (s.searching) {
            rows.push(element('p', { className: 'menu-note', textContent: 'Looking for Arabic subtitles…' }));
        } else if (!s.versions.some(v => v.state !== 'none')) {
            rows.push(element('p', { className: 'menu-note', textContent: 'No Arabic subtitles found for this episode.' }));
        }
        if (s.source) {
            const offset = s.offset ? `${s.offset > 0 ? '+' : ''}${s.offset.toFixed(1)}s` : '0s';
            rows.push(
                choices('Timing', [
                    { text: '−', label: 'Show earlier by half a second', onclick: () => controller.set({ offset: s.offset - 0.5 }) },
                    { value: offset },
                    { text: '+', label: 'Show later by half a second', onclick: () => controller.set({ offset: s.offset + 0.5 }) },
                ]),
                choices('Position', [['raised', 'Raised'], ['bottom', 'Bottom'], ['top', 'Top']].map(([id, text]) => (
                    { text, label: `Position: ${text}`, active: s.position === id, onclick: () => controller.set({ position: id }) }))),
                choices('Size', [['s', 'S'], ['m', 'M'], ['l', 'L']].map(([id, text]) => (
                    { text, label: `Size: ${text}`, active: s.size === id, onclick: () => controller.set({ size: id }) }))),
                element('p', { className: 'menu-note',
                               textContent: "To hide the English lines, turn them off with CC in the player's own controls." }));
        }
        menu.replaceChildren(...rows);
        // Redrawn after each choice: keep keyboard focus on the same button
        if (focused) [...menu.querySelectorAll('button')].find(b => b.dataset.key === focused)?.focus();
    }

    function open() {
        if (!controller) return;
        menu.hidden = false;
        button.setAttribute('aria-expanded', 'true');
        render();
    }

    function close() {
        if (menu.hidden) return;
        const hadFocus = menu.contains(document.activeElement);
        menu.hidden = true;
        button.setAttribute('aria-expanded', 'false');
        if (hadFocus) button.focus();
    }

    function reset() {
        close();
        controller = null;
        button.hidden = true;
    }

    button.addEventListener('click', () => (menu.hidden ? open() : close()));
    document.addEventListener('mousedown', (e) => {
        if (!menu.contains(e.target) && !button.contains(e.target)) close();
    });
    window.addEventListener('blur', close);  // a click into the video

    window.addEventListener('homeflix:subtitles', (e) => {
        controller = e.detail;
        button.hidden = false;
        render();
    });

    return { reset, close, isOpen: () => !menu.hidden };
})();
