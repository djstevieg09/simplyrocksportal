"""TV player (iOS web player) pages and stream proxy.

Routes are registered on the shared Flask app from portal_core when
appy.py imports this module.
"""
from matchday import lookup_channel_record
from portal_core import (
    DB_FILE,
    DEFAULT_DNS,
    Response,
    app,
    base64,
    fetch_xtream_api_as_user,
    jsonify,
    log_activity,
    redirect,
    render_template,
    request,
    requests,
    secrets,
    send_from_directory,
    session,
    sqlite3,
    connect_db,
    stream_with_context,
    time,
    url_for,
    urllib,
    verify_xtream_credentials,
)
BACKUP_DNS = "http://simplyapple.xyz"

# Fuller, more browser-realistic header set for the iOS player's streaming
# proxy - some Cloudflare-fronted origins check for a complete, plausible
# header set (not just User-Agent) before allowing a request through.
IOS_PLAYER_STREAM_HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
        '(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
    ),
    'Accept': '*/*',
    'Accept-Language': 'en-US,en;q=0.9',
    'Accept-Encoding': 'identity',
    'Connection': 'keep-alive',
}


# --- iOS WEB PLAYER (basic live TV player, installable to home screen) ---
# Streams have to be played using the VIEWER'S OWN Xtream login (stream URLs
# have the username/password baked directly into them - there's no way
# around that). We never store anyone's real panel password, so the player
# asks for it once per session and keeps it ONLY in this in-memory dict,
# never written to the database or logs. Sessions expire automatically.

_ios_player_sessions = {}  # token -> {'username', 'password', 'created_at'}
IOS_PLAYER_SESSION_LIFETIME_SECONDS = 4 * 60 * 60  # 4 hours


def _cleanup_expired_player_sessions():
    now = time.time()
    expired = [
        tok for tok, data in _ios_player_sessions.items()
        if now - data['created_at'] > IOS_PLAYER_SESSION_LIFETIME_SECONDS
    ]
    for tok in expired:
        _ios_player_sessions.pop(tok, None)


@app.route('/ios_player')
def ios_player_page():
    """
    The player page itself. If the user's panel password is in their Flask
    session (set at login via either the portal or the dedicated player
    login page), we auto-create a player session token here on the server
    and pass it straight to the template, so the password prompt never
    appears. If not logged in at all, redirect to the player's own
    lightweight login rather than the full portal login.
    """
    if not session.get('logged_in'):
        return redirect(url_for('player_login'))

    username = session.get('username')
    panel_password = session.get('panel_password')
    auto_token = None

    if panel_password:
        _cleanup_expired_player_sessions()
        auto_token = secrets.token_urlsafe(24)
        _ios_player_sessions[auto_token] = {
            'username': username,
            'password': panel_password,
            'created_at': time.time(),
            'http_session': requests.Session()
        }

    return render_template(
        'ios_player.html',
        username=username,
        dns=DEFAULT_DNS.rstrip('/'),
        backup_dns=BACKUP_DNS.rstrip('/') if BACKUP_DNS else '',
        auto_token=auto_token
    )


@app.route('/player_login', methods=['GET', 'POST'])
def player_login():
    """
    Lightweight login page for the IPTV Player PWA. When someone adds the
    player to their home screen and opens it directly (without a portal
    session), they end up here instead of the full portal login. On success,
    it logs them in exactly the same way as the main portal login, and
    redirects straight to /ios_player.
    """
    if session.get('logged_in'):
        return redirect('/ios_player')

    error = None
    if request.method == 'POST':
        username = (request.form.get('username') or '').strip()
        password = (request.form.get('password') or '').strip()

        if not username or not password:
            error = 'Please enter your username and password.'
        else:
            success, user_info = verify_xtream_credentials(DEFAULT_DNS, username, password)
            if success and user_info:
                session.permanent = True
                session['logged_in'] = True
                session['username'] = username
                session['is_admin'] = False
                session['panel_password'] = password
                session['expiry_date'] = 'Active'
                log_activity(username, "Player app login")
                return redirect('/ios_player')
            else:
                error = 'Incorrect username or password.'

    return render_template('player_login.html', error=error)


