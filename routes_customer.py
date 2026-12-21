"""Customer login, dashboard, requests, reports and suggestions.

Routes are registered on the shared Flask app from portal_core when
appy.py imports this module.
"""
from portal_core import (
    BytesIO,
    DB_FILE,
    DEFAULT_DNS,
    FRIEND_RENEWAL_BONUS,
    Image,
    ImageDraw,
    ImageFont,
    LEGACY_APP_SWITCH_INSTRUCTIONS_TEMPLATE,
    NEW_FRIEND_BONUS,
    Thread,
    app,
    build_telegram_inline_keyboard,
    datetime,
    get_wallet_balance,
    json,
    jsonify,
    log_activity,
    normalize_title,
    os,
    perform_live_channels_sync,
    redirect,
    refresh_all_user_fixtures,
    render_template,
    request,
    requests,
    send_from_directory,
    send_telegram_alert_direct,
    send_telegram_message_to_user,
    session,
    sqlite3,
    time,
    url_for,
    verify_xtream_credentials,
)
from matchday import get_matchday_fixtures, get_primary_matchday
from portal_settings import get_service_status
from portal_themes import resolve_theme_payload, set_user_theme
TMDB_API_KEY = os.environ.get('TMDB_API_KEY')

# The PUBLIC client-id used by the PayPal JS SDK in the browser (safe to be
# visible - it's not a secret). Set PAYPAL_JS_CLIENT_ID to switch between
# your sandbox and live PayPal apps without editing any HTML - just change
# this one environment variable (and PAYPAL_API_BASE/PAYPAL_CLIENT_ID/
# PAYPAL_CLIENT_SECRET to match) and redeploy.
PAYPAL_JS_CLIENT_ID = os.environ.get(
    'PAYPAL_JS_CLIENT_ID',
    'ATdPR1St1opgGEMuPFAy_fB40wlVWHQROIw6QcFUzNETlUOORBD-dYxoQVr6I4xHfIqALFi28mBxfTJx'
)

# Monthly media request limits per user. Counts reset on the 1st of each
# month (UK time). Requests an admin deletes don't count towards the limit.
MONTHLY_REQUEST_LIMITS = {'movie': 5, 'tv': 5}


