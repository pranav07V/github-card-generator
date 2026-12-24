'use strict';

const REQUEST_TIMEOUT_MS = 150000;
const PREVIEW_TIMEOUT_MS = 60000;
const $ = (id) => document.getElementById(id);

const form = $('card-form');
const input = $('username');
const button = $('generate-btn');
const errorMsg = $('error-msg');
const frame = $('card-frame');
const statusMsg = $('status');
const copyBtn = $('copy-btn');

let busy = false;
let hasCard = false;
let cardUrl = '';
let shown = {}; // what the card on screen was made from
let copyTimer;

form.addEventListener('submit', (event) => {
    event.preventDefault();
    generateCard();
});

document.querySelectorAll('[data-example]').forEach((example) => {
    example.addEventListener('click', () => {
        if (busy) return;
        input.value = example.dataset.example;
        generateCard();
    });
});

input.addEventListener('input', () => { clearError(); updateStatus(); });
form.addEventListener('change', updateStatus);
copyBtn.addEventListener('click', copyLink);
window.addEventListener('resize', fitFrame);

restoreCard();

/** After a refresh, show the card named in the address again. */
function restoreCard() {
    const address = new URLSearchParams(window.location.search);
    const username = address.get('user');
    if (!username) return;
    const themes = [...form.elements.theme];
    (themes.find((option) => option.value === address.get('theme')) ?? themes[0]).checked = true;
    input.value = username;
    // Opens the saved card, so nothing is generated and Gemini is not asked.
    makeCard(async (name, theme) => ({ username: name, card_url: `/card/${encodeURIComponent(name)}?theme=${theme}` }));
}

function generateCard() {
    return makeCard(requestCard);
}

/** getCard(username, theme) resolves to { username, card_url }. */
async function makeCard(getCard) {
    if (busy) return;
    clearError();

    const username = input.value.trim();
    if (!username) {
        showError('Enter a GitHub username.');
        input.focus();
        return;
    }

    const theme = form.elements.theme.value;
    setBusy(true);
    try {
        const data = await getCard(username, theme);
        await showCard(data);
        shown = { username: data.username, typed: username, theme };
        window.history.replaceState(null, '', `?${new URLSearchParams({ user: data.username, theme })}`);
    } catch (error) {
        showError(error.message);
        statusMsg.textContent = '';
    } finally {
        setBusy(false);
        updateStatus();
    }
}

/** Say whose card is on screen, and when it no longer matches the form or a request failed. */
function updateStatus() {
    if (busy || !hasCard) return;
    const outdated = !errorMsg.hidden || input.value.trim() !== shown.typed || form.elements.theme.value !== shown.theme;
    const theme = form.querySelector(`[name="theme"][value="${shown.theme}"]`).parentElement.textContent.trim();
    const text = outdated
        ? `Still showing ${shown.username} with the ${theme} theme. Press Generate card to update it.`
        : `Card ready for ${shown.username}.`;
    frame.classList.toggle('outdated', outdated);
    if (statusMsg.textContent !== text) statusMsg.textContent = text; // don't make screen readers repeat it
}

async function requestCard(username, theme) {
    let response;
    try {
        response = await fetch('/generate', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ username, theme }),
            signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
        });
    } catch (error) {
        throw new Error(error.name === 'TimeoutError'
            ? 'This is taking too long. Try again.'
            : "Couldn't reach the server. Check your connection and try again.");
    }

    // A proxy error page is HTML, so the body may not be JSON.
    const data = await response.json().catch(() => null);
    if (!response.ok) {
        // Validation errors arrive as a list; only show messages written for people.
        const detail = data && typeof data.detail === 'string' ? data.detail : '';
        throw new Error(detail || (response.status === 422
            ? "That username or theme isn't valid."
            : 'The server had a problem. Try again in a moment.'));
    }
    if (!data || !data.card_url) throw new Error('The server had a problem. Try again in a moment.');
    return data;
}