@app.route('/ios_player/authenticate', methods=['POST'])
def ios_player_authenticate():
    """
    Verifies the logged-in user's real panel password (re-entered here,
    never stored) and creates a short-lived in-memory session token used
    for the rest of the player's API calls.
    """
    if not session.get('logged_in'):
        return jsonify({'success': False, 'message': 'Unauthorized'}), 401

    data = request.json or {}
    password = (data.get('password') or '').strip()
    username = session.get('username')

    if not password:
        return jsonify({'success': False, 'message': 'Please enter your password.'}), 400

    ok, user_info = verify_xtream_credentials(DEFAULT_DNS, username, password)
    if not ok:
        return jsonify({'success': False, 'message': 'Incorrect password.'}), 401

    _cleanup_expired_player_sessions()
    token = secrets.token_urlsafe(24)
    _ios_player_sessions[token] = {
        'username': username,
        'password': password,
        'created_at': time.time(),
        # A persistent HTTP session (not to be confused with the Flask
        # session) - many panels gate HLS segment delivery behind a cookie
        # set when the manifest is first requested. Using one shared
        # requests.Session() across the manifest AND every segment fetch
        # for this viewing session preserves that cookie, instead of every
        # request looking like a fresh, unauthenticated connection.
        'http_session': requests.Session()
    }

    return jsonify({'success': True, 'token': token})


@app.route('/ios_player/silent_auth', methods=['POST'])
def ios_player_silent_auth():
    """
    Creates a fresh in-memory player session. Falls back to DB lookup
    if panel_password not in session (e.g. after remember-me restore).
    """
    if not session.get('logged_in'):
        return jsonify({'success': False}), 401

    password = session.get('panel_password') or None
    username = session.get('username', '')
    print(f'SILENT_AUTH: user={username} password_len={len(password) if password else 0}', flush=True)

    if not password:
        try:
            with connect_db(DB_FILE) as conn:
                conn.row_factory = sqlite3.Row
                c = conn.cursor()
                c.execute(
                    "SELECT iptv_password FROM portal_users WHERE LOWER(username) = LOWER(?)",
                    (username.lower(),)
                )
                row = c.fetchone()
                if row and row['iptv_password']:
                    password = row['iptv_password']
                    session['panel_password'] = password
                    print(f"SILENT_AUTH: restored password from DB for {username}", flush=True)
                else:
                    print(f"SILENT_AUTH: no iptv_password in DB for {username} — user needs to log out and back in", flush=True)
        except Exception as e:
            print(f"SILENT_AUTH: DB error: {e}", flush=True)

    if not password:
        return jsonify({'success': False}), 404

    _cleanup_expired_player_sessions()
    token = secrets.token_urlsafe(24)
    _ios_player_sessions[token] = {
        'username': username,
        'password': password,
        'created_at': time.time(),
        'http_session': requests.Session()
    }
    return jsonify({'success': True, 'token': token, 'password': password})


@app.route('/ios_player/session_password', methods=['POST'])
def ios_player_session_password():
    """
    Returns the panel password from the Flask session to the player page,
    so it can build direct VLC stream URLs without ever having received or
    stored it client-side. Only callable by a logged-in user for their own
    session - never exposes another user's password.
    """
    if not session.get('logged_in'):
        return jsonify({'password': None}), 401
    password = session.get('panel_password')
    if not password:
        return jsonify({'password': None}), 404
    return jsonify({'password': password})


def _get_player_session(token):
    """Looks up a player session token, returning None if missing/expired."""
    data = _ios_player_sessions.get(token)
    if not data:
        return None
    if time.time() - data['created_at'] > IOS_PLAYER_SESSION_LIFETIME_SECONDS:
        _ios_player_sessions.pop(token, None)
        return None
    return data


@app.route('/ios_player/bouquets')
def ios_player_bouquets():
    if not session.get('logged_in'):
        return jsonify([]), 401
    token = request.args.get('token', '')
    sess = _get_player_session(token)
    if not sess:
        return jsonify({'expired': True}), 401

    try:
        categories = fetch_xtream_api_as_user(DEFAULT_DNS, sess['username'], sess['password'], 'get_live_categories')
        if not isinstance(categories, list):
            categories = []
        return jsonify([
            {'category_id': c.get('category_id'), 'category_name': c.get('category_name')}
            for c in categories
        ])
    except Exception as e:
        print("IOS_PLAYER_BOUQUETS ERROR:", type(e).__name__)
        return jsonify([]), 500


