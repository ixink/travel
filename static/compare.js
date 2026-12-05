(() => {
    const toolbar = document.querySelector('[data-stay-compare]');
    if (!toolbar) return;

    const current = new URLSearchParams(window.location.search);
    const selected = new Set();
    const status = document.createElement('span');
    status.setAttribute('role', 'status');
    const open = document.createElement('a');
    open.className = 'btn btn-primary';
    open.hidden = true;
    open.textContent = toolbar.dataset.openLabel;
    toolbar.classList.add('stay-compare-toolbar');
    toolbar.append(open, status);

    for (const card of document.querySelectorAll('.stay-card[data-room]')) {
        const body = card.querySelector('.stay-body');
        const title = card.querySelector('h3')?.textContent?.trim();
        if (!body || !title) continue;
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn btn-outline-primary btn-sm stay-compare-toggle';
        button.textContent = toolbar.dataset.compareLabel;
        button.setAttribute('aria-label', `${toolbar.dataset.compareLabel} ${title}`);
        button.setAttribute('aria-pressed', 'false');
        button.addEventListener('click', () => {
            if (selected.has(card.dataset.room)) selected.delete(card.dataset.room);
            else if (selected.size < 3) selected.add(card.dataset.room);
            else {
                status.textContent = toolbar.dataset.limitLabel;
                return;
            }
            button.setAttribute('aria-pressed', String(selected.has(card.dataset.room)));
            status.textContent = selected.size ? `${toolbar.dataset.selectedLabel} ${selected.size}/3` : '';
            open.hidden = selected.size < 2;
            if (!open.hidden) {
                const url = new URL(toolbar.dataset.url, window.location.origin);
                for (const id of selected) url.searchParams.append('room', id);
                for (const key of ['checkin', 'checkout', 'guests']) {
                    if (current.has(key)) url.searchParams.set(key, current.get(key));
                }
                open.href = url;
            }
        });
        body.append(button);
    }
})();