def send_telegram_photo_with_overlay(poster_url, overlay_text, caption, buttons=None):
    """
    Download a poster image, stamp a bold diagonal "REQUEST" or "REPORT"
    ribbon across it, and send that composited image to Telegram with the
    given caption. Telegram captions only ever appear below/beside a photo
    - there's no way to overlay text on the image itself through the API -
    so the ribbon has to be drawn onto the image before it's sent.

    Optional `buttons`: list of (label, callback_data) tuples - shows as
    tappable inline buttons under the photo, same as send_telegram_alert_direct.

    Falls back to a plain text alert (no image) if the poster can't be
    downloaded/processed for any reason, so a broken or missing poster URL
    never stops the alert getting through.
    """
    bot_token = os.environ.get('TELEGRAM_BOT_TOKEN')
    chat_id = os.environ.get('TELEGRAM_CHAT_ID')

    if not bot_token or not chat_id:
        print("TELEGRAM NOTICE: Missing secure environment keys.", flush=True)
        return False

    try:
        if not poster_url or not poster_url.startswith('http'):
            raise ValueError("No usable poster URL provided")

        img_resp = requests.get(poster_url, timeout=10)
        img_resp.raise_for_status()
        image = Image.open(BytesIO(img_resp.content)).convert("RGB")
        width, height = image.size

        # Red ribbon for reports, blue for requests - matches the color
        # scheme already used elsewhere in the portal for these two things.
        is_report = overlay_text.strip().upper() == "REPORT"
        banner_color = (220, 38, 38, 230) if is_report else (37, 99, 235, 230)

        font_size = max(26, int(height * 0.06))
        font = None
        for font_path in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
        ):
            try:
                font = ImageFont.truetype(font_path, font_size)
                break
            except Exception:
                continue
        if font is None:
            # No TrueType font found on this system - fall back to PIL's
            # built-in bitmap font. It'll look plainer, but the ribbon and
            # image still get sent either way.
            font = ImageFont.load_default()

        text = overlay_text.strip().upper()

        # Draw the ribbon on its own separate strip first (flat/horizontal),
        # then rotate that whole strip and paste it onto the poster - this
        # is what actually makes the text appear diagonally rather than in
        # a straight bar across the top.
        ribbon_length = int(width * 1.6)
        ribbon_thickness = max(50, int(height * 0.09))

        ribbon = Image.new("RGBA", (ribbon_length, ribbon_thickness), (0, 0, 0, 0))
        ribbon_draw = ImageDraw.Draw(ribbon)
        ribbon_draw.rectangle([(0, 0), (ribbon_length, ribbon_thickness)], fill=banner_color)

        text_bbox = ribbon_draw.textbbox((0, 0), text, font=font)
        text_w = text_bbox[2] - text_bbox[0]
        text_h = text_bbox[3] - text_bbox[1]
        text_x = (ribbon_length - text_w) / 2
        text_y = (ribbon_thickness - text_h) / 2 - text_bbox[1]
        ribbon_draw.text((text_x, text_y), text, fill=(255, 255, 255, 255), font=font)

        # Rotate the strip to create the diagonal effect, then paste it
        # across the upper portion of the poster using its own alpha
        # channel as the mask so only the ribbon (not its transparent
        # surroundings) actually shows up on the poster.
        rotated = ribbon.rotate(-20, expand=True, resample=Image.BICUBIC)
        paste_x = (width - rotated.width) // 2
        paste_y = int(height * 0.10) - (rotated.height // 2)

        image = image.convert("RGBA")
        image.paste(rotated, (paste_x, paste_y), rotated)
        image = image.convert("RGB")

        buffer = BytesIO()
        image.save(buffer, format="JPEG", quality=88)
        buffer.seek(0)

        api_url = f"https://api.telegram.org/bot{bot_token}/sendPhoto"
        files = {'photo': ('poster.jpg', buffer, 'image/jpeg')}
        data = {'chat_id': chat_id, 'caption': caption, 'parse_mode': 'HTML'}
        reply_markup = build_telegram_inline_keyboard(buttons)
        if reply_markup:
            # sendPhoto is multipart/form-data, so reply_markup has to be a
            # JSON string here rather than a nested dict like sendMessage uses.
            data['reply_markup'] = json.dumps(reply_markup)

        response = requests.post(api_url, data=data, files=files, timeout=15)
        print(f"TELEGRAM PHOTO PUSH CODE: {response.status_code}", flush=True)
        if response.status_code == 200:
            return True
        # Telegram rejected the photo for some reason - still get the alert
        # through as plain text rather than losing it entirely.
        return send_telegram_alert_direct(caption, buttons=buttons)
    except Exception as e:
        print(f"TELEGRAM PHOTO PUSH ERROR (falling back to text): {e}", flush=True)
        return send_telegram_alert_direct(caption, buttons=buttons)


# --- USER LOGIN ---
# NOTE: the old /register + admin approval workflow has been removed.
# Since login now authenticates live against the real IPTV panel and
# auto-creates/refreshes the local portal account on success (see
# verify_xtream_credentials() / upsert_portal_user_from_panel()), there's
# no longer any need for people to "sign up" separately - anyone with a
# real, active line can just log straight in.


@app.route('/forgot_password', methods=['POST'])
def forgot_password():
    """
    Public endpoint (no login required, since the whole point is they can't
    log in). Doesn't reset or look anything up automatically - it simply
    pings the admin on Telegram with the username so they can manually look
    up/reissue that person's password. There's no way to safely automate
    this further anyway, since real login now goes straight to the panel -
    only the admin can actually see or set someone's real panel password.
    """
    data = request.json or {}
    username = (data.get('username') or '').strip()

    if not username:
        return jsonify({'success': False, 'message': 'Please enter your username.'}), 400
    if len(username) > 100:
        return jsonify({'success': False, 'message': 'Invalid username.'}), 400

    try:
        ip = request.headers.get('X-Forwarded-For', request.remote_addr)
    except RuntimeError:
        ip = ''

    send_telegram_alert_direct(
        f"<b>🔑 PASSWORD RECOVERY REQUESTED</b>\n"
        f"<b>Username:</b> <code>{username}</code>\n"
        f"<b>IP:</b> <code>{ip or 'unknown'}</code>\n\n"
        f"This person can't log in and needs their password reissued."
    )

    log_activity(username, "Requested password recovery")

    return jsonify({
        'success': True,
        'message': "Request received. The admin has been notified and will be in touch with your password."
    })


@app.route('/', endpoint='login', methods=['GET', 'POST'])
def login():
    """Handles admin + portal user login."""
    if request.method == 'GET':
        return render_template('login.html', default_dns=DEFAULT_DNS)

    username = request.form.get('username', '').strip()
    password = request.form.get('password', '').strip()

    if not username or not password:
        return render_template('login.html', error="Please supply both username and password configurations.")

    secure_admin_username = os.environ.get('PORTAL_ADMIN_USER')
    secure_admin_password = os.environ.get('PORTAL_ADMIN_PASS')

    if secure_admin_username and secure_admin_password:
        if username.lower() == secure_admin_username.lower() and password == secure_admin_password:
            session.permanent = True
            session['logged_in'] = True
            session['username'] = username
            session['is_admin'] = True
            session['expiry_date'] = "Reseller Control"
            log_activity(username, "Admin login")

            # Keep the live channel list fresh automatically every time the
            # admin logs in, instead of requiring a manual sync button.
            # Runs in the background so it never delays the login itself.
            def _background_channel_sync():
                try:
                    stats = perform_live_channels_sync()
                    print(f"ADMIN LOGIN SYNC: {stats['channel_count']} channels synced.", flush=True)
                except Exception as e:
                    print(f"ADMIN LOGIN SYNC ERROR: {type(e).__name__}: {e}", flush=True)
            Thread(target=_background_channel_sync, daemon=True).start()

            return redirect('/admin')

    success, user_info = verify_xtream_credentials(DEFAULT_DNS, username, password)

    if success and user_info:
        session.permanent = True
        session['logged_in'] = True
        session['username'] = username
        session['is_admin'] = False
        # Stored in the signed Flask session cookie (not the database) so
        # the web player can auto-authenticate without asking again. The
        # cookie is signed with FLASK_SECRET_KEY and only lasts as long as
        # the browser session - it's never written to disk or logged.
        session['panel_password'] = password

        # Persist IPTV password so TV player works after session restore
        try:
            with sqlite3.connect(DB_FILE) as conn:
                conn.execute(
                    "UPDATE portal_users SET iptv_password = ? WHERE LOWER(username) = LOWER(?)",
                    (password, username.lower())
                )
                # If no row was updated, insert one
                cursor_chk = conn.execute(
                    "SELECT COUNT(*) FROM portal_users WHERE LOWER(username) = LOWER(?)",
                    (username.lower(),)
                )
                if cursor_chk.fetchone()[0] == 0:
                    conn.execute(
                        "INSERT INTO portal_users (username, password, expiry_date, expiry_timestamp, iptv_password) VALUES (?,?,?,?,?)",
                        (username, '', '', 0, password)
                    )
                conn.commit()
                print(f"IPTV_PASSWORD: saved for {username}", flush=True)
        except Exception as e:
            print(f"SAVE_IPTV_PASSWORD ERROR: {e}", flush=True)

        log_activity(username, "User login")

        raw_exp = user_info.get('exp_date')
        exp_ts = 0
        if raw_exp is None or str(raw_exp).strip().lower() in ['null', '', '0', 'none', 'false']:
            session['expiry_date'] = "Unlimited Account"
            readable_date = "Unlimited Account"
        else:
            try:
                timestamp = int(raw_exp)
                if timestamp < 100000000:
                    session['expiry_date'] = "Unlimited Account"
                    readable_date = "Unlimited Account"
                else:
                    exp_ts = timestamp
                    readable_date = datetime.fromtimestamp(timestamp).strftime('%B %d, %Y')
                    session['expiry_date'] = readable_date
            except Exception as e:
                print(f"Timestamp conversion anomaly: {e}")
                session['expiry_date'] = "Active Line"
                readable_date = "Active Line"

        try:
            with sqlite3.connect(DB_FILE) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()

                cursor.execute("SELECT alert_sent FROM user_metadata WHERE LOWER(username) = LOWER(?)", (username.lower(),))
                row = cursor.fetchone()
                already_sent = row['alert_sent'] if row else 0

                current_time_now = int(time.time())
                days_left_gate = int((exp_ts - current_time_now) / 86400) if exp_ts > 0 else 999

                if 0 <= days_left_gate <= 7 and not already_sent:
                    alert_sent_status = 1
                    countdown_warning_text = (
                        f"<b>⏳ APPROACHING EXPIRATION</b>\n"
                        f"<b>User:</b> <code>{username}</code>\n"
                        f"<b>Expiry:</b> {readable_date}\n"
                        f"<b>Days Left:</b> {days_left_gate}"
                    )
                    send_telegram_alert_direct(countdown_warning_text)
                else:
                    alert_sent_status = already_sent if days_left_gate <= 7 else 0

                cursor.execute('''
                    INSERT INTO user_metadata (username, expiry_date, expiry_timestamp, alert_sent)
                    VALUES (?, ?, ?, ?) ON CONFLICT(username) DO UPDATE SET
                        expiry_date = excluded.expiry_date,
                        expiry_timestamp = excluded.expiry_timestamp,
                        alert_sent = excluded.alert_sent,
                        last_updated = CURRENT_TIMESTAMP
                ''', (username, readable_date, exp_ts, alert_sent_status))
                conn.commit()
        except Exception as db_err:
            print(f"LOCAL CACHE ERROR: {db_err}")

        # Keep channel categories fresh so the Sports tab always shows
        # up-to-date channel listings. Runs in background, never delays login.
        def _user_login_channel_sync():
            try:
                perform_live_channels_sync()
                refresh_all_user_fixtures(username)
            except Exception as e:
                print(f"USER LOGIN SYNC ERROR: {type(e).__name__}: {e}", flush=True)
        Thread(target=_user_login_channel_sync, daemon=True).start()

        return redirect(url_for('dashboard'))
    else:
        return render_template('login.html', error="Invalid username/password, or your account is not yet approved.")


# --- DASHBOARD & MEDIA SEARCH ---

def get_user_reported_issues(username):
    """
    Combine a user's channel fault reports, VOD fault reports, and app
    issue reports into a single list, newest first. There's no separate
    "status" to track here - once the admin resolves a report, the row is
    deleted, so it naturally disappears from this list too.
    """
    issues = []
    with sqlite3.connect(DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        cursor.execute("SELECT * FROM channel_reports WHERE username = ? ORDER BY timestamp DESC", (username,))
        for row in cursor.fetchall():
            issues.append({
                'kind': 'channel',
                'label': row['channel_name'],
                'detail': row['issue_type'],
                'timestamp': row['timestamp']
            })

        cursor.execute("SELECT * FROM vod_reports WHERE username = ? ORDER BY timestamp DESC", (username,))
        for row in cursor.fetchall():
            scope = ""
            if row['season_number'] and row['episode_number']:
                scope = f" S{row['season_number']}E{row['episode_number']}"
            elif row['season_number']:
                scope = f" S{row['season_number']}"
            issues.append({
                'kind': 'vod',
                'label': f"{row['title']}{scope}",
                'detail': row['issue_type'],
                'timestamp': row['timestamp']
            })

        cursor.execute("SELECT * FROM app_reports WHERE username = ? ORDER BY timestamp DESC", (username,))
        for row in cursor.fetchall():
            issues.append({
                'kind': 'app',
                'label': row['app_name'],
                'detail': row['issue_type'],
                'timestamp': row['timestamp']
            })

    issues.sort(key=lambda x: x['timestamp'] or '', reverse=True)
    return issues


@app.route('/dashboard')
def dashboard():
    if not session.get('logged_in'):
        return redirect(url_for('login'))

    username = session.get('username')
    days_remaining = None
    show_expiry_warning = False
    expiry_display = 'Active Line'

    # Fresh expiry from portal_users
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("""
                SELECT expiry_date, expiry_timestamp
                FROM portal_users
                WHERE LOWER(username) = LOWER(?)
            """, (username.lower(),))
            row_exp = cursor.fetchone()

        if row_exp:
            exp_ts = row_exp['expiry_timestamp'] or 0
            if exp_ts > 0:
                expiry_display = datetime.fromtimestamp(exp_ts).strftime('%B %d, %Y')
                now_ts = int(time.time())
                days_remaining = int((exp_ts - now_ts) / 86400)
                if days_remaining <= 14:
                    show_expiry_warning = True
            else:
                expiry_display = 'Unlimited Account'
        else:
            expiry_display = session.get('expiry_date', 'Active Line')
    except Exception as e:
        print("DASHBOARD EXPIRY LOOKUP ERROR:", e)
        expiry_display = session.get('expiry_date', 'Active Line')

    with sqlite3.connect(DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        cursor.execute("SELECT * FROM requests WHERE username = ? ORDER BY timestamp DESC", (username,))
        user_requests = cursor.fetchall()

        monthly_counts = get_monthly_request_counts(cursor, username)
        requests_left = {
            key: max(0, MONTHLY_REQUEST_LIMITS[key] - monthly_counts.get(key, 0))
            for key in MONTHLY_REQUEST_LIMITS
        }

        cursor.execute("SELECT message FROM announcements WHERE active = 1 ORDER BY created_at DESC LIMIT 1")
        row = cursor.fetchone()
        active_announcement = row['message'] if row else None

        cursor.execute("""
            SELECT order_id, amount, status, timestamp
            FROM payments
            WHERE username = ?
            ORDER BY timestamp DESC
            LIMIT 10
        """, (username,))
        user_payments = cursor.fetchall()

        cursor.execute("""
            SELECT earned_balance, spent_balance 
            FROM referral_wallets 
            WHERE LOWER(username) = LOWER(?)
        """, (username.lower(),))
        row_wallet = cursor.fetchone()
        if row_wallet:
            total_earned = row_wallet['earned_balance'] or 0.0
            total_spent = row_wallet['spent_balance'] or 0.0
        else:
            total_earned = 0.0
            total_spent = 0.0

        cursor.execute("""
            SELECT friend_username, type, amount, timestamp
            FROM referral_transactions
            WHERE LOWER(username) = LOWER(?)
            ORDER BY timestamp DESC
            LIMIT 10
        """, (username.lower(),))
        referral_history = cursor.fetchall()

        cursor.execute(
            "SELECT telegram_chat_id FROM portal_users WHERE LOWER(username) = LOWER(?)",
            (username.lower(),)
        )
        row_tg = cursor.fetchone()
        telegram_linked = bool(row_tg and row_tg['telegram_chat_id'])

    my_reported_issues = get_user_reported_issues(username)

    try:
        wallet_balance = get_wallet_balance(username)
    except Exception as e:
        print("DASHBOARD WALLET LOOKUP ERROR:", e)
        wallet_balance = 0.0

    session['expiry_date'] = expiry_display

    return render_template(
        'dashboard.html',
        username=username,
        requests=user_requests,
        requests_left=requests_left,
        request_limits=MONTHLY_REQUEST_LIMITS,
        expiry_date=expiry_display,
        show_warning=show_expiry_warning,
        days_left=days_remaining,
        announcement=active_announcement,
        payments=user_payments,
        total_earned=total_earned,
        total_spent=total_spent,
        new_friend_bonus=NEW_FRIEND_BONUS,
        friend_renewal_bonus=FRIEND_RENEWAL_BONUS,
        referral_history=referral_history,
        paypal_client_id=PAYPAL_JS_CLIENT_ID,
        telegram_linked=telegram_linked,
        my_reported_issues=my_reported_issues,
        wallet_balance=wallet_balance,
        dns=DEFAULT_DNS.rstrip('/'),
        portal_theme=resolve_theme_payload(DB_FILE, username),
        matchday_fixtures=get_matchday_fixtures(DB_FILE, username),
        matchday=get_primary_matchday(DB_FILE, username),
        service_status=get_service_status(DB_FILE),
    )


@app.route('/service_status')
def customer_service_status():
    """Public-to-logged-in-customers service status for the top-bar pill."""
    if not session.get('logged_in'):
        return jsonify({'success': False, 'message': 'Please log in.'}), 401
    payload = get_service_status(DB_FILE)
    payload['success'] = True
    return jsonify(payload)


@app.route('/sports/matchday')
def sports_matchday():
    """Today's followed-team fixtures in Europe/London, with channel watch links."""
    if not session.get('logged_in'):
        return jsonify({'success': False, 'matches': []}), 401
    username = session.get('username')
    matches = get_matchday_fixtures(DB_FILE, username)
    return jsonify({
        'success': True,
        'matchday': bool(matches),
        'matches': matches,
        'primary': matches[0] if matches else None,
    })


@app.route('/account/theme', methods=['GET', 'POST'])
def account_theme():
    """Read or update the signed-in user's portal theme and seasonal overlay."""
    if not session.get('logged_in'):
        return jsonify({'success': False, 'message': 'Please log in.'}), 401
    username = session.get('username')
    if request.method == 'GET':
        payload = resolve_theme_payload(DB_FILE, username)
        payload['success'] = True
        return jsonify(payload)

    data = request.json or {}
    theme, error = set_user_theme(DB_FILE, username, data)
    if error:
        return jsonify({'success': False, 'message': error}), 400
    theme['success'] = True
    return jsonify(theme)


@app.route('/search_media')
def search_media():
    if not session.get('logged_in'):
        return jsonify({"results": []}), 401

    query = request.args.get('q', '').strip()
    if not query:
        return jsonify({"results": []})

    try:
        url = "https://api.themoviedb.org/3/search/multi"
        response = requests.get(url, params={
            'api_key': TMDB_API_KEY,
            'language': 'en-US',
            'query': query,
            'page': 1,
            'include_adult': 'false'
        }, timeout=6)

        if response.status_code != 200:
            print(f"TMDB ERROR code {response.status_code}")
            return jsonify({"results": []})

        data = response.json()

        try:
            with sqlite3.connect(DB_FILE) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute("SELECT normalized_title, media_type FROM vod_library")
                library_rows = cursor.fetchall()
            movie_titles = {r['normalized_title'] for r in library_rows if r['media_type'] == 'movie'}
            tv_titles = {r['normalized_title'] for r in library_rows if r['media_type'] == 'tv'}
        except Exception as e:
            print("SEARCH_MEDIA VOD LIBRARY LOOKUP ERROR:", e)
            movie_titles, tv_titles = set(), set()

        for item in data.get('results', []):
            media_type = item.get('media_type')
            if media_type not in ('movie', 'tv'):
                item['already_available'] = False
                continue
            display_title = item.get('title') if media_type == 'movie' else item.get('name')
            norm = normalize_title(display_title)
            lookup_set = movie_titles if media_type == 'movie' else tv_titles
            item['already_available'] = norm in lookup_set

        return jsonify(data)
    except Exception as e:
        print(f"TMDB EXCEPTION: {e}")
        return jsonify({"results": []})


@app.route('/get_tv_seasons')
def get_tv_seasons():
    if not session.get('logged_in'):
        return jsonify({'seasons': []}), 401

    raw_id = (request.args.get('tmdb_id') or '').strip()
    tv_id = raw_id.replace('TMDB-', '').strip()
    if not tv_id.isdigit():
        return jsonify({'seasons': []}), 400

    try:
        url = f"https://api.themoviedb.org/3/tv/{tv_id}"
        resp = requests.get(url, params={'api_key': TMDB_API_KEY, 'language': 'en-US'}, timeout=6)
        if resp.status_code != 200:
            return jsonify({'seasons': []})

        data = resp.json()
        today_str = datetime.now().strftime('%Y-%m-%d')
        released_seasons = []
        for s in data.get('seasons', []):
            air_date = s.get('air_date')
            if air_date and air_date <= today_str:
                released_seasons.append({
                    'season_number': s.get('season_number'),
                    'name': s.get('name') or f"Season {s.get('season_number')}",
                    'episode_count': s.get('episode_count'),
                    'air_date': air_date
                })
        released_seasons.sort(key=lambda x: x['season_number'])
        return jsonify({'seasons': released_seasons})
    except Exception as e:
        print("GET_TV_SEASONS EXCEPTION:", e)
        return jsonify({'seasons': []})


@app.route('/get_tv_season_episodes')
def get_tv_season_episodes():
    if not session.get('logged_in'):
        return jsonify({'episodes': []}), 401

    raw_id = (request.args.get('tmdb_id') or '').strip()
    season_number = (request.args.get('season_number') or '').strip()
    tv_id = raw_id.replace('TMDB-', '').strip()

    if not tv_id.isdigit() or not season_number.isdigit():
        return jsonify({'episodes': []}), 400

    try:
        url = f"https://api.themoviedb.org/3/tv/{tv_id}/season/{season_number}"
        resp = requests.get(url, params={'api_key': TMDB_API_KEY, 'language': 'en-US'}, timeout=6)
        if resp.status_code != 200:
            return jsonify({'episodes': []})

        data = resp.json()
        today_str = datetime.now().strftime('%Y-%m-%d')
        released_episodes = []
        for ep in data.get('episodes', []):
            air_date = ep.get('air_date')
            if air_date and air_date <= today_str:
                released_episodes.append({
                    'episode_number': ep.get('episode_number'),
                    'name': ep.get('name') or f"Episode {ep.get('episode_number')}",
                    'air_date': air_date
                })
        released_episodes.sort(key=lambda x: x['episode_number'])
        return jsonify({'episodes': released_episodes})
    except Exception as e:
        print("GET_TV_SEASON_EPISODES EXCEPTION:", e)
        return jsonify({'episodes': []})


def _month_start_utc_string():
    """Start of the current month in UK time, as a UTC 'YYYY-MM-DD HH:MM:SS'
    string comparable with the requests.timestamp column (SQLite
    CURRENT_TIMESTAMP is UTC)."""
    try:
        from zoneinfo import ZoneInfo
        uk = ZoneInfo('Europe/London')
        now_uk = datetime.now(uk)
        start_uk = now_uk.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        start_utc = start_uk.astimezone(ZoneInfo('UTC'))
    except Exception:
        start_utc = datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return start_utc.strftime('%Y-%m-%d %H:%M:%S')


def get_monthly_request_counts(cursor, username):
    """Return {'movie': n, 'tv': n} requests made by this user this month."""
    counts = {key: 0 for key in MONTHLY_REQUEST_LIMITS}
    cursor.execute(
        "SELECT LOWER(media_type), COUNT(*) FROM requests "
        "WHERE username = ? AND timestamp >= ? GROUP BY LOWER(media_type)",
        (username, _month_start_utc_string())
    )
    for media_type, n in cursor.fetchall():
        if media_type in counts:
            counts[media_type] = n
    return counts


@app.route('/submit_request', methods=['POST'])
def submit_request():
    """User: submit a movie/TV request, with Telegram alert."""
    if not session.get('logged_in'):
        return jsonify({'success': False, 'message': 'Unauthorized'}), 401

    data = request.json or {}
    username = session.get('username')

    title = (data.get('title') or '').strip()
    year = (data.get('year') or '').strip()
    media_type = (data.get('type') or data.get('media_type') or 'movie').strip()
    imdb_id = (data.get('imdbID') or '').strip()
    poster = (data.get('poster') or '').strip()

    # Optional: a specific season and/or episode of a TV show. Both are
    # None/blank for movies and for "whole series" TV requests.
    def _parse_int(value):
        try:
            if value in (None, '', 'null'):
                return None
            return int(value)
        except (TypeError, ValueError):
            return None

    season_number = _parse_int(data.get('season_number'))
    episode_number = _parse_int(data.get('episode_number'))

    if not title:
        return jsonify({'success': False, 'message': 'Missing title'}), 400

    # Build a human-readable scope suffix for logs/alerts, e.g.
    # " - Season 2, Episode 5" or " - Season 3 (entire season)".
    scope_label = ""
    if season_number and episode_number:
        scope_label = f" - Season {season_number}, Episode {episode_number}"
    elif season_number:
        scope_label = f" - Season {season_number} (entire season)"

    media_type = media_type.lower()
    if media_type not in MONTHLY_REQUEST_LIMITS:
        return jsonify({'success': False, 'message': 'Invalid request type.'}), 400

    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()

            limit = MONTHLY_REQUEST_LIMITS[media_type]
            used = get_monthly_request_counts(cursor, username).get(media_type, 0)
            if used >= limit:
                kind = 'movie' if media_type == 'movie' else 'TV show'
                return jsonify({
                    'success': False,
                    'message': f"You've used all {limit} of your {kind} requests this month. "
                               f"Your requests reset on the 1st of next month."
                }), 429

            cursor.execute('''
                INSERT INTO requests (username, title, year, media_type, imdb_id, poster, season_number, episode_number)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (username, title, year, media_type, imdb_id, poster, season_number, episode_number))
            conn.commit()
            new_request_id = cursor.lastrowid

        request_caption = (
            f"<b>🎞 NEW MEDIA REQUEST</b>\n"
            f"<b>User:</b> <code>{username}</code>\n"
            f"<b>Title:</b> {title} {f'({year})' if year else ''}{scope_label}\n"
            f"<b>Type:</b> {media_type.upper()}\n"
            f"<b>ID:</b> <code>{imdb_id or 'N/A'}</code>"
        )
        buttons = [("✅ Mark Added", f"mark_added:{new_request_id}")]
        if poster:
            send_telegram_photo_with_overlay(poster, "REQUEST", request_caption, buttons=buttons)
        else:
            send_telegram_alert_direct(request_caption, buttons=buttons)

        log_activity(username, f"Submitted media request: {title} [{media_type}] {year}{scope_label}")
        return jsonify({'success': True, 'message': 'Request submitted.'})
    except Exception as e:
        print("SUBMIT_REQUEST ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


# --- REFERRAL WALLET BALANCE ---

@app.route('/whats_new')
def whats_new():
    """Returns recently added VOD content with TMDB poster URLs."""
    if not session.get('logged_in'):
        return jsonify({'movies': [], 'series': []}), 401
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT title, year FROM vod_library WHERE media_type='movie' ORDER BY added_at DESC LIMIT 12")
            movies_raw = [dict(r) for r in cursor.fetchall()]
            cursor.execute("SELECT title, year FROM vod_library WHERE media_type='tv' ORDER BY added_at DESC LIMIT 12")
            series_raw = [dict(r) for r in cursor.fetchall()]

        def fetch_poster(title, media_type):
            if not TMDB_API_KEY:
                return None
            try:
                endpoint = 'movie' if media_type == 'movie' else 'tv'
                resp = requests.get(
                    f'https://api.themoviedb.org/3/search/{endpoint}',
                    params={'api_key': TMDB_API_KEY, 'query': title, 'page': 1},
                    timeout=4
                )
                results = resp.json().get('results', [])
                if results and results[0].get('poster_path'):
                    return f"https://image.tmdb.org/t/p/w200{results[0]['poster_path']}"
            except Exception:
                pass
            return None

        movies = [{'title': m['title'], 'year': m['year'],
                   'poster': fetch_poster(m['title'], 'movie')} for m in movies_raw]
        series = [{'title': s['title'], 'year': s['year'],
                   'poster': fetch_poster(s['title'], 'tv')} for s in series_raw]

        return jsonify({'movies': movies, 'series': series})
    except Exception as e:
        print("WHATS_NEW ERROR:", e)
        return jsonify({'movies': [], 'series': []})


@app.route('/submit_suggestion', methods=['POST'])
def submit_suggestion():
    """User submits a suggestion."""
    if not session.get('logged_in'):
        return jsonify({'success': False}), 401
    username = session.get('username')
    data = request.json or {}
    suggestion = (data.get('suggestion') or '').strip()
    if not suggestion:
        return jsonify({'success': False, 'message': 'Please enter a suggestion.'}), 400
    if len(suggestion) > 1000:
        return jsonify({'success': False, 'message': 'Suggestion too long (max 1000 characters).'}), 400
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.execute(
                "INSERT INTO suggestions (username, suggestion) VALUES (?, ?)",
                (username, suggestion)
            )
            conn.commit()
        # Thank you message to user
        send_telegram_message_to_user(
            username,
            f"💡 Thanks for your suggestion! We've received it and will review it shortly.\n\n"
            f"<i>\"{suggestion[:100]}{'...' if len(suggestion) > 100 else ''}\"</i>"
        )
        # Alert to admin
        send_telegram_alert_direct(
            f"💡 <b>New Suggestion from {username}</b>\n\n{suggestion}"
        )
        log_activity(username, f"Submitted suggestion: {suggestion[:50]}")
        return jsonify({'success': True, 'message': 'Thank you! Your suggestion has been received.'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/get_my_suggestions')
def get_my_suggestions():
    """Return the logged-in user's suggestions and any admin replies."""
    if not session.get('logged_in'):
        return jsonify([]), 401
    username = session.get('username')
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                "SELECT id, suggestion, status, admin_reply, created_at FROM suggestions WHERE username = ? ORDER BY created_at DESC",
                (username,)
            )
            return jsonify([dict(r) for r in cursor.fetchall()])
    except Exception as e:
        return jsonify([]), 500


# --- LIVE CHANNELS: SEARCH & REPORTING ---

@app.route('/search_channels')
def search_channels():
    """
    Simple live channel search used for the dropdown on dashboard.
    Expects ?q= query, returns list of {name, stream_id, logo_url}.
    """
    if not session.get('logged_in'):
        return jsonify([]), 401

    q = (request.args.get('q') or '').strip()
    if not q:
        return jsonify([])

    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            like = f"%{q}%"
            cursor.execute("""
                SELECT name, stream_id, logo_url
                FROM live_channels
                WHERE name LIKE ?
                ORDER BY name ASC
                LIMIT 50
            """, (like,))
            rows = cursor.fetchall()
        return jsonify([
            {'name': r['name'], 'stream_id': r['stream_id'], 'logo_url': r['logo_url'] or ''}
            for r in rows
        ])
    except Exception as e:
        print("SEARCH_CHANNELS ERROR:", e)
        return jsonify([]), 500


@app.route('/submit_channel_report', methods=['POST'])
def submit_channel_report():
    if not session.get('logged_in'):
        return jsonify({'success': False, 'message': 'Unauthorized'}), 401

    data = request.json or {}
    ch_name = data.get('channel_name', '').strip()
    ch_id = data.get('channel_id', '').strip()
    issue = data.get('issue_type', '').strip()
    logo_url = (data.get('logo_url') or '').strip()
    username = session.get('username')

    if not ch_name or not ch_id or not issue:
        return jsonify({'success': False, 'message': 'Missing mandatory ticket data parameters.'}), 400

    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO channel_reports (username, channel_name, channel_id, issue_type)
                VALUES (?, ?, ?, ?)
            ''', (username, ch_name, ch_id, issue))
            conn.commit()
            new_report_id = cursor.lastrowid

        report_caption = (
            f"<b>📺 LIVE TV STREAM FAULT TICKET</b>\n"
            f"<b>User:</b> <code>{username}</code>\n"
            f"<b>Channel:</b> <b>{ch_name}</b>\n"
            f"<b>Stream ID:</b> <code>{ch_id}</code>\n"
            f"<b>Issue:</b> {issue}"
        )
        buttons = [("✅ Fixed", f"clear_channel:{new_report_id}")]
        if logo_url:
            send_telegram_photo_with_overlay(logo_url, "REPORT", report_caption, buttons=buttons)
        else:
            send_telegram_alert_direct(report_caption, buttons=buttons)

        log_activity(username, f"Channel fault report: {ch_name} (ID {ch_id}) - {issue}")

        return jsonify({'success': True, 'message': 'Stream fault ticket logged.'})
    except Exception as e:
        print(f"CHANNEL REPORT ERROR: {e}")
        return jsonify({'success': False, 'message': str(e)}), 500


# --- VOD: SEARCH (TMDB) & REPORTING ---

@app.route('/search_vod_catalog')
def search_vod_catalog():
    """
    Use TMDB to search movies & TV for VOD reporting dropdown - only returns
    titles that are actually on the system (matched against vod_library).
    Query param: ?q=
    """
    if not session.get('logged_in'):
        return jsonify({"results": []}), 401

    query = (request.args.get('q') or '').strip()
    if not query:
        return jsonify({"results": []})

    try:
        url = "https://api.themoviedb.org/3/search/multi"
        resp = requests.get(url, params={
            'api_key': TMDB_API_KEY,
            'language': 'en-US',
            'query': query,
            'page': 1,
            'include_adult': 'false'
        }, timeout=6)
        if resp.status_code != 200:
            print("TMDB VOD SEARCH ERROR:", resp.status_code)
            return jsonify({"results": []})

        data = resp.json()

        try:
            with sqlite3.connect(DB_FILE) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute("SELECT normalized_title, media_type FROM vod_library")
                library_rows = cursor.fetchall()
            movie_titles = {r['normalized_title'] for r in library_rows if r['media_type'] == 'movie'}
            tv_titles = {r['normalized_title'] for r in library_rows if r['media_type'] == 'tv'}
        except Exception as e:
            print("SEARCH_VOD_CATALOG VOD LIBRARY LOOKUP ERROR:", e)
            movie_titles, tv_titles = set(), set()

        filtered_results = []
        for item in data.get('results', []):
            media_type = item.get('media_type')
            if media_type not in ('movie', 'tv'):
                continue
            display_title = item.get('title') if media_type == 'movie' else item.get('name')
            norm = normalize_title(display_title)
            lookup_set = movie_titles if media_type == 'movie' else tv_titles
            if norm in lookup_set:
                filtered_results.append(item)

        return jsonify({"results": filtered_results})
    except Exception as e:
        print("TMDB VOD SEARCH EXCEPTION:", e)
        return jsonify({"results": []})


@app.route('/submit_vod_report', methods=['POST'])
def submit_vod_report():
    """
    User: submit VOD fault ticket.
    Expects JSON:
      title, media_type ('movie'|'tv'), issue_type, issue_notes (optional),
      season_number (optional), episode_number (optional),
      poster (optional - only used for the Telegram alert image, not stored)
    """
    if not session.get('logged_in'):
        return jsonify({'success': False, 'message': 'Unauthorized'}), 401

    data = request.json or {}
    username = session.get('username')
    title = (data.get('title') or '').strip()
    media_type = (data.get('media_type') or '').strip()
    issue_type = (data.get('issue_type') or '').strip()
    issue_notes = (data.get('issue_notes') or '').strip()
    poster = (data.get('poster') or '').strip()

    def _parse_int(value):
        try:
            if value in (None, '', 'null'):
                return None
            return int(value)
        except (TypeError, ValueError):
            return None

    season_number = _parse_int(data.get('season_number'))
    episode_number = _parse_int(data.get('episode_number'))

    if not title or not media_type or not issue_type:
        return jsonify({'success': False, 'message': 'Missing title, type or issue.'}), 400

    final_issue_type = issue_type
    if issue_type.lower() == 'other' and issue_notes:
        final_issue_type = f"Other: {issue_notes[:100]}"

    scope_label = ""
    if season_number and episode_number:
        scope_label = f" - Season {season_number}, Episode {episode_number}"
    elif season_number:
        scope_label = f" - Season {season_number} (entire season)"

    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO vod_reports (username, title, media_type, issue_type, issue_notes, season_number, episode_number)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            ''', (username, title, media_type, final_issue_type, issue_notes[:255], season_number, episode_number))
            conn.commit()
            new_report_id = cursor.lastrowid

        report_caption = (
            f"<b>🎬 VOD FAULT TICKET</b>\n"
            f"<b>User:</b> <code>{username}</code>\n"
            f"<b>Title:</b> {title}{scope_label}\n"
            f"<b>Type:</b> {media_type.upper()}\n"
            f"<b>Issue:</b> {final_issue_type}"
        )
        buttons = [("✅ Fixed", f"clear_vod:{new_report_id}")]
        if poster:
            send_telegram_photo_with_overlay(poster, "REPORT", report_caption, buttons=buttons)
        else:
            send_telegram_alert_direct(report_caption, buttons=buttons)

        log_activity(username, f"VOD fault report: {title} ({media_type}) - {final_issue_type}")

        return jsonify({'success': True, 'message': 'VOD fault ticket logged.'})
    except Exception as e:
        print("SUBMIT_VOD_REPORT ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


# --- PLAYER APP ISSUES (TiviMate, Sky Glass, etc.) ---

LEGACY_APPS = {"Purple Player", "Sky Q"}


@app.route('/submit_app_report', methods=['POST'])
def submit_app_report():
    """User: report an issue with the player app itself (not a specific
    piece of content) - playlist not loading, nothing showing, crashes, etc."""
    if not session.get('logged_in'):
        return jsonify({'success': False, 'message': 'Unauthorized'}), 401

    data = request.json or {}
    username = session.get('username')
    app_name = (data.get('app_name') or '').strip()
    issue_type = (data.get('issue_type') or '').strip()
    issue_notes = (data.get('issue_notes') or '').strip()

    if not app_name or not issue_type:
        return jsonify({'success': False, 'message': 'Please select an app and issue type.'}), 400

    final_issue_type = issue_type
    if issue_type.lower() == 'other' and issue_notes:
        final_issue_type = f"Other: {issue_notes[:100]}"

    try:
        with sqlite3.connect(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO app_reports (username, app_name, issue_type, issue_notes)
                VALUES (?, ?, ?, ?)
            ''', (username, app_name, final_issue_type, issue_notes[:255]))
            conn.commit()
            new_report_id = cursor.lastrowid

        legacy_flag = " ⚠️ LEGACY APP" if app_name in LEGACY_APPS else ""
        send_telegram_alert_direct(
            f"<b>📱 APP ISSUE REPORTED</b>{legacy_flag}\n"
            f"<b>User:</b> <code>{username}</code>\n"
            f"<b>App:</b> {app_name}\n"
            f"<b>Issue:</b> {final_issue_type}",
            buttons=[("✅ Resolved", f"clear_app:{new_report_id}")]
        )

        log_activity(username, f"App issue reported: {app_name} - {final_issue_type}")

        return jsonify({'success': True, 'message': 'App issue reported. Thank you.'})
    except Exception as e:
        print("SUBMIT_APP_REPORT ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/request_new_app_instructions', methods=['POST'])
def request_new_app_instructions():
    """
    User: asked "yes" to getting install instructions for the supported
    app after selecting a legacy one. Sends the setup guide to their
    linked Telegram - uses their own existing login details rather than
    generating new ones, since this is an existing account.
    """
    if not session.get('logged_in'):
        return jsonify({'success': False, 'message': 'Unauthorized'}), 401

    username = session.get('username')

    ok, result_message = send_telegram_message_to_user(username, LEGACY_APP_SWITCH_INSTRUCTIONS_TEMPLATE)

    if ok:
        log_activity(username, "Requested new app setup instructions")
        return jsonify({'success': True, 'message': 'Setup instructions sent to your Telegram!'})
    else:
        return jsonify({
            'success': False,
            'message': "Couldn't send - you'll need to link your Telegram first (see the Telegram Notifications card above)."
        }), 400


@app.route('/sw.js')
def service_worker():
    """
    Serves the portal service worker from the root path so it can control
    the full site scope. Chrome requires a service worker before offering
    the proper PWA 'Install app' prompt rather than just a basic shortcut.
    """
    response = send_from_directory('static', 'sw.js', mimetype='application/javascript')
    response.headers['Service-Worker-Allowed'] = '/'
    response.headers['Cache-Control'] = 'no-cache'
    return response


@app.route('/logout')
def logout():
    username = session.get('username')
    session.clear()
    if username:
        log_activity(username, "Logout")
    return redirect('/')