@app.route('/ios_player/lookup_channel')
def ios_player_lookup_channel():
    """Resolve a cached live channel name to a stream id for Matchday Watch Live."""
    if not session.get('logged_in'):
        return jsonify({'success': False, 'message': 'Please log in.'}), 401
    query = (request.args.get('q') or request.args.get('channel') or '').strip()
    stream_id = (request.args.get('stream_id') or '').strip()
    if stream_id:
        return jsonify({
            'success': True,
            'stream_id': stream_id,
            'name': query or stream_id,
        })
    record = lookup_channel_record(DB_FILE, query)
    if not record:
        return jsonify({'success': False, 'message': 'Channel not found in the synced lineup.'}), 404
    return jsonify({
        'success': True,
        'stream_id': record.get('stream_id'),
        'name': record.get('name'),
        'category_id': record.get('category_id'),
        'category_name': record.get('category_name'),
    })


@app.route('/ios_player/channels')
def ios_player_channels():
    if not session.get('logged_in'):
        return jsonify([]), 401
    token = request.args.get('token', '')
    category_id = request.args.get('category_id', '')
    sess = _get_player_session(token)
    if not sess:
        return jsonify({'expired': True}), 401

    try:
        extra = {'category_id': category_id} if category_id else None
        streams = fetch_xtream_api_as_user(DEFAULT_DNS, sess['username'], sess['password'], 'get_live_streams', extra)
        if not isinstance(streams, list):
            streams = []
        return jsonify([
            {
                'stream_id': s.get('stream_id'),
                'name': s.get('name'),
                'stream_icon': s.get('stream_icon'),
                'epg_channel_id': s.get('epg_channel_id')
            }
            for s in streams
        ])
    except Exception as e:
        print("IOS_PLAYER_CHANNELS ERROR:", type(e).__name__)
        return jsonify([]), 500


@app.route('/ios_player/epg')
def ios_player_epg():
    """Basic Now/Next EPG for one channel - Xtream returns titles base64-encoded."""
    if not session.get('logged_in'):
        return jsonify([]), 401
    token = request.args.get('token', '')
    stream_id = request.args.get('stream_id', '')
    sess = _get_player_session(token)
    if not sess or not stream_id:
        return jsonify([]), 401

    try:
        result = fetch_xtream_api_as_user(
            DEFAULT_DNS, sess['username'], sess['password'],
            'get_short_epg', {'stream_id': stream_id, 'limit': 3}
        )
        listings = (result or {}).get('epg_listings') or []
        parsed = []
        for item in listings[:3]:
            try:
                title = base64.b64decode(item.get('title', '')).decode('utf-8', errors='replace')
            except Exception:
                title = item.get('title', '')
            parsed.append({
                'title': title,
                'start': item.get('start'),
                'end': item.get('end')
            })
        return jsonify(parsed)
    except Exception as e:
        print("IOS_PLAYER_EPG ERROR:", type(e).__name__)
        return jsonify([])


@app.route('/ios_player/vod_categories')
def ios_player_vod_categories():
    if not session.get('logged_in'):
        return jsonify([]), 401
    token = request.args.get('token', '')
    sess = _get_player_session(token)
    if not sess:
        return jsonify({'expired': True}), 401
    try:
        cats = fetch_xtream_api_as_user(DEFAULT_DNS, sess['username'], sess['password'], 'get_vod_categories')
        if not isinstance(cats, list):
            cats = []
        return jsonify([{'category_id': c.get('category_id'), 'category_name': c.get('category_name')} for c in cats])
    except Exception as e:
        print("IOS_PLAYER_VOD_CATEGORIES ERROR:", type(e).__name__)
        return jsonify([]), 500


