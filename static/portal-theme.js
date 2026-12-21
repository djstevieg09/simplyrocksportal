/* Customer portal theme application, Themes tab, and seasonal overlays. */
(function () {
    const TOKEN_MAP = {
        bg_main: '--bg-main',
        bg_surface: '--bg-surface',
        bg_card: '--bg-card',
        bg_muted: '--bg-muted',
        border_color: '--border-color',
        border_strong: '--border-strong',
        accent: '--accent',
        accent_2: '--accent-2',
        accent_bright: '--accent-bright',
        accent_text: '--accent-text',
        accent_soft: '--accent-soft',
        badge_accent: '--badge-accent',
        highlight: '--highlight',
        link: '--link',
        text: '--text',
        text_muted: '--text-muted',
        text_dim: '--text-dim',
        text_soft: '--text-soft',
        text_secondary: '--text-secondary',
        nav_active_bg: '--nav-active-bg',
        input_bg: '--input-bg'
    };

    let currentTheme = window.PORTAL_THEME || null;

    function applyPalette(palette) {
        if (!palette) return;
        const root = document.documentElement;
        Object.keys(TOKEN_MAP).forEach((key) => {
            if (palette[key]) root.style.setProperty(TOKEN_MAP[key], palette[key]);
        });
        const meta = document.querySelector('meta[name="theme-color"]');
        if (meta && palette.bg_surface) meta.setAttribute('content', palette.bg_surface);
    }

    function setCrests(theme) {
        const show = !!(theme && theme.show_crest && theme.crest_url && theme.theme_mode === 'team');
        document.body.classList.toggle('club-theme-active', show);
        const watermark = document.getElementById('club-crest-watermark');
        if (watermark) {
            watermark.style.backgroundImage = show ? `url("${theme.crest_url}")` : 'none';
        }
        document.querySelectorAll('.club-crest-badge').forEach((img) => {
            if (show) {
                img.src = theme.crest_url;
                img.alt = theme.theme_name || 'Club crest';
                img.style.display = '';
            } else {
                img.removeAttribute('src');
                img.style.display = 'none';
            }
        });
    }

    function particleChar(season) {
        return ({
            christmas: '❄',
            new_year: '✦',
            valentine: '❀',
            st_patrick: '♣',
            easter_spring: '✿',
            summer: '•',
            halloween: '˄',
            bonfire: '✦'
        })[season] || '•';
    }

    function renderOverlay(theme) {
        const root = document.getElementById('season-overlay-root');
        if (!root) return;
        root.innerHTML = '';
        const season = theme && theme.overlay_active;
        if (!season || !['team', 'default', 'light'].includes(theme.theme_mode)) return;

        const glow = document.createElement('div');
        glow.className = 'season-glow';
        glow.style.background = ({
            christmas: 'radial-gradient(circle at 50% 0%, rgba(232,197,71,0.35), transparent 55%)',
            new_year: 'radial-gradient(circle at 50% 10%, rgba(230,201,138,0.4), transparent 50%)',
            valentine: 'radial-gradient(circle at 80% 10%, rgba(244,182,200,0.35), transparent 50%)',
            st_patrick: 'radial-gradient(circle at 20% 0%, rgba(232,197,71,0.28), transparent 50%)',
            easter_spring: 'radial-gradient(circle at 50% 0%, rgba(246,214,232,0.3), transparent 55%)',
            summer: 'radial-gradient(circle at 80% 0%, rgba(240,193,74,0.32), transparent 50%)',
            halloween: 'radial-gradient(circle at 50% 100%, rgba(240,138,36,0.28), transparent 55%)',
            bonfire: 'radial-gradient(circle at 50% 100%, rgba(240,138,36,0.35), transparent 55%)'
        })[season] || 'none';
        root.appendChild(glow);

        if (season === 'halloween') {
            const edge = document.createElement('div');
            edge.className = 'season-edge';
            root.appendChild(edge);
        }

        const reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        const count = reduce ? 8 : 16;
        for (let i = 0; i < count; i += 1) {
            const flake = document.createElement('span');
            flake.className = 'season-particle';
            flake.textContent = particleChar(season);
            flake.style.left = `${(i * 17 + 8) % 100}%`;
            flake.style.fontSize = `${10 + (i % 5) * 2}px`;
            flake.style.animationDuration = `${9 + (i % 6)}s`;
            flake.style.animationDelay = `${(i % 7) * 0.4}s`;
            if (season === 'bonfire' || season === 'new_year') {
                flake.style.animationName = 'season-rise';
            } else if (season === 'summer' || season === 'valentine') {
                flake.style.animationName = 'season-twinkle';
                flake.style.top = `${12 + (i * 11) % 70}%`;
            }
            root.appendChild(flake);
        }
    }

    function updateThemeChrome(theme) {
        const label = (theme && theme.theme_name) ? theme.theme_name : 'Default';
        document.querySelectorAll('[data-theme-label]').forEach((el) => {
            el.textContent = label;
        });
        document.querySelectorAll('[data-theme-swatch]').forEach((el) => {
            const color = (theme && theme.palette && (theme.palette.accent || theme.palette.bg_surface)) || '#2563eb';
            el.style.background = color;
        });
    }

    function applyTheme(theme) {
        currentTheme = theme || currentTheme;
        if (!currentTheme) return;
        applyPalette(currentTheme.palette || currentTheme.default_palette);
        const mode = currentTheme.theme_mode || 'default';
        document.documentElement.setAttribute('data-theme', mode);
        document.documentElement.style.colorScheme = mode === 'light' ? 'light' : 'dark';
        setCrests(currentTheme);
        renderOverlay(currentTheme);
        updateThemeChrome(currentTheme);
        renderThemesTab(currentTheme);
        renderAccountThemeCard(currentTheme);
        renderSportThemeSwitcher(currentTheme);
        if (currentTheme.prompt) showThemePrompt(currentTheme);
    }

    async function saveTheme(body) {
        const resp = await fetch('/account/theme', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
        });
        const data = await resp.json();
        if (data && data.success !== false && data.palette) applyTheme(data);
        return data;
    }

    function showThemePrompt(theme) {
        const overlay = document.getElementById('theme-prompt-overlay');
        const list = document.getElementById('theme-prompt-options');
        if (!overlay || !list) return;
        const options = (theme.options || []).filter((opt) => opt.theme_mode === 'default' || opt.theme_team_id);
        list.innerHTML = options.map((opt) => {
            const swatch = (opt.palette && (opt.palette.bg_surface || opt.palette.accent)) || '#2563eb';
            const crest = opt.crest_url
                ? `<img src="${opt.crest_url}" alt="" style="width:24px;height:24px;object-fit:contain;" onerror="this.style.display='none'">`
                : `<span class="theme-swatch" style="background:${swatch};"></span>`;
            return `<button type="button" class="theme-choice" data-prompt-mode="${opt.theme_mode}" data-prompt-team="${opt.theme_team_id || ''}">
                ${crest}
                <span class="theme-swatch" style="background:${swatch};"></span>
                <span><span class="name">${opt.team_name}</span></span>
            </button>`;
        }).join('');
        overlay.classList.add('open');
        list.querySelectorAll('button').forEach((btn) => {
            btn.addEventListener('click', async () => {
                const mode = btn.getAttribute('data-prompt-mode');
                const teamId = btn.getAttribute('data-prompt-team');
                overlay.classList.remove('open');
                if (mode === 'default') await saveTheme({ theme_mode: 'default' });
                else await saveTheme({ theme_mode: 'team', theme_team_id: Number(teamId) });
            });
        });
    }

    function choiceButton(opts) {
        const active = opts.active ? ' active' : '';
        const crest = opts.crest
            ? `<img src="${opts.crest}" alt="" onerror="this.style.display='none'">`
            : `<span class="theme-swatch" style="background:${opts.swatch};"></span>`;
        return `<button type="button" class="theme-choice${active}" data-theme-action="${opts.action}" data-theme-id="${opts.id || ''}" data-theme-name="${opts.name || ''}">
            ${crest}
            <span class="theme-swatch" style="background:${opts.swatch};"></span>
            <span><div class="name">${opts.title}</div><div class="meta">${opts.meta || ''}</div></span>
        </button>`;
    }

    function renderThemesTab(theme) {
        const root = document.getElementById('themes-tab-root');
        if (!root || !theme) return;
        const palette = theme.palette || {};
        const followed = theme.followed_teams || [];
        const catalog = theme.club_catalog || [];
        const seasons = theme.seasonal_catalog || [];
        const overlayMode = theme.overlay_inherited ? 'inherit' : (theme.overlay_mode || 'off');

        const followedHtml = followed.length
            ? followed.map((team) => choiceButton({
                action: 'team',
                id: team.team_id,
                name: team.team_name,
                title: team.team_name,
                meta: 'Followed team',
                crest: team.crest_url,
                swatch: (team.palette && team.palette.bg_surface) || '#2563eb',
                active: theme.theme_mode === 'team' && Number(theme.theme_team_id) === Number(team.team_id)
            })).join('')
            : '<p class="meta">Follow a team on the Sport tab to auto-apply its colours.</p>';

        const catalogHtml = catalog.map((team) => choiceButton({
            action: 'team',
            id: team.team_id || '',
            name: team.team_name,
            title: team.team_name,
            meta: team.league,
            crest: team.crest_url,
            swatch: (team.palette && team.palette.bg_surface) || '#2563eb',
            active: theme.theme_mode === 'team' && (
                (team.team_id && Number(theme.theme_team_id) === Number(team.team_id))
                || theme.theme_name === team.team_name
            )
        })).join('');

        const seasonHtml = seasons.map((season) => choiceButton({
            action: 'seasonal',
            id: season.id,
            name: season.name,
            title: season.name,
            meta: season.standalone_label,
            swatch: (season.palette && season.palette.accent) || '#e8c547',
            active: theme.theme_mode === 'seasonal' && theme.theme_seasonal_id === season.id
        })).join('');

        const manualSeasons = seasons.map((season) =>
            `<button type="button" data-overlay-season="${season.id}" class="${theme.overlay_season === season.id && overlayMode === 'manual' ? 'active' : ''}">${season.name}</button>`
        ).join('');

        root.innerHTML = `
            <div class="card">
                <h2>Portal Theme</h2>
                <p>Pick Default Dark, Light, a football club, or a seasonal look. Club themes keep their colours and crest.</p>
                <div class="theme-grid">
                    ${choiceButton({
                        action: 'default',
                        title: 'Default Dark',
                        meta: 'Dark slate',
                        swatch: '#2563eb',
                        active: theme.theme_mode === 'default'
                    })}
                    ${choiceButton({
                        action: 'light',
                        title: 'Light',
                        meta: 'Clean light mode',
                        swatch: '#1d4ed8',
                        active: theme.theme_mode === 'light'
                    })}
                </div>
            </div>
            <div class="card">
                <h2>Followed teams</h2>
                <div class="theme-grid">${followedHtml}</div>
            </div>
            <div class="card">
                <h2>Football Team themes</h2>
                <p>Choose any club look, including teams you are not following.</p>
                <div class="theme-grid">${catalogHtml}</div>
            </div>
            <div class="card">
                <h2>Seasonal themes</h2>
                <p>Use a seasonal look on its own when you do not want a club theme.</p>
                <div class="theme-grid">${seasonHtml}</div>
            </div>
            <div class="card">
                <h2>Seasonal overlay</h2>
                <p>Layer a seasonal flourish on Default, Light, or a football team theme. Your choice overrides the site-wide admin overlay.</p>
                <div class="overlay-mode-row">
                    <button type="button" data-overlay-mode="inherit" class="${overlayMode === 'inherit' ? 'active' : ''}">Site default</button>
                    <button type="button" data-overlay-mode="off" class="${overlayMode === 'off' ? 'active' : ''}">Off</button>
                    <button type="button" data-overlay-mode="auto" class="${overlayMode === 'auto' ? 'active' : ''}">Auto (UK dates)</button>
                    <button type="button" data-overlay-mode="manual" class="${overlayMode === 'manual' ? 'active' : ''}">Manual season</button>
                </div>
                <div class="season-row" id="manual-season-row" style="${overlayMode === 'manual' ? '' : 'display:none;'}">${manualSeasons}</div>
                <p class="meta">${theme.overlay_available ? (theme.overlay_name ? 'Overlay now: ' + theme.overlay_name + (theme.overlay_inherited ? ' (site default)' : '') : 'No overlay is active.') : 'Standalone seasonal themes already include their own look.'}</p>
                <button type="button" class="home-btn" id="reset-theme-default">Reset to Default</button>
            </div>`;

        root.querySelectorAll('[data-theme-action]').forEach((btn) => {
            btn.addEventListener('click', async () => {
                const action = btn.getAttribute('data-theme-action');
                if (action === 'default') await saveTheme({ theme_mode: 'default' });
                if (action === 'light') await saveTheme({ theme_mode: 'light' });
                if (action === 'team') {
                    const id = btn.getAttribute('data-theme-id');
                    const name = btn.getAttribute('data-theme-name');
                    await saveTheme({ theme_mode: 'team', theme_team_id: id ? Number(id) : null, theme_team_name: name });
                }
                if (action === 'seasonal') {
                    await saveTheme({ theme_mode: 'seasonal', theme_seasonal_id: btn.getAttribute('data-theme-id') });
                }
            });
        });
        root.querySelectorAll('[data-overlay-mode]').forEach((btn) => {
            btn.addEventListener('click', async () => {
                const mode = btn.getAttribute('data-overlay-mode');
                await saveTheme({ overlay_mode: mode, overlay_season: theme.overlay_season });
            });
        });
        root.querySelectorAll('[data-overlay-season]').forEach((btn) => {
            btn.addEventListener('click', async () => {
                await saveTheme({ overlay_mode: 'manual', overlay_season: btn.getAttribute('data-overlay-season') });
            });
        });
        const reset = document.getElementById('reset-theme-default');
        if (reset) reset.addEventListener('click', () => saveTheme({ theme_mode: 'default', overlay_mode: 'off' }));
        void palette;
    }

    function renderAccountThemeCard(theme) {
        const root = document.getElementById('account-theme-card');
        if (!root || !theme) return;
        root.innerHTML = `
            <h2>Appearance / Portal Theme</h2>
            <p>Current look: <b data-theme-label>${theme.theme_name || 'Default'}</b></p>
            <div style="display:flex; gap:8px; flex-wrap:wrap;">
                <button type="button" class="home-btn primary" onclick="goDash('themes')">Open Themes</button>
                <button type="button" class="home-btn" id="account-reset-theme">Reset to Default</button>
            </div>`;
        const reset = document.getElementById('account-reset-theme');
        if (reset) reset.addEventListener('click', () => saveTheme({ theme_mode: 'default', overlay_mode: 'off' }));
    }

    function renderSportThemeSwitcher(theme) {
        const root = document.getElementById('sport-theme-switcher');
        if (!root || !theme) return;
        const followed = theme.followed_teams || [];
        const buttons = followed.map((team) =>
            `<button type="button" class="theme-choice${theme.theme_mode === 'team' && Number(theme.theme_team_id) === Number(team.team_id) ? ' active' : ''}" data-sport-team="${team.team_id}">
                ${team.crest_url ? `<img src="${team.crest_url}" alt="">` : ''}
                <span class="name">${team.team_name}</span>
            </button>`
        ).join('');
        root.innerHTML = `
            <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:8px;">
                <div>
                    <div class="home-label" style="margin:0;">Portal theme</div>
                    <div style="font-size:13px;"><span class="theme-swatch" data-theme-swatch></span> <b data-theme-label>${theme.theme_name || 'Default'}</b></div>
                </div>
                <button type="button" class="home-btn" onclick="goDash('themes')">Themes</button>
            </div>
            <div class="theme-grid">${buttons}
                <button type="button" class="theme-choice${theme.theme_mode === 'default' ? ' active' : ''}" data-sport-default="1">Default</button>
                <button type="button" class="theme-choice${theme.theme_mode === 'light' ? ' active' : ''}" data-sport-light="1">Light</button>
            </div>`;
        root.querySelectorAll('[data-sport-team]').forEach((btn) => {
            btn.addEventListener('click', () => saveTheme({ theme_mode: 'team', theme_team_id: Number(btn.getAttribute('data-sport-team')) }));
        });
        const def = root.querySelector('[data-sport-default]');
        if (def) def.addEventListener('click', () => saveTheme({ theme_mode: 'default' }));
        const light = root.querySelector('[data-sport-light]');
        if (light) light.addEventListener('click', () => saveTheme({ theme_mode: 'light' }));
        updateThemeChrome(theme);
    }

    window.applyPortalTheme = applyTheme;
    window.handleSportThemeResponse = function (data) {
        if (data && data.theme) applyTheme(data.theme);
    };
    window.openThemePrompt = showThemePrompt;

    window.toggleServiceStatusNote = function () {
        const banner = document.getElementById('service-status-banner');
        if (banner) banner.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    };

    async function refreshMatchdayBanner() {
        const root = document.getElementById('matchday-banner-root');
        if (!root) return;
        try {
            const resp = await fetch('/sports/matchday');
            const data = await resp.json();
            const matches = (data && data.matches) || [];
            if (!matches.length) {
                if (!root.querySelector('#matchday-banner')) root.innerHTML = '';
                return;
            }
            const esc = (value) => String(value == null ? '' : value).replace(/[&<>"]/g, (ch) => ({
                '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'
            }[ch]));
            const primary = matches[0];
            const extras = matches.slice(1).map((item) =>
                `<div>${esc(item.home)} vs ${esc(item.away)} · ${esc(item.time)} · ${esc(item.channel || 'TBC')}</div>`
            ).join('');
            const watchUrl = esc(primary.watch_url || '/ios_player');
            root.innerHTML = `
                <div class="matchday-banner" id="matchday-banner">
                    <div class="matchday-kicker">Matchday</div>
                    <div class="matchday-fixture">${esc(primary.home)} vs ${esc(primary.away)}</div>
                    <div class="matchday-meta">Kick-off ${esc(primary.time)} UK${primary.competition ? ' · ' + esc(primary.competition) : ''} · 📺 ${esc(primary.channel || 'Channel TBC')}</div>
                    ${extras ? `<div class="matchday-more">${extras}</div>` : ''}
                    <div class="matchday-actions">
                        <a class="matchday-watch" href="${watchUrl}">Watch Live</a>
                        <a class="matchday-watch secondary" href="${watchUrl}">Open in TV Player</a>
                    </div>
                </div>`;
        } catch (e) {}
    }

    document.addEventListener('DOMContentLoaded', () => {
        if (currentTheme) applyTheme(currentTheme);
        fetch('/account/theme').then((r) => r.json()).then((data) => {
            if (data && data.palette) applyTheme(data);
        }).catch(() => {});
        refreshMatchdayBanner();
        fetch('/service_status').then((r) => r.json()).then((data) => {
            if (!data || !data.status) return;
            const pill = document.getElementById('service-status-pill');
            const label = document.getElementById('service-status-label');
            if (pill) {
                pill.className = 'service-status-pill status-' + data.status;
                pill.title = data.note || data.label;
            }
            if (label) label.textContent = data.label;
        }).catch(() => {});
    });
})();