async function showCard({ card_url: path, username }) {
    const url = new URL(path, window.location.origin);

    // A regenerated card keeps its URL, so force the preview to reload it.
    const previewUrl = new URL(url);
    previewUrl.searchParams.set('v', Date.now());
    await loadPreview(previewUrl.href);
    if (!previewIsReady(previewUrl.href) || !cardElement()) {
        hasCard = false;
        // The server's own page says why, for example that there is no such user.
        const problem = previewIsReady(previewUrl.href) && frame.contentDocument.querySelector('.problem')?.textContent;
        throw new Error(problem || "The card couldn't be loaded. Try again.");
    }

    // In the preview, show the card itself without the backdrop its own page has.
    const body = frame.contentDocument.body;
    body.style.padding = '0';
    body.style.background = 'transparent';

    cardUrl = url.href;
    hasCard = true;
    frame.title = `Dev card for ${username}`;
    $('open-link').href = cardUrl;
    $('download-link').href = cardUrl;
    $('download-link').download = `${username}-dev-card.html`;
    resetCopyButton();
}

/**
 * Resolves once the card can be shown. The load event also waits for the profile photo,
 * which can take very long on networks that block it, so don't rely on that alone.
 */
async function loadPreview(href) {
    let finished = false;
    frame.addEventListener('load', () => { finished = true; }, { once: true });
    frame.contentWindow.location.replace(href); // unlike frame.src, adds no step for the Back button
    const giveUpAt = Date.now() + PREVIEW_TIMEOUT_MS;
    while (!finished && !previewIsReady(href) && Date.now() < giveUpAt) {
        await new Promise((resolve) => setTimeout(resolve, 50));
    }
}

/** True when this exact card, not the previous one, has been read in full. */
function previewIsReady(href) {
    try {
        const page = frame.contentDocument;
        return page?.URL === href && page.readyState !== 'loading';
    } catch {
        return false; // the browser showed its own error page
    }
}

function cardElement() {
    try {
        return frame.contentDocument?.querySelector('.dev-card') ?? null;
    } catch {
        return null; // the browser showed its own error page
    }
}

/** Size the preview to the card so it never scrolls or gets cut off. */
function fitFrame() {
    const card = frame.hidden ? null : cardElement();
    if (!card) return;
    frame.style.height = `${Math.ceil(card.getBoundingClientRect().height)}px`;
}

function setBusy(value) {
    busy = value;
    // aria-disabled keeps keyboard focus on the button, unlike disabled.
    button.setAttribute('aria-disabled', String(value));
    button.textContent = value ? 'Generating…' : 'Generate card';
    $('stage').setAttribute('aria-busy', String(value));
    if (value) statusMsg.textContent = 'Reading the profile and building the card…';

    $('loading').hidden = !value;
    $('empty').hidden = value || hasCard;
    frame.hidden = value || !hasCard;
    $('actions').hidden = value || !hasCard;
    fitFrame();

    if (value && window.matchMedia('(max-width: 860px)').matches) {
        const smooth = !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        $('stage').scrollIntoView({ behavior: smooth ? 'smooth' : 'auto', block: 'start' });
    }
}

async function copyLink() {
    try {
        if (navigator.clipboard && window.isSecureContext) {
            await navigator.clipboard.writeText(cardUrl);
        } else {
            copyWithSelection(cardUrl);
        }
        copyBtn.textContent = 'Copied';
        statusMsg.textContent = 'Link copied.';
    } catch {
        statusMsg.textContent = `Couldn't copy automatically. The link is ${cardUrl}`;
        return;
    }
    clearTimeout(copyTimer);
    copyTimer = setTimeout(resetCopyButton, 2000);
}

/** Clipboard fallback for plain-http pages. */
function copyWithSelection(text) {
    const area = document.createElement('textarea');
    area.value = text;
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    const copied = document.execCommand('copy');
    area.remove();
    copyBtn.focus();
    if (!copied) throw new Error('copy failed');
}

function resetCopyButton() {
    clearTimeout(copyTimer);
    copyBtn.textContent = 'Copy link';
}

function showError(message) {
    errorMsg.textContent = message;
    errorMsg.hidden = false;
    input.setAttribute('aria-invalid', 'true');
    errorMsg.scrollIntoView({ block: 'nearest' });
}

function clearError() {
    errorMsg.hidden = true;
    errorMsg.textContent = '';
    input.removeAttribute('aria-invalid');
}