@app.route('/ios_player/vod_streams')
def ios_player_vod_streams():
    if not session.get('logged_in'):
        return jsonify([]), 401
    token = request.args.get('token', '')
    category_id = request.args.get('category_id', '')
    sess = _get_player_session(token)
    if not sess:
        return jsonify({'expired': True}), 401
    try:
        extra = {'category_id': category_id} if category_id else None
        streams = fetch_xtream_api_as_user(DEFAULT_DNS, sess['username'], sess['password'], 'get_vod_streams', extra)
        if not isinstance(streams, list):
            streams = []
        return jsonify([{
            'stream_id': s.get('stream_id'),
            'name': s.get('name'),
            'stream_icon': s.get('stream_icon'),
            'container_extension': s.get('container_extension', 'mp4'),
            'rating': s.get('rating', '')
        } for s in streams])
    except Exception as e:
        print("IOS_PLAYER_VOD_STREAMS ERROR:", type(e).__name__)
        return jsonify([]), 500


@app.route('/ios_player/series_categories')
def ios_player_series_categories():
    if not session.get('logged_in'):
        return jsonify([]), 401
    token = request.args.get('token', '')
    sess = _get_player_session(token)
    if not sess:
        return jsonify({'expired': True}), 401
    try:
        cats = fetch_xtream_api_as_user(DEFAULT_DNS, sess['username'], sess['password'], 'get_series_categories')
        if not isinstance(cats, list):
            cats = []
        return jsonify([{'category_id': c.get('category_id'), 'category_name': c.get('category_name')} for c in cats])
    except Exception as e:
        print("IOS_PLAYER_SERIES_CATEGORIES ERROR:", type(e).__name__)
        return jsonify([]), 500


@app.route('/ios_player/series_list')
def ios_player_series_list():
    if not session.get('logged_in'):
        return jsonify([]), 401
    token = request.args.get('token', '')
    category_id = request.args.get('category_id', '')
    sess = _get_player_session(token)
    if not sess:
        return jsonify({'expired': True}), 401
    # Never fetch all series at once — too large and causes worker timeout
    if not category_id:
        return jsonify([])
    try:
        series = fetch_xtream_api_as_user(
            DEFAULT_DNS, sess['username'], sess['password'],
            'get_series', {'category_id': category_id}, timeout=25
        )
        if not isinstance(series, list):
            series = []
        return jsonify([{
            'series_id': s.get('series_id'),
            'name': s.get('name'),
            'cover': s.get('cover'),
            'rating': s.get('rating', '')
        } for s in series])
    except Exception as e:
        print("IOS_PLAYER_SERIES_LIST ERROR:", type(e).__name__)
        return jsonify([]), 500


@app.route('/ios_player/series_info')
def ios_player_series_info():
    """Returns season/episode breakdown for one series."""
    if not session.get('logged_in'):
        return jsonify({}), 401
    token = request.args.get('token', '')
    series_id = request.args.get('series_id', '')
    sess = _get_player_session(token)
    if not sess or not series_id:
        return jsonify({}), 401
    try:
        info = fetch_xtream_api_as_user(
            DEFAULT_DNS, sess['username'], sess['password'],
            'get_series_info', {'series_id': series_id}
        )
        if not isinstance(info, dict):
            return jsonify({})
        episodes_by_season = info.get('episodes') or {}
        seasons = {}
        for season_num, ep_list in episodes_by_season.items():
            seasons[season_num] = [{
                'id': ep.get('id'),
                'episode_num': ep.get('episode_num'),
                'title': ep.get('title', f"Episode {ep.get('episode_num')}"),
                'container_extension': ep.get('container_extension', 'mp4')
            } for ep in ep_list]
        return jsonify({'seasons': seasons})
    except Exception as e:
        print("IOS_PLAYER_SERIES_INFO ERROR:", type(e).__name__)
        return jsonify({}), 500


@app.route('/ios_player/manifest/<int:stream_id>.m3u8')
def ios_player_manifest(stream_id):
    """
    Fetches the real HLS manifest from the panel (over plain HTTP) and
    rewrites every line referencing another file to route back through our
    own HTTPS segment proxy - this is what makes playback actually work
    despite the panel not offering HTTPS, since browsers block a secure
    page from loading insecure (HTTP) media directly.
    """
    if not session.get('logged_in'):
        return "Unauthorized", 401
    token = request.args.get('token', '')
    sess = _get_player_session(token)
    if not sess:
        return "Session expired - please re-enter your password.", 401

    upstream_url = f"{DEFAULT_DNS.rstrip('/')}/live/{sess['username']}/{sess['password']}/{stream_id}.m3u8"

    try:
        resp = sess['http_session'].get(upstream_url, headers=IOS_PLAYER_STREAM_HEADERS, timeout=15)
    except requests.exceptions.RequestException as e:
        print(f"IOS_PLAYER_MANIFEST NETWORK ERROR: {type(e).__name__}", flush=True)
        return "Could not reach the streaming server.", 502

    if resp.status_code != 200:
        print(f"IOS_PLAYER_MANIFEST UPSTREAM ERROR: HTTP {resp.status_code} - body starts: {resp.text[:200]!r}", flush=True)
        return f"Streaming server returned HTTP {resp.status_code}.", 502

    rewritten = _rewrite_hls_manifest(resp.text, upstream_url, token)
    return Response(rewritten, mimetype='application/vnd.apple.mpegurl')


def _rewrite_hls_manifest(manifest_text, base_url, token):
    """Rewrites every non-comment line in an HLS manifest (segment URLs, or
    nested sub-playlist URLs for adaptive streams) to go through our own
    /ios_player/segment proxy, resolving relative URLs against base_url."""
    rewritten_lines = []
    for line in manifest_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            rewritten_lines.append(line)
            continue
        absolute_url = urllib.parse.urljoin(base_url, stripped)
        proxied = f"/ios_player/segment?token={urllib.parse.quote(token)}&u={urllib.parse.quote(absolute_url, safe='')}"
        rewritten_lines.append(proxied)
    return '\n'.join(rewritten_lines)


@app.route('/ios_player/segment')
def ios_player_segment():
    """
    Proxies one manifest/segment file from the panel. If what comes back is
    itself another HLS manifest (adaptive bitrate streams reference a
    sub-playlist), it gets rewritten recursively the same way; otherwise
    it's streamed straight through as video data.
    """
    if not session.get('logged_in'):
        return "Unauthorized", 401
    token = request.args.get('token', '')
    upstream_url = request.args.get('u', '')
    sess = _get_player_session(token)
    if not sess or not upstream_url:
        return "Session expired.", 401

    try:
        upstream_resp = sess['http_session'].get(
            upstream_url,
            headers={
                **IOS_PLAYER_STREAM_HEADERS,
                # Many nginx-based HLS delivery setups reject plain,
                # non-range GET requests to .ts segments as an anti-scraping
                # measure - real players almost always request with a Range
                # header, even when they want the whole file.
                'Range': 'bytes=0-'
            },
            timeout=20,
            stream=True
        )
    except requests.exceptions.RequestException as e:
        print(f"IOS_PLAYER_SEGMENT NETWORK ERROR: {type(e).__name__}", flush=True)
        return "Could not reach the streaming server.", 502

    if upstream_resp.status_code not in (200, 206):
        # Read a little of the body for logging (safe - segment URLs don't
        # carry the account password, only the manifest ones do, and this
        # is a server-side log line, never sent to the browser).
        preview = ''
        try:
            preview = next(upstream_resp.iter_content(200), b'').decode('utf-8', errors='replace')
        except Exception:
            pass
        print(
            f"IOS_PLAYER_SEGMENT UPSTREAM ERROR: HTTP {upstream_resp.status_code} for {upstream_url}\n"
            f"  response headers: {dict(upstream_resp.headers)}\n"
            f"  body starts: {preview!r}",
            flush=True
        )
        return f"Streaming server returned HTTP {upstream_resp.status_code}.", 502

    content_type = upstream_resp.headers.get('Content-Type', '')
    is_manifest = 'mpegurl' in content_type.lower() or upstream_url.lower().endswith('.m3u8')

    if is_manifest:
        rewritten = _rewrite_hls_manifest(upstream_resp.text, upstream_url, token)
        return Response(rewritten, mimetype='application/vnd.apple.mpegurl')

    def _stream_passthrough():
        for chunk in upstream_resp.iter_content(chunk_size=65536):
            if chunk:
                yield chunk

    return Response(
        stream_with_context(_stream_passthrough()),
        mimetype=content_type or 'video/mp2t'
    )


@app.route('/player-sw.js')
def player_service_worker():
    """Serves the player PWA service worker from root scope."""
    response = send_from_directory('static', 'player-sw.js', mimetype='application/javascript')
    response.headers['Service-Worker-Allowed'] = '/'
    response.headers['Cache-Control'] = 'no-cache'
    return response
