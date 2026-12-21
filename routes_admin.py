"""Admin console pages and actions.

Routes are registered on the shared Flask app from portal_core when
appy.py imports this module.
"""
import portal_core
from portal_settings import (
    admin_portal_controls,
    get_admin_overlay_settings,
    get_service_status,
    set_admin_overlay_settings,
    set_service_status,
)
from seasonal_themes import seasonal_catalog
from portal_core import (
    DB_FILE,
    DEFAULT_DNS,
    InvalidToken,
    RESELLER_PANEL_URL,
    RESELLER_PASSWORD,
    RESELLER_USERNAME,
    _spotify_fernet,
    accept_new_line_job,
    accept_renewal_job,
    app,
    datetime,
    encrypt_spotify_password,
    generate_password_hash,
    jsonify,
    log_activity,
    normalize_title,
    os,
    perform_live_channels_sync,
    perform_vod_library_sync,
    random,
    re,
    render_template,
    request,
    requests,
    send_telegram_alert_direct,
    send_telegram_message_to_user,
    session,
    sqlite3,
    string,
    time,
    connect_db,
)


def decrypt_spotify_password(stored_value):
    """Decrypt a stored Spotify password for admin viewing."""
    if not _spotify_fernet:
        return stored_value
    try:
        return _spotify_fernet.decrypt(stored_value.encode()).decode()
    except (InvalidToken, ValueError):
        # Value was stored before encryption was enabled, or the key changed.
        return stored_value


def is_admin():
    """
    Central admin check, using session and environment-based master username.
    NOTE: there is intentionally NO hardcoded fallback username anymore. If
    PORTAL_ADMIN_USER is not set in your environment, nobody can access admin
    routes via username-matching (the is_admin session flag from a genuine
    admin login still works as normal).
    """
    if not session.get('logged_in'):
        return False
    if session.get('is_admin'):
        return True
    secure_admin_username = os.environ.get('PORTAL_ADMIN_USER')
    if not secure_admin_username:
        return False
    current_user = str(session.get('username', '')).lower()
    return current_user == secure_admin_username.lower()


# --- iOS WEB PLAYER ROUTES ---

@app.route('/admin/check_outbound_ip_stability')
def admin_check_outbound_ip_stability():
    """
    Diagnostic: makes two separate outbound HTTP requests and reports the
    IP address Render used for each. If they differ, that confirms Render
    doesn't guarantee a stable outbound IP per app instance - which would
    explain segment fetches getting a 403 from panels that IP-lock their
    HLS chunk URLs to whichever IP first requested the manifest.
    """
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    ips = []
    for _ in range(2):
        try:
            resp = requests.get('https://api.ipify.org?format=json', timeout=8)
            ips.append(resp.json().get('ip'))
        except Exception as e:
            ips.append(f"error: {type(e).__name__}")

    return jsonify({
        'success': True,
        'first_request_ip': ips[0],
        'second_request_ip': ips[1],
        'stable': ips[0] == ips[1]
    })


@app.route('/admin/reply_suggestion/<int:suggestion_id>', methods=['POST'])
def admin_reply_suggestion(suggestion_id):
    """Admin replies to a suggestion."""
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    data = request.json or {}
    reply = (data.get('reply') or '').strip()
    if not reply:
        return jsonify({'success': False, 'message': 'Reply cannot be empty.'}), 400
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT username, suggestion FROM suggestions WHERE id = ?", (suggestion_id,))
            row = cursor.fetchone()
            if not row:
                return jsonify({'success': False, 'message': 'Suggestion not found.'}), 404
            cursor.execute(
                "UPDATE suggestions SET admin_reply = ?, status = 'Replied' WHERE id = ?",
                (reply, suggestion_id)
            )
            conn.commit()
        send_telegram_message_to_user(
            row['username'],
            f"💬 <b>Reply to your suggestion:</b>\n"
            f"<i>\"{row['suggestion'][:80]}{'...' if len(row['suggestion']) > 80 else ''}\"</i>\n\n"
            f"{reply}"
        )
        log_activity(session.get('username', 'admin'), f"Replied to suggestion #{suggestion_id} from {row['username']}")
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/get_suggestions')
def admin_get_suggestions():
    """Return all suggestions for the admin panel."""
    if not is_admin():
        return jsonify([]), 403
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM suggestions ORDER BY created_at DESC")
            return jsonify([dict(r) for r in cursor.fetchall()])
    except Exception as e:
        return jsonify([]), 500


@app.route('/admin/accept_connection_upgrade/<int:job_id>', methods=['POST'])
@app.route('/admin/accept_connection_upgrade/<int:job_id>', methods=['POST'])
def admin_accept_connection_upgrade(job_id):
    """Admin: mark a connection upgrade job as done after applying it on the panel."""
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM connection_upgrade_jobs WHERE id = ?", (job_id,))
            job = cursor.fetchone()
            if not job:
                return jsonify({'success': False, 'message': 'Job not found'}), 404
            cursor.execute("UPDATE connection_upgrade_jobs SET status = 'Done' WHERE id = ?", (job_id,))
            conn.commit()
        send_telegram_message_to_user(
            job['username'],
            "➕ Your extra connection has been added! You can now stream on an additional device."
        )
        log_activity(session.get('username', 'admin'), f"Connection upgrade applied for {job['username']}")
        return jsonify({'success': True, 'message': f"Connection upgrade marked done for {job['username']}"})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500



@app.route('/admin/reassign_referral_friend', methods=['POST'])
def admin_reassign_referral_friend():
    """
    Admin: move ANY portal user under ANY referrer so they appear as a managed friend.
    """
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    data = request.json or {}
    friend_username = (data.get('friend_username') or '').strip()
    new_referrer = (data.get('new_referrer') or '').strip()
    old_referrer = (data.get('old_referrer') or '').strip()

    if not friend_username or not new_referrer:
        return jsonify({
            'success': False,
            'message': 'friend_username and new_referrer are required.'
        }), 400

    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()

            cursor.execute(
                "SELECT username FROM portal_users WHERE LOWER(username) = LOWER(?)",
                (new_referrer.lower(),)
            )
            if not cursor.fetchone():
                return jsonify({
                    'success': False,
                    'message': f"New referrer '{new_referrer}' does not exist as a portal user."
                }), 400

            cursor.execute(
                "SELECT username FROM portal_users WHERE LOWER(username) = LOWER(?)",
                (friend_username.lower(),)
            )
            if not cursor.fetchone():
                return jsonify({
                    'success': False,
                    'message': f"Friend user '{friend_username}' does not exist in portal_users."
                }), 400

            cursor.execute("""
                SELECT id FROM referral_friends
                WHERE LOWER(friend_username) = LOWER(?)
            """, (friend_username.lower(),))
            rows = cursor.fetchall()
            created_new = False
            reassigned = False
            missing_match_message = None

            if not rows:
                cursor.execute("""
                    INSERT INTO referral_friends
                        (referrer_username, friend_username, friend_password, expiry_timestamp)
                    VALUES (?, ?, ?, 0)
                """, (new_referrer, friend_username, 'N/A'))
                conn.commit()
                created_new = True
            else:
                if old_referrer:
                    cursor.execute("""
                        UPDATE referral_friends
                        SET referrer_username = ?
                        WHERE LOWER(friend_username) = LOWER(?)
                          AND LOWER(referrer_username) = LOWER(?)
                    """, (new_referrer, friend_username.lower(), old_referrer.lower()))
                else:
                    cursor.execute("""
                        UPDATE referral_friends
                        SET referrer_username = ?
                        WHERE LOWER(friend_username) = LOWER(?)
                    """, (new_referrer, friend_username.lower()))

                if cursor.rowcount == 0:
                    missing_match_message = (
                        f"Friend '{friend_username}' has referral records, but none under "
                        f"current referrer '{old_referrer}'."
                        if old_referrer else
                        "No matching friend record found to reassign."
                    )
                else:
                    conn.commit()
                    reassigned = True

        if created_new:
            action_msg = f"Created referral_friends row: '{friend_username}' now managed by '{new_referrer}'"
            admin_user = session.get('username', 'admin')
            log_activity(admin_user, action_msg)
            send_telegram_alert_direct(
                f"<b>👥 NEW MANAGED FRIEND LINK</b>\n"
                f"<b>Admin:</b> <code>{admin_user}</code>\n"
                f"<b>Friend:</b> <code>{friend_username}</code>\n"
                f"<b>Referrer:</b> <code>{new_referrer}</code>"
            )
            return jsonify({
                'success': True,
                'message': f"No existing referral record; created new link: '{friend_username}' is now managed by '{new_referrer}'."
            })

        if missing_match_message:
            return jsonify({'success': False, 'message': missing_match_message}), 404

        if reassigned:
            admin_user = session.get('username', 'admin')
            action_msg = (
                f"Reassigned referral friend '{friend_username}' to referrer '{new_referrer}'"
                + (f" (from '{old_referrer}')" if old_referrer else "")
            )
            log_activity(admin_user, action_msg)
            send_telegram_alert_direct(
                f"<b>👥 REFERRAL OWNERSHIP CHANGED</b>\n"
                f"<b>Admin:</b> <code>{admin_user}</code>\n"
                f"<b>Friend:</b> <code>{friend_username}</code>\n"
                f"<b>New Referrer:</b> <code>{new_referrer}</code>\n"
                + (f"<b>Old Referrer:</b> <code>{old_referrer}</code>" if old_referrer else "")
            )

            return jsonify({
                'success': True,
                'message': f"Friend '{friend_username}' is now managed by '{new_referrer}'."
            })
    except Exception as e:
        print("ADMIN REASSIGN REFERRAL ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


# --- ADMIN PANEL & HELPERS ---

def build_admin_todo_list():
    """
    Pulls every outstanding actionable item across the whole admin panel -
    pending renewal jobs, new line jobs, media requests, fault reports,
    Spotify orders awaiting upgrade confirmation, and payments awaiting
    manual completion - into one combined, time-sorted list, so nothing
    needs hunting for across separate cards.
    """
    todo_items = []

    with connect_db(DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        cursor.execute("SELECT * FROM renewal_jobs WHERE status = 'Pending'")
        for row in cursor.fetchall():
            if row['renewal_type'] == 'friend':
                label = f"Renewal - {row['username']} (friend line)"
                detail = f"{row['connections']} connection(s) - £{row['amount']} - referred by {row['referrer_username']}"
            else:
                label = f"Renewal - {row['username']} (own line)"
                detail = f"{row['connections']} connection(s) - £{row['amount']}"
            todo_items.append({
                'kind': 'renewal_job', 'id': row['id'],
                'label': label, 'detail': detail, 'timestamp': row['created_at']
            })

        cursor.execute("SELECT * FROM connection_upgrade_jobs WHERE status = 'Pending'")
        for row in cursor.fetchall():
            todo_items.append({
                'kind': 'connection_upgrade', 'id': row['id'],
                'label': f"Add Connection - {row['username']}",
                'detail': f"£{row['amount']:.2f} paid — add 1 extra simultaneous stream to their line",
                'timestamp': row['created_at']
            })

        cursor.execute("SELECT * FROM new_line_jobs WHERE status = 'Pending'")
        for row in cursor.fetchall():
            todo_items.append({
                'kind': 'new_line_job', 'id': row['id'],
                'label': f"New Line - {row['first_name']} {row['last_name']} ({row['friend_username']})",
                'detail': f"Referred by {row['referrer_username']} - phone {row['phone']}",
                'timestamp': row['created_at']
            })

        cursor.execute("SELECT * FROM requests WHERE status = 'Pending'")
        for row in cursor.fetchall():
            scope = ""
            if row['season_number'] and row['episode_number']:
                scope = f" S{row['season_number']}E{row['episode_number']}"
            elif row['season_number']:
                scope = f" S{row['season_number']}"

            label_prefix = "Media Request"
            detail = f"{row['media_type'].upper()} - requested by {row['username']}"

            # If this was marked as ordered from the supplier more than 14
            # days ago and it's STILL pending, flag it clearly as overdue
            # for a follow-up rather than just a normal new request.
            if row['requested_from_supplier_at']:
                try:
                    ordered_dt = datetime.strptime(row['requested_from_supplier_at'][:19], '%Y-%m-%d %H:%M:%S')
                    days_since_ordered = (datetime.now() - ordered_dt).days
                    if days_since_ordered >= 14:
                        label_prefix = f"⏰ FOLLOW UP ({days_since_ordered}d)"
                        detail += f" - ordered from supplier {row['requested_from_supplier_at']}"
                except (ValueError, TypeError):
                    pass

            todo_items.append({
                'kind': 'request', 'id': row['id'],
                'label': f"{label_prefix} - {row['title']}{scope}",
                'detail': detail,
                'timestamp': row['timestamp']
            })

        cursor.execute("SELECT * FROM channel_reports")
        for row in cursor.fetchall():
            todo_items.append({
                'kind': 'channel_report', 'id': row['id'],
                'label': f"Channel Fault - {row['channel_name']}",
                'detail': f"{row['issue_type']} - reported by {row['username']}",
                'timestamp': row['timestamp']
            })

        cursor.execute("SELECT * FROM vod_reports")
        for row in cursor.fetchall():
            scope = ""
            if row['season_number'] and row['episode_number']:
                scope = f" S{row['season_number']}E{row['episode_number']}"
            elif row['season_number']:
                scope = f" S{row['season_number']}"
            todo_items.append({
                'kind': 'vod_report', 'id': row['id'],
                'label': f"VOD Fault - {row['title']}{scope}",
                'detail': f"{row['issue_type']} - reported by {row['username']}",
                'timestamp': row['timestamp']
            })

        cursor.execute("SELECT * FROM app_reports")
        for row in cursor.fetchall():
            todo_items.append({
                'kind': 'app_report', 'id': row['id'],
                'label': f"App Issue - {row['app_name']}",
                'detail': f"{row['issue_type']} - reported by {row['username']}",
                'timestamp': row['timestamp']
            })

        cursor.execute("SELECT * FROM spotify_orders WHERE status != 'Upgraded'")
        for row in cursor.fetchall():
            todo_items.append({
                'kind': 'spotify_order', 'id': row['id'],
                'label': f"Spotify Upgrade - {row['spotify_username']}",
                'detail': f"Portal user: {row['portal_username']} - £{row['amount']:.2f}",
                'timestamp': row['timestamp']
            })

        # Spotify expiry reminders — upgraded orders expiring within 7 days
        cursor.execute("SELECT * FROM spotify_orders WHERE status = 'Upgraded' AND expiry_date IS NOT NULL")
        for row in cursor.fetchall():
            try:
                exp_dt = datetime.strptime(row['expiry_date'], '%Y-%m-%d')
                days_left = (exp_dt - datetime.now()).days
                if days_left <= 7:
                    urgency = "EXPIRED" if days_left < 0 else f"{days_left}d left"
                    todo_items.append({
                        'kind': 'spotify_expiry', 'id': row['id'],
                        'portal_username': row['portal_username'],
                        'label': f"Spotify Expiry - {row['spotify_username']} ({urgency})",
                        'detail': f"Portal user: {row['portal_username']} - expires {row['expiry_date']}",
                        'timestamp': row['expiry_date']
                    })
            except (ValueError, TypeError):
                pass

        cursor.execute("SELECT * FROM payments WHERE status = 'Pending Manual'")
        for row in cursor.fetchall():
            todo_items.append({
                'kind': 'payment', 'id': row['id'],
                'label': f"Payment Confirmation - {row['username']}",
                'detail': f"Order {row['order_id']} - £{row['amount']}",
                'timestamp': row['timestamp']
            })

        # Expiry reminders: anyone expiring within 7 days gets a reminder
        # to contact them, unless the admin already dismissed it for their
        # CURRENT expiry date (dismissing becomes stale automatically once
        # they actually renew, since expiry_timestamp changes).
        secure_admin_username = (os.environ.get('PORTAL_ADMIN_USER') or '').lower()
        current_ts = int(time.time())
        cursor.execute("SELECT username, expiry_date, expiry_timestamp, expiry_reminder_dismissed_for FROM portal_users")
        for row in cursor.fetchall():
            uname = row['username']
            exp_ts = row['expiry_timestamp'] or 0
            if not uname or exp_ts <= 0:
                continue
            if secure_admin_username and uname.lower() == secure_admin_username:
                continue

            days_left = int((exp_ts - current_ts) / 86400)
            if days_left > 7:
                continue
            if row['expiry_reminder_dismissed_for'] == exp_ts:
                continue

            urgency = "EXPIRED" if days_left < 0 else f"{days_left}d left"
            todo_items.append({
                'kind': 'expiry_reminder', 'id': uname,
                'label': f"Renewal Reminder - {uname} ({urgency})",
                'detail': f"Expires {row['expiry_date']} - contact them to renew",
                'timestamp': row['expiry_date']
            })

    # Pending suggestions
    try:
        cursor.execute("SELECT id, username, suggestion, created_at FROM suggestions WHERE status = 'Pending'")
        for row in cursor.fetchall():
            todo_items.append({
                'kind': 'suggestion', 'id': row['id'],
                'label': f"Suggestion from {row['username']}",
                'detail': row['suggestion'][:80] + ('...' if len(row['suggestion']) > 80 else ''),
                'timestamp': row['created_at']
            })
    except Exception:
        pass

    todo_items.sort(key=lambda x: x['timestamp'] or '')
    return todo_items


def build_client_expiration_list(max_days=31):
    """
    Build the list of portal users expiring within `max_days` days, sourced
    directly from portal_users (the authoritative table for account expiry).
    We previously read this from user_metadata, but that table is only ever
    populated when a user logs in themselves - so any account created
    directly by an admin (via Create Portal User) that hasn't logged in yet
    would silently never show up here. Reading portal_users directly fixes
    that and makes this the real source of truth for both the initial page
    load and the "Sync" button.
    """
    secure_admin_username = (os.environ.get('PORTAL_ADMIN_USER') or '').lower()
    current_timestamp = int(time.time())
    client_expiration_list = []

    with connect_db(DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT username, expiry_date, expiry_timestamp, telegram_chat_id FROM portal_users")
        all_users = cursor.fetchall()

    for user in all_users:
        uname = user['username']
        exp_timestamp = user['expiry_timestamp'] or 0
        readable_date = user['expiry_date']

        if not uname:
            continue
        if secure_admin_username and uname.lower() == secure_admin_username:
            continue
        if exp_timestamp <= 0:
            continue

        days_left = int((exp_timestamp - current_timestamp) / 86400)
        if days_left <= max_days:
            client_expiration_list.append({
                'username': uname,
                'expiry_date': readable_date,
                'days_remaining': days_left,
                'status': 'Expired' if days_left < 0 else 'Active',
                'telegram_linked': bool(user['telegram_chat_id'])
            })

    client_expiration_list.sort(key=lambda x: x['days_remaining'])
    return client_expiration_list


@app.route('/admin')
def admin_panel():
    if not is_admin():
        return "<h3>Access Denied</h3>", 403

    client_expiration_list = build_client_expiration_list()
    admin_todo_list = build_admin_todo_list()

    with connect_db(DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        cursor.execute("SELECT * FROM requests ORDER BY timestamp DESC")
        all_requests = cursor.fetchall()

        cursor.execute("SELECT * FROM payments ORDER BY timestamp DESC")
        all_payments = cursor.fetchall()

        cursor.execute("SELECT * FROM channel_reports ORDER BY timestamp DESC")
        all_reports = cursor.fetchall()

        cursor.execute("SELECT id, username, title, media_type, issue_type, season_number, episode_number FROM vod_reports ORDER BY timestamp DESC")
        all_vod_reports = cursor.fetchall()

        cursor.execute("SELECT * FROM app_reports ORDER BY timestamp DESC")
        all_app_reports = cursor.fetchall()

        # Only the top 10 by balance load by default - the search box
        # covers finding anyone else.
        cursor.execute("""
            SELECT username, (earned_balance - spent_balance) AS active_credit
            FROM referral_wallets
            WHERE (earned_balance - spent_balance) > 0
            ORDER BY active_credit DESC
            LIMIT 10
        """)
        all_wallets = cursor.fetchall()

        cursor.execute("SELECT * FROM portal_users ORDER BY created_at DESC")
        all_portal_users = cursor.fetchall()

        cursor.execute("SELECT COUNT(*) FROM vod_library")
        vod_library_count = cursor.fetchone()[0]

        cursor.execute("SELECT * FROM spotify_orders ORDER BY timestamp DESC")
        spotify_orders = cursor.fetchall()

        cursor.execute("SELECT message FROM announcements WHERE active = 1 ORDER BY created_at DESC LIMIT 1")
        row = cursor.fetchone()
        latest_announcement = row['message'] if row else ''

        cursor.execute("SELECT * FROM activity_log ORDER BY timestamp DESC LIMIT 50")
        activity_rows = cursor.fetchall()

        cursor.execute("SELECT COUNT(*) FROM portal_users")
        stats_total_users = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM portal_users WHERE telegram_chat_id IS NOT NULL")
        stats_telegram_linked = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM payments WHERE timestamp >= datetime('now', '-30 days')")
        stats_renewals_30d = cursor.fetchone()[0]
        cursor.execute("SELECT COALESCE(SUM(amount),0) FROM payments WHERE timestamp >= datetime('now', '-30 days')")
        stats_revenue_30d = float(cursor.fetchone()[0] or 0)
        cursor.execute("SELECT COALESCE(SUM(earned_balance-spent_balance),0) FROM referral_wallets WHERE (earned_balance-spent_balance)>0")
        stats_wallet_outstanding = float(cursor.fetchone()[0] or 0)
        cursor.execute("SELECT COUNT(*) FROM requests WHERE status='Pending'")
        stats_pending_requests = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM spotify_orders WHERE status='Upgraded'")
        stats_active_spotify = cursor.fetchone()[0]
        cursor.execute("""
            SELECT COUNT(*) FROM portal_users WHERE expiry_date IS NOT NULL
            AND date(substr(expiry_date,7,4)||'-'||substr(expiry_date,4,2)||'-'||substr(expiry_date,1,2))
            BETWEEN date('now') AND date('now','+7 days')
        """)
        stats_expiring_soon = cursor.fetchone()[0]

    stats = {
        'total_users': stats_total_users,
        'telegram_linked': stats_telegram_linked,
        'renewals_30d': stats_renewals_30d,
        'revenue_30d': round(stats_revenue_30d, 2),
        'wallet_outstanding': round(stats_wallet_outstanding, 2),
        'pending_requests': stats_pending_requests,
        'active_spotify': stats_active_spotify,
        'expiring_soon': stats_expiring_soon,
    }

    return render_template(
        'admin.html',
        requests=all_requests,
        payment_logs=all_payments,
        channel_reports=all_reports,
        vod_reports=all_vod_reports,
        app_reports=all_app_reports,
        wallets=all_wallets,
        portal_users=all_portal_users,
        vod_library_count=vod_library_count,
        client_expiration_list=client_expiration_list,
        admin_todo_list=admin_todo_list,
        spotify_orders=spotify_orders,
        latest_announcement=latest_announcement,
        activity_rows=activity_rows,
        stats=stats,
        portal_controls=admin_portal_controls(DB_FILE),
        seasonal_catalog=seasonal_catalog(),
        admin_overlay=get_admin_overlay_settings(DB_FILE),
        service_status=get_service_status(DB_FILE),
    )


@app.route('/admin/set_seasonal_overlay', methods=['POST'])
def admin_set_seasonal_overlay():
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    data = request.json or {}
    overlay, error = set_admin_overlay_settings(
        DB_FILE,
        data.get('overlay_mode') or data.get('mode'),
        data.get('overlay_season') or data.get('season'),
    )
    if error:
        return jsonify({'success': False, 'message': error}), 400
    log_activity(session.get('username'), f"Set site seasonal overlay to {overlay.get('overlay_mode')}")
    return jsonify({'success': True, 'overlay': overlay})


@app.route('/admin/set_service_status', methods=['POST'])
def admin_set_service_status():
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    data = request.json or {}
    status, error = set_service_status(
        DB_FILE,
        data.get('status'),
        data.get('note') if 'note' in data else data.get('message'),
    )
    if error:
        return jsonify({'success': False, 'message': error}), 400
    log_activity(session.get('username'), f"Set service status to {status.get('status')}")
    return jsonify({'success': True, 'service_status': status})


@app.route('/admin/set_announcement', methods=['POST'])
def set_announcement():
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    data = request.json or {}
    msg = (data.get('message') or '').strip()
    if not msg:
        return jsonify({'success': False, 'message': 'Message is required.'}), 400

    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE announcements SET active = 0")
            cursor.execute("INSERT INTO announcements (message, active) VALUES (?, 1)", (msg,))
            conn.commit()
        return jsonify({'success': True, 'message': 'Announcement updated.'})
    except Exception as e:
        print("SET_ANNOUNCEMENT ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/sync_live_panel_expirations', methods=['POST'])
def sync_live_panel_expirations():
    """
    Recalculate the client expiration matrix directly from portal_users (the
    real source of truth for expiry dates) and return it fresh.

    NOTE: this does NOT call your actual external IPTV reseller panel -
    RESELLER_PANEL_URL / RESELLER_USERNAME / RESELLER_PASSWORD are still
    unused, since that reseller panel's API isn't something this app has
    access to or details about. What this DOES do is guarantee the matrix
    you see always reflects the current, real portal_users table rather
    than a potentially stale/missing cache - so pressing "Sync" always
    gives you an accurate, up-to-the-second list of who's expiring soon.
    """
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    try:
        client_expiration_list = build_client_expiration_list()
        return jsonify({
            'success': True,
            'message': f"Refreshed - {len(client_expiration_list)} client(s) expiring within 31 days.",
            'clients': client_expiration_list
        })
    except Exception as e:
        print("SYNC_LIVE_PANEL_EXPIRATIONS ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/update_request_status_by_admin/<int:req_id>', methods=['POST'])
def update_request_status_by_admin(req_id):
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()

            cursor.execute('SELECT username, title FROM requests WHERE id = ?', (req_id,))
            req_row = cursor.fetchone()

            cursor.execute(
                "UPDATE requests SET status = ?, completed_at = CURRENT_TIMESTAMP WHERE id = ?",
                ('Completed', req_id)
            )
            if cursor.rowcount == 0:
                return jsonify({'success': False, 'message': 'Request not found.'}), 404
            conn.commit()

        if req_row:
            send_telegram_message_to_user(
                req_row['username'],
                f"🎉 Good news! Your request for \"{req_row['title']}\" has been added to the system."
            )

        return jsonify({'success': True})
    except Exception as e:
        print("UPDATE_REQUEST_STATUS ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/delete_request/<int:req_id>', methods=['POST'])
def admin_delete_request(req_id):
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()

            cursor.execute('SELECT username, title FROM requests WHERE id = ?', (req_id,))
            req_row = cursor.fetchone()

            cursor.execute('DELETE FROM requests WHERE id = ?', (req_id,))
            if cursor.rowcount == 0:
                return jsonify({'success': False, 'message': 'Request not found.'}), 404
            conn.commit()

        if req_row:
            pass  # No notification sent to user on deletion

        return jsonify({'success': True})
    except Exception as e:
        print("DELETE_REQUEST ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/mark_request_ordered/<int:req_id>', methods=['POST'])
def admin_mark_request_ordered(req_id):
    """
    Admin: mark that this request has actually been ordered from your
    content supplier. This starts the 14-day follow-up reminder clock in
    the To-Do list, rather than counting from the moment the user
    originally asked for it.
    """
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE requests SET requested_from_supplier_at = CURRENT_TIMESTAMP WHERE id = ?",
                (req_id,)
            )
            if cursor.rowcount == 0:
                return jsonify({'success': False, 'message': 'Request not found.'}), 404
            conn.commit()
        return jsonify({'success': True, 'message': 'Marked as ordered from supplier.'})
    except Exception as e:
        print("ADMIN_MARK_REQUEST_ORDERED ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/delete_channel_report_by_admin/<int:report_id>', methods=['POST'])
def delete_channel_report_by_admin(report_id):
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()

            cursor.execute('SELECT username, channel_name FROM channel_reports WHERE id = ?', (report_id,))
            report_row = cursor.fetchone()

            cursor.execute('DELETE FROM channel_reports WHERE id = ?', (report_id,))
            if cursor.rowcount == 0:
                return jsonify({'success': False, 'message': 'Report not found.'}), 404
            conn.commit()

        if report_row:
            send_telegram_message_to_user(
                report_row['username'],
                f"✅ Your channel fault report for \"{report_row['channel_name']}\" has been fixed."
            )

        return jsonify({'success': True})
    except Exception as e:
        print("DELETE_CHANNEL_REPORT ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/delete_vod_report_by_admin/<int:report_id>', methods=['POST'])
def delete_vod_report_by_admin(report_id):
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()

            cursor.execute('SELECT username, title FROM vod_reports WHERE id = ?', (report_id,))
            report_row = cursor.fetchone()

            cursor.execute('DELETE FROM vod_reports WHERE id = ?', (report_id,))
            if cursor.rowcount == 0:
                return jsonify({'success': False, 'message': 'Report not found.'}), 404
            conn.commit()

        if report_row:
            send_telegram_message_to_user(
                report_row['username'],
                f"✅ Your VOD fault report for \"{report_row['title']}\" has been fixed."
            )

        return jsonify({'success': True})
    except Exception as e:
        print("DELETE_VOD_REPORT ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/delete_app_report_by_admin/<int:report_id>', methods=['POST'])
def delete_app_report_by_admin(report_id):
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()

            cursor.execute('SELECT username, app_name FROM app_reports WHERE id = ?', (report_id,))
            report_row = cursor.fetchone()

            cursor.execute('DELETE FROM app_reports WHERE id = ?', (report_id,))
            if cursor.rowcount == 0:
                return jsonify({'success': False, 'message': 'Report not found.'}), 404
            conn.commit()

        if report_row:
            send_telegram_message_to_user(
                report_row['username'],
                f"✅ Your app issue report ({report_row['app_name']}) has been resolved."
            )

        return jsonify({'success': True})
    except Exception as e:
        print("DELETE_APP_REPORT ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/adjust_user_credit', methods=['POST'])
def adjust_user_credit():
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    data = request.json or {}
    username = (data.get('target_username') or '').strip()
    amount_str = (data.get('amount') or '').strip()

    if not username or not amount_str:
        return jsonify({'success': False, 'message': 'Username and amount are required.'}), 400

    try:
        amount_val = float(amount_str)
    except ValueError:
        return jsonify({'success': False, 'message': 'Invalid amount value.'}), 400

    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO referral_wallets (username, earned_balance, spent_balance)
                VALUES (?, ?, 0.0)
                ON CONFLICT(username) DO UPDATE SET
                    earned_balance = earned_balance + ?
            ''', (username, amount_val, amount_val))
            conn.commit()

        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Manual wallet credit +£{amount_val:.2f} to {username}")

        send_telegram_message_to_user(
            username,
            f"💰 £{amount_val:.2f} has been added to your referral wallet."
        )

        return jsonify({'success': True, 'message': f"Credited £{amount_val:.2f} to {username}'s wallet."})
    except Exception as e:
        print("ADJUST_USER_CREDIT ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/bulk_credit_all_users', methods=['POST'])
def bulk_credit_all_users():
    """
    Admin: credit every registered portal user's wallet by the same amount
    in one go (e.g. a promotional credit or apology credit) - separate from
    the single-user credit tool above since crediting everyone at once is a
    much bigger action and deserves its own explicit confirmation.
    """
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    data = request.json or {}
    amount_str = (data.get('amount') or '').strip()

    if not amount_str:
        return jsonify({'success': False, 'message': 'Amount is required.'}), 400

    try:
        amount_val = float(amount_str)
    except ValueError:
        return jsonify({'success': False, 'message': 'Invalid amount value.'}), 400

    if amount_val <= 0:
        return jsonify({'success': False, 'message': 'Amount must be greater than zero.'}), 400

    secure_admin_username = (os.environ.get('PORTAL_ADMIN_USER') or '').lower()

    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT username FROM portal_users")
            all_usernames = [row['username'] for row in cursor.fetchall() if row['username']]

        credited_usernames = []
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            for uname in all_usernames:
                if secure_admin_username and uname.lower() == secure_admin_username:
                    continue
                cursor.execute('''
                    INSERT INTO referral_wallets (username, earned_balance, spent_balance)
                    VALUES (?, ?, 0.0)
                    ON CONFLICT(username) DO UPDATE SET
                        earned_balance = earned_balance + ?
                ''', (uname, amount_val, amount_val))
                credited_usernames.append(uname)
            conn.commit()

        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Bulk wallet credit +£{amount_val:.2f} to {len(credited_usernames)} user(s)")

        for uname in credited_usernames:
            send_telegram_message_to_user(
                uname,
                f"💰 £{amount_val:.2f} has been added to your referral wallet."
            )

        send_telegram_alert_direct(
            f"<b>💰 BULK WALLET CREDIT ISSUED</b>\n"
            f"<b>Amount:</b> £{amount_val:.2f} per user\n"
            f"<b>Users credited:</b> {len(credited_usernames)}\n"
            f"<b>Issued by:</b> <code>{admin_user}</code>"
        )

        return jsonify({
            'success': True,
            'message': f"Credited £{amount_val:.2f} to {len(credited_usernames)} user(s)."
        })
    except Exception as e:
        print("BULK_CREDIT_ALL_USERS ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/create_portal_user', methods=['POST'])
def create_portal_user():
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    data = request.json or {}
    username = (data.get('username') or '').strip()
    password = (data.get('password') or '').strip()
    expiry_date_str = (data.get('expiry_date') or '').strip()

    if not username or not password or not expiry_date_str:
        return jsonify({'success': False, 'message': 'username, password, expiry_date required.'}), 400

    try:
        expiry_dt = datetime.strptime(expiry_date_str, '%Y-%m-%d')
        expiry_ts = int(expiry_dt.timestamp())
    except ValueError:
        return jsonify({'success': False, 'message': 'Expiry date must be YYYY-MM-DD.'}), 400

    try:
        hashed = generate_password_hash(password)
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO portal_users (username, password, expiry_date, expiry_timestamp)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(username) DO UPDATE SET
                    password = excluded.password,
                    expiry_date = excluded.expiry_date,
                    expiry_timestamp = excluded.expiry_timestamp
            ''', (username, hashed, expiry_date_str, expiry_ts))
            conn.commit()

        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Created/updated portal user {username}")

        return jsonify({'success': True, 'message': f"Portal user '{username}' saved."})
    except Exception as e:
        print("CREATE_PORTAL_USER ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/delete_portal_user/<username>', methods=['POST'])
def delete_portal_user(username):
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    try:
        # Notify BEFORE deleting - once the row is gone, there's no way to
        # look up their linked telegram_chat_id anymore.
        send_telegram_message_to_user(
            username,
            "⚠️ Your portal account has been removed by the admin."
        )

        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM portal_users WHERE LOWER(username) = LOWER(?)', (username,))
            if cursor.rowcount == 0:
                return jsonify({'success': False, 'message': 'User not found.'}), 404
            conn.commit()

        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Deleted portal user {username}")

        return jsonify({'success': True})
    except Exception as e:
        print("DELETE_PORTAL_USER ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/reset_portal_user_password', methods=['POST'])
def reset_portal_user_password():
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    data = request.json or {}
    username = (data.get('username') or '').strip()
    if not username:
        return jsonify({'success': False, 'message': 'Username required.'}), 400

    new_plain = ''.join(random.choices(string.ascii_letters + string.digits, k=10))
    hashed = generate_password_hash(new_plain)

    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                'UPDATE portal_users SET password = ? WHERE LOWER(username) = LOWER(?)',
                (hashed, username.lower())
            )
            if cursor.rowcount == 0:
                return jsonify({'success': False, 'message': 'User not found.'}), 404
            conn.commit()

        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Reset portal password for {username}")

        # Deliberately does NOT send the actual new password over Telegram -
        # only the admin panel shows it, for the admin to pass on securely.
        send_telegram_message_to_user(
            username,
            "🔑 Your password has been reset by the admin. Contact them to get your new password."
        )

        return jsonify({'success': True, 'new_password': new_plain})
    except Exception as e:
        print("RESET_PORTAL_PW ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/amend_user_expiry', methods=['POST'])
def amend_user_expiry():
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    data = request.json or {}
    username = (data.get('username') or '').strip()
    expiry_date_str = (data.get('expiry_date') or '').strip()

    if not username or not expiry_date_str:
        return jsonify({'success': False, 'message': 'username and expiry_date required.'}), 400

    try:
        expiry_dt = datetime.strptime(expiry_date_str, '%Y-%m-%d')
        expiry_ts = int(expiry_dt.timestamp())
    except ValueError:
        return jsonify({'success': False, 'message': 'Expiry date must be YYYY-MM-DD.'}), 400

    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                UPDATE portal_users
                SET expiry_date = ?, expiry_timestamp = ?
                WHERE LOWER(username) = LOWER(?)
            ''', (expiry_date_str, expiry_ts, username.lower()))
            if cursor.rowcount == 0:
                return jsonify({'success': False, 'message': 'Portal user not found.'}), 404
            conn.commit()

        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Adjusted expiry for {username} to {expiry_date_str}")

        send_telegram_message_to_user(
            username,
            f"📅 Your account expiry has been updated to {expiry_date_str}."
        )

        return jsonify({'success': True, 'message': f"Expiry for '{username}' set to {expiry_date_str}."})
    except Exception as e:
        print("AMEND_USER_EXPIRY ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/add_live_channel', methods=['POST'])
def add_live_channel():
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    data = request.json or {}
    name = (data.get('name') or '').strip()
    stream_id = (data.get('stream_id') or '').strip()
    logo_url = (data.get('logo_url') or '').strip()
    if not name or not stream_id:
        return jsonify({'success': False, 'message': 'Name and stream_id are required.'}), 400

    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO live_channels (stream_id, name, logo_url)
                VALUES (?, ?, ?)
                ON CONFLICT(stream_id) DO UPDATE SET
                    name = excluded.name,
                    logo_url = excluded.logo_url
            ''', (stream_id, name, logo_url or None))
            conn.commit()
        return jsonify({'success': True, 'message': 'Channel saved.'})
    except Exception as e:
        print("ADD_LIVE_CHANNEL ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/delete_live_channel/<stream_id>', methods=['POST'])
def delete_live_channel(stream_id):
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM live_channels WHERE stream_id = ?', (stream_id,))
            if cursor.rowcount == 0:
                return jsonify({'success': False, 'message': 'Channel not found.'}), 404
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        print("DELETE_LIVE_CHANNEL ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


# --- VOD LIBRARY: MANUALLY-MAINTAINED "ALREADY ON THE SYSTEM" CATALOG ---
# There's no API access to the actual IPTV reseller panel, so this catalog
# is built by the admin (pasting in titles that are already available) and
# used to flag matches when users search to submit a request.

@app.route('/admin/search_vod_library')
def admin_search_vod_library():
    """Search the local VOD library catalog - used by the admin panel to
    check whether something is already on the system. Search-only: an
    empty query returns nothing rather than a default browse-all list."""
    if not is_admin():
        return jsonify([]), 403

    q = (request.args.get('q') or '').strip()
    if not q:
        return jsonify([])

    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            like = f"%{q}%"
            cursor.execute("""
                SELECT id, title, media_type, year, added_at
                FROM vod_library
                WHERE title LIKE ?
                ORDER BY title ASC
                LIMIT 200
            """, (like,))
            rows = cursor.fetchall()
        return jsonify([dict(r) for r in rows])
    except Exception as e:
        print("ADMIN_SEARCH_VOD_LIBRARY ERROR:", e)
        return jsonify([]), 500


@app.route('/admin/import_vod_library', methods=['POST'])
def admin_import_vod_library():
    """
    Bulk-import a pasted list of titles into the VOD library.
    Expects JSON: { "media_type": "movie"|"tv", "titles_text": "one title per line" }
    Lines can optionally end with a year in parentheses, e.g. "Gladiator (2000)"
    - the year is parsed out and stored separately, but matching is by title only.
    """
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    data = request.json or {}
    media_type = (data.get('media_type') or '').strip().lower()
    titles_text = data.get('titles_text') or ''

    if media_type not in ('movie', 'tv'):
        return jsonify({'success': False, 'message': "media_type must be 'movie' or 'tv'."}), 400

    lines = [line.strip() for line in titles_text.splitlines() if line.strip()]
    if not lines:
        return jsonify({'success': False, 'message': 'No titles provided.'}), 400

    year_pattern = re.compile(r'^(.*?)\s*\((\d{4})\)\s*$')

    added = 0
    skipped_duplicates = 0

    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            for line in lines:
                match = year_pattern.match(line)
                if match:
                    title = match.group(1).strip()
                    year = match.group(2).strip()
                else:
                    title = line
                    year = None

                if not title:
                    continue

                norm = normalize_title(title)

                cursor.execute(
                    "SELECT id FROM vod_library WHERE normalized_title = ? AND media_type = ?",
                    (norm, media_type)
                )
                already_existed = cursor.fetchone() is not None

                cursor.execute('''
                    INSERT INTO vod_library (title, normalized_title, media_type, year)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(normalized_title, media_type) DO UPDATE SET
                        title = excluded.title,
                        year = excluded.year
                ''', (title, norm, media_type, year))

                if already_existed:
                    skipped_duplicates += 1
                else:
                    added += 1

            conn.commit()

        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Imported {added} new VOD library entries, updated {skipped_duplicates} existing ({media_type})")

        return jsonify({
            'success': True,
            'message': f"Imported {len(lines)} line(s): {added} new, {skipped_duplicates} already existed (refreshed)."
        })
    except Exception as e:
        print("ADMIN_IMPORT_VOD_LIBRARY ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/delete_vod_library_entry/<int:entry_id>', methods=['POST'])
def admin_delete_vod_library_entry(entry_id):
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM vod_library WHERE id = ?', (entry_id,))
            if cursor.rowcount == 0:
                return jsonify({'success': False, 'message': 'Entry not found.'}), 404
            conn.commit()
        return jsonify({'success': True})
    except Exception as e:
        print("ADMIN_DELETE_VOD_LIBRARY_ENTRY ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/sync_vod_library_from_panel', methods=['POST'])
def admin_sync_vod_library_from_panel():
    """
    Pull the REAL movie and series list from your IPTV reseller panel via
    the Xtream Codes API (the same API TiviMate/IPTV Smarters use when you
    log a device in) and use it to populate/refresh the VOD library catalog.

    This can take a while for large libraries (some panels have tens of
    thousands of VOD entries) - if your hosting platform has a request
    timeout shorter than this takes, the sync may get cut off. If that
    happens repeatedly, consider raising your gunicorn worker timeout
    (e.g. add `--timeout 120` to your start command on Render).

    Note: this now also runs automatically every 3 days in the background
    (see auto_sync_loop()) - this button is for triggering an on-demand
    refresh in between those automatic runs.
    """
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    # Both syncs use a customer login (get_epg_credentials) against the
    # customer panel, so the reseller login isn't needed here. If no customer
    # login is saved yet, the sync raises a RuntimeError with a clear message.

    try:
        stats = perform_vod_library_sync()

        admin_user = session.get('username', 'admin')
        log_activity(
            admin_user,
            f"Synced VOD library from IPTV panel: "
            f"{stats['movies_added']} new movies ({stats['movies_updated']} refreshed), "
            f"{stats['series_added']} new series ({stats['series_updated']} refreshed), "
            f"{stats['requests_auto_matched']} pending request(s) auto-matched"
        )

        return jsonify({
            'success': True,
            'message': (
                f"Synced from your panel: {stats['movies_added']} new movies "
                f"({stats['movies_updated']} already catalogued, refreshed), "
                f"{stats['series_added']} new series ({stats['series_updated']} already catalogued, refreshed). "
                f"{stats['requests_auto_matched']} pending request(s) auto-matched and marked added."
            )
        })
    except RuntimeError as e:
        # This message is always safe to print/show - fetch_xtream_api()
        # never lets credentials reach this exception.
        print("SYNC_VOD_LIBRARY_FROM_PANEL ERROR:", str(e))
        return jsonify({'success': False, 'message': str(e)}), 502
    except requests.exceptions.RequestException:
        print("SYNC_VOD_LIBRARY_FROM_PANEL NETWORK ERROR: connection failed")
        return jsonify({'success': False, 'message': "Could not reach your IPTV panel."}), 502
    except Exception as e:
        print("SYNC_VOD_LIBRARY_FROM_PANEL UNEXPECTED ERROR:", type(e).__name__)
        return jsonify({'success': False, 'message': "An unexpected error occurred during sync."}), 500


@app.route('/admin/sync_live_channels_from_panel', methods=['POST'])
def admin_sync_live_channels_from_panel():
    """
    Pull the REAL live channel list from your IPTV reseller panel via the
    Xtream Codes API (action=get_live_streams) and use it to fully replace
    the live_channels table - this is what people search against when
    reporting a channel fault, so it needs to reflect what's actually live
    on the panel rather than a static placeholder list.

    This does a full replace (clears old entries, inserts fresh ones) rather
    than merging, since the old static UK channel list has been retired in
    favor of this real sync. The replace only happens after a successful,
    non-empty response from the panel, so a failed/empty API call can't
    wipe out your existing channel list.

    Note: this now also runs automatically every 3 days in the background
    (see auto_sync_loop()) - this button is for triggering an on-demand
    refresh in between those automatic runs.
    """
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    # Both syncs use a customer login (get_epg_credentials) against the
    # customer panel, so the reseller login isn't needed here. If no customer
    # login is saved yet, the sync raises a RuntimeError with a clear message.

    try:
        stats = perform_live_channels_sync()

        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Synced live channels from IPTV panel: {stats['channel_count']} channels")

        return jsonify({
            'success': True,
            'message': f"Synced {stats['channel_count']} live channels from your panel."
        })
    except RuntimeError as e:
        # Safe to print/show - fetch_xtream_api() never lets credentials
        # reach this exception.
        print("SYNC_LIVE_CHANNELS_FROM_PANEL ERROR:", str(e))
        return jsonify({'success': False, 'message': str(e)}), 502
    except requests.exceptions.RequestException:
        print("SYNC_LIVE_CHANNELS_FROM_PANEL NETWORK ERROR: connection failed")
        return jsonify({'success': False, 'message': "Could not reach your IPTV panel."}), 502
    except Exception as e:
        print("SYNC_LIVE_CHANNELS_FROM_PANEL UNEXPECTED ERROR:", type(e).__name__)
        return jsonify({'success': False, 'message': "An unexpected error occurred during sync."}), 500


@app.route('/admin/get_panel_users')
def admin_get_panel_users():
    """Fetch all user accounts from the IPTV panel reseller API."""
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    if not RESELLER_USERNAME or not RESELLER_PASSWORD:
        return jsonify({'success': False, 'message': 'RESELLER_USER/RESELLER_PASS not configured.'}), 400

    try:
        # Try all known panel URL + endpoint combinations
        base_urls = [
            RESELLER_PANEL_URL.rstrip('/'),
            DEFAULT_DNS.rstrip('/'),
        ]
        attempts = []
        for base in base_urls:
            for path in ['/api.php', '/streaming/api.php']:
                for action in ['get_lines', 'get_users', 'getlines']:
                    attempts.append((f"{base}{path}", action))

        data = None
        for url, action in attempts:
            try:
                r = requests.get(url, params={
                    'action': action,
                    'username': RESELLER_USERNAME,
                    'password': RESELLER_PASSWORD,
                }, timeout=10)
                print(f"PANEL_USERS: {url} action={action} -> HTTP {r.status_code} len={len(r.text)}", flush=True)
                if r.status_code != 200:
                    continue
                try:
                    parsed = r.json()
                except Exception:
                    print(f"PANEL_USERS: non-JSON: {r.text[:200]}", flush=True)
                    continue

                # Check if it looks like user data
                if isinstance(parsed, list) and len(parsed) > 0 and isinstance(parsed[0], dict):
                    if 'username' in parsed[0] or 'user' in parsed[0]:
                        data = parsed
                        print(f"PANEL_USERS: SUCCESS via {url} action={action}, {len(data)} users", flush=True)
                        break
                elif isinstance(parsed, dict):
                    print(f"PANEL_USERS: dict keys={list(parsed.keys())}", flush=True)
                    for key in ['lines', 'users', 'data', 'result', 'output']:
                        if key in parsed and isinstance(parsed[key], list) and parsed[key]:
                            data = parsed[key]
                            print(f"PANEL_USERS: SUCCESS via {url} action={action} key={key}, {len(data)} users", flush=True)
                            break
                    if data:
                        break
            except requests.exceptions.RequestException as e:
                print(f"PANEL_USERS: {url} connection error: {type(e).__name__}", flush=True)
                continue
            if data:
                break

        if not data:
            return jsonify({
                'success': False,
                'message': 'Could not retrieve users from panel. Check Render logs for details — the panel API endpoint may need to be confirmed with your panel provider.'
            }), 502

        # Get portal usernames for cross-reference
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT LOWER(username) FROM portal_users")
            portal_users_set = {row[0] for row in cursor.fetchall()}

        result = []
        for u in data:
            username = u.get('username') or u.get('user', '')
            result.append({
                'username': username,
                'password': u.get('password') or u.get('pass', ''),
                'expiry': u.get('exp_date') or u.get('expiry_date') or u.get('expiry') or '',
                'connections': u.get('max_connections') or u.get('connections') or 1,
                'status': u.get('status', 'Active'),
                'in_portal': username.lower() in portal_users_set,
            })

        result.sort(key=lambda x: x['username'].lower())
        return jsonify({'success': True, 'users': result, 'count': len(result)})

    except Exception as e:
        print(f"ADMIN_GET_PANEL_USERS ERROR: {type(e).__name__}: {e}", flush=True)
        return jsonify({'success': False, 'message': f'Error: {type(e).__name__}'}), 500


@app.route('/complete_manual_renewal/<int:payment_id>', methods=['POST'])
def complete_manual_renewal(payment_id):
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()

            cursor.execute('SELECT username FROM payments WHERE id = ?', (payment_id,))
            payment_row = cursor.fetchone()

            cursor.execute('UPDATE payments SET status = ? WHERE id = ?', ('Completed', payment_id))
            if cursor.rowcount == 0:
                return jsonify({'success': False, 'message': 'Payment record not found.'}), 404
            conn.commit()

        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Marked manual renewal payment {payment_id} as Completed")

        if payment_row:
            send_telegram_message_to_user(
                payment_row['username'],
                "✅ Your payment has been confirmed and processed."
            )

        return jsonify({'success': True})
    except Exception as e:
        print("COMPLETE_MANUAL_RENEWAL ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/accept_renewal_job/<int:job_id>', methods=['POST'])
def admin_accept_renewal_job(job_id):
    """
    Admin: accept a pending renewal job. This is the actual "I've extended
    this line on the real panel" confirmation - it adds 365 days to whatever
    the account's expiry already was (matching how the reseller panel
    itself renews a line) and updates portal_users (and referral_friends,
    for friend renewals) to match.
    """
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    try:
        success, result = accept_renewal_job(job_id)
        if not success:
            return jsonify({'success': False, 'message': result}), 400

        admin_user = session.get('username', 'admin')
        log_activity(
            admin_user,
            f"Accepted renewal job #{job_id}: {result['username']} extended from "
            f"{result['previous_expiry_date']} to {result['new_expiry_date']}"
        )

        send_telegram_message_to_user(
            result['username'],
            f"✅ Your line has been renewed! New expiry date: {result['new_expiry_date']}."
        )

        return jsonify({
            'success': True,
            'message': (
                f"{result['username']}'s line extended: "
                f"{result['previous_expiry_date']} → {result['new_expiry_date']}."
            )
        })
    except Exception as e:
        print("ADMIN_ACCEPT_RENEWAL_JOB ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/accept_new_line_job/<int:job_id>', methods=['POST'])
def admin_accept_new_line_job(job_id):
    """
    Admin: accept a pending new-line job. This is the actual "I've created
    this line on the real panel" confirmation - only now does the local
    portal account actually get created, using the username/password that
    were generated and shown to the referrer when they first paid.
    """
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    try:
        success, result = accept_new_line_job(job_id)
        if not success:
            return jsonify({'success': False, 'message': result}), 400

        admin_user = session.get('username', 'admin')
        log_activity(
            admin_user,
            f"Accepted new line job #{job_id}: created portal account for "
            f"'{result['friend_username']}' (referred by {result['referrer_username']})"
        )

        send_telegram_alert_direct(
            f"<b>✅ NEW FRIEND LINE SET UP</b>\n"
            f"<b>Friend:</b> <code>{result['friend_username']}</code>\n"
            f"<b>Referrer:</b> <code>{result['referrer_username']}</code>\n"
            f"<b>Confirmed by:</b> <code>{admin_user}</code>"
        )

        # The friend's account was only just created this instant, so they
        # haven't had any chance to link their Telegram yet - notify the
        # referrer instead, since they're the one with an existing account.
        send_telegram_message_to_user(
            result['referrer_username'],
            f"✅ Your friend's line for \"{result['friend_username']}\" is now set up and ready to use."
        )

        return jsonify({
            'success': True,
            'message': f"Portal account created for '{result['friend_username']}'."
        })
    except Exception as e:
        print("ADMIN_ACCEPT_NEW_LINE_JOB ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/reveal_spotify_password/<int:order_id>')
def reveal_spotify_password(order_id):
    """
    Admin-only: decrypt and return the Spotify password for a specific order,
    on demand. This keeps the password out of the page's normal HTML/network
    response until an admin explicitly asks for it.
    """
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT spotify_password FROM spotify_orders WHERE id = ?", (order_id,))
            row = cursor.fetchone()

        if not row:
            return jsonify({'success': False, 'message': 'Order not found.'}), 404

        plain_password = decrypt_spotify_password(row['spotify_password'])

        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Viewed Spotify password for order #{order_id}")

        return jsonify({'success': True, 'password': plain_password})
    except Exception as e:
        print("REVEAL_SPOTIFY_PASSWORD ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/mark_spotify_order_upgraded/<int:order_id>', methods=['POST'])
def admin_mark_spotify_order_upgraded(order_id):
    """
    Admin: acknowledge that a Spotify account has actually been upgraded
    (done by hand on Spotify's side). Marks the order as Upgraded and sends
    a Telegram confirmation.
    """
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()

            cursor.execute(
                "SELECT portal_username, spotify_username, status FROM spotify_orders WHERE id = ?",
                (order_id,)
            )
            order = cursor.fetchone()
            if not order:
                return jsonify({'success': False, 'message': 'Spotify order not found.'}), 404
            if order['status'] == 'Upgraded':
                return jsonify({'success': False, 'message': 'This order is already marked as upgraded.'}), 400

            cursor.execute(
                "UPDATE spotify_orders SET status = 'Upgraded' WHERE id = ?",
                (order_id,)
            )
            conn.commit()

        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Marked Spotify order #{order_id} as upgraded ({order['spotify_username']})")

        send_telegram_alert_direct(
            f"<b>🎵 SPOTIFY UPGRADE COMPLETED</b>\n"
            f"<b>Portal User:</b> <code>{order['portal_username']}</code>\n"
            f"<b>Spotify User:</b> <code>{order['spotify_username']}</code>\n"
            f"<b>Confirmed by:</b> <code>{admin_user}</code>"
        )

        send_telegram_message_to_user(
            order['portal_username'],
            "🎵 Your Spotify account has been upgraded!"
        )

        return jsonify({'success': True, 'message': f"Order #{order_id} marked as upgraded."})
    except Exception as e:
        print("ADMIN_MARK_SPOTIFY_ORDER_UPGRADED ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/spotify_change_password/<int:order_id>', methods=['POST'])
def admin_spotify_change_password(order_id):
    """Admin: update the stored Spotify password for an existing order."""
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    data = request.json or {}
    new_password = (data.get('new_password') or '').strip()
    if not new_password:
        return jsonify({'success': False, 'message': 'New password is required.'}), 400
    try:
        encrypted = encrypt_spotify_password(new_password)
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT portal_username, spotify_username FROM spotify_orders WHERE id = ?", (order_id,))
            order = cursor.fetchone()
            if not order:
                return jsonify({'success': False, 'message': 'Order not found.'}), 404
            cursor.execute(
                "UPDATE spotify_orders SET spotify_password = ? WHERE id = ?",
                (encrypted, order_id)
            )
            conn.commit()
        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Changed Spotify password for order #{order_id} ({order['spotify_username']})")
        send_telegram_message_to_user(
            order['portal_username'],
            "🎵 Your Spotify account password has been updated."
        )
        return jsonify({'success': True, 'message': 'Password updated.'})
    except Exception as e:
        print("ADMIN_SPOTIFY_CHANGE_PASSWORD ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/spotify_amend_expiry/<int:order_id>', methods=['POST'])
def admin_spotify_amend_expiry(order_id):
    """Admin: set or update the Spotify subscription expiry date."""
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    data = request.json or {}
    expiry_date = (data.get('expiry_date') or '').strip()
    if not expiry_date:
        return jsonify({'success': False, 'message': 'Expiry date is required.'}), 400
    try:
        datetime.strptime(expiry_date, '%Y-%m-%d')
    except ValueError:
        return jsonify({'success': False, 'message': 'Invalid date format — use YYYY-MM-DD.'}), 400
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT portal_username, spotify_username FROM spotify_orders WHERE id = ?", (order_id,))
            order = cursor.fetchone()
            if not order:
                return jsonify({'success': False, 'message': 'Order not found.'}), 404
            cursor.execute(
                "UPDATE spotify_orders SET expiry_date = ? WHERE id = ?",
                (expiry_date, order_id)
            )
            conn.commit()
        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Set Spotify expiry for order #{order_id} to {expiry_date}")
        send_telegram_message_to_user(
            order['portal_username'],
            f"🎵 Your Spotify subscription expiry has been updated to {expiry_date}."
        )
        return jsonify({'success': True, 'message': f'Expiry set to {expiry_date}.'})
    except Exception as e:
        print("ADMIN_SPOTIFY_AMEND_EXPIRY ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/spotify_add_user/<int:order_id>', methods=['POST'])
def admin_spotify_add_user(order_id):
    """Admin: record that a new email/slot has been added to this Spotify order."""
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    data = request.json or {}
    new_email = (data.get('new_email') or '').strip()
    if not new_email:
        return jsonify({'success': False, 'message': 'Email/username is required.'}), 400
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT portal_username, spotify_username, notes FROM spotify_orders WHERE id = ?", (order_id,))
            order = cursor.fetchone()
            if not order:
                return jsonify({'success': False, 'message': 'Order not found.'}), 404
            existing_notes = order['notes'] or ''
            new_note = f"Added user: {new_email} on {datetime.now().strftime('%Y-%m-%d')}"
            updated_notes = f"{existing_notes}\n{new_note}".strip()
            cursor.execute(
                "UPDATE spotify_orders SET spotify_username = ?, notes = ? WHERE id = ?",
                (new_email, updated_notes, order_id)
            )
            conn.commit()
        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Added Spotify user {new_email} to order #{order_id}")
        send_telegram_message_to_user(
            order['portal_username'],
            f"🎵 Your Spotify account has been updated — new user added: {new_email}."
        )
        return jsonify({'success': True, 'message': f'User updated to {new_email}.'})
    except Exception as e:
        print("ADMIN_SPOTIFY_ADD_USER ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/spotify_remove_order/<int:order_id>', methods=['POST'])
def admin_spotify_remove_order(order_id):
    """Admin: remove/cancel a Spotify order entirely."""
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT portal_username, spotify_username FROM spotify_orders WHERE id = ?", (order_id,))
            order = cursor.fetchone()
            if not order:
                return jsonify({'success': False, 'message': 'Order not found.'}), 404
            # Notify before deleting so we still have their chat_id
            send_telegram_message_to_user(
                order['portal_username'],
                "🎵 Your Spotify subscription has been cancelled by the admin."
            )
            cursor.execute("DELETE FROM spotify_orders WHERE id = ?", (order_id,))
            conn.commit()
        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Removed Spotify order #{order_id} ({order['spotify_username']})")
        return jsonify({'success': True, 'message': 'Spotify order removed.'})
    except Exception as e:
        print("ADMIN_SPOTIFY_REMOVE_ORDER ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/spotify_create_order', methods=['POST'])
def admin_spotify_create_order():
    """Admin: manually create a Spotify order without going through checkout."""
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    data = request.json or {}
    portal_username = (data.get('portal_username') or '').strip()
    spotify_username = (data.get('spotify_username') or '').strip()
    spotify_password = (data.get('spotify_password') or '').strip()
    expiry_date = (data.get('expiry_date') or '').strip()
    amount = data.get('amount', '0.00')

    if not portal_username or not spotify_username or not spotify_password:
        return jsonify({'success': False, 'message': 'Portal username, Spotify email and password are all required.'}), 400

    if expiry_date:
        try:
            datetime.strptime(expiry_date, '%Y-%m-%d')
        except ValueError:
            return jsonify({'success': False, 'message': 'Invalid expiry date — use YYYY-MM-DD.'}), 400

    try:
        amount_val = float(amount)
    except (ValueError, TypeError):
        amount_val = 0.0

    try:
        encrypted = encrypt_spotify_password(spotify_password)
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO spotify_orders
                    (portal_username, spotify_username, spotify_password, amount, discount_used, status, expiry_date)
                VALUES (?, ?, ?, ?, 0.0, 'Upgraded', ?)
            ''', (portal_username, spotify_username, encrypted, amount_val, expiry_date or None))
            conn.commit()
            new_id = cursor.lastrowid

        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Manually created Spotify order for {portal_username} ({spotify_username})")
        send_telegram_message_to_user(
            portal_username,
            f"🎵 Your Spotify subscription has been set up! Email: {spotify_username}"
        )
        return jsonify({'success': True, 'message': f'Spotify order created (#{new_id}).', 'id': new_id})
    except Exception as e:
        print("ADMIN_SPOTIFY_CREATE_ORDER ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/telegram_webhook_status')
def admin_telegram_webhook_status():
    """
    Admin diagnostic: asks Telegram directly what it thinks the webhook
    situation is, including the exact last error if deliveries have been
    failing. Visit this in your browser while logged in as admin.
    """
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    bot_token = os.environ.get('TELEGRAM_BOT_TOKEN')
    if not bot_token:
        return jsonify({'success': False, 'message': 'TELEGRAM_BOT_TOKEN is not set.'}), 400

    try:
        resp = requests.get(f"https://api.telegram.org/bot{bot_token}/getWebhookInfo", timeout=8)
        return jsonify({
            'success': True,
            'bot_username_resolved': portal_core.TELEGRAM_BOT_USERNAME,
            'public_app_url_env': os.environ.get('PUBLIC_APP_URL'),
            'telegram_webhook_info': resp.json()
        })
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/notify_user_telegram', methods=['POST'])
def admin_notify_user_telegram():
    """Admin: send a custom Telegram message directly to a specific linked user."""
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    data = request.json or {}
    username = (data.get('username') or '').strip()
    message_text = (data.get('message') or '').strip()

    if not username or not message_text:
        return jsonify({'success': False, 'message': 'Username and message are required.'}), 400

    ok, result_message = send_telegram_message_to_user(username, message_text)

    if ok:
        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Sent Telegram message to {username}")

    return jsonify({'success': ok, 'message': result_message})


@app.route('/admin/broadcast_telegram', methods=['POST'])
def admin_broadcast_telegram():
    """Admin: send a Telegram message to ALL linked users at once."""
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403
    data = request.json or {}
    message_text = (data.get('message') or '').strip()
    if not message_text:
        return jsonify({'success': False, 'message': 'Message is required.'}), 400
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT username FROM portal_users WHERE telegram_chat_id IS NOT NULL")
            users = [row['username'] for row in cursor.fetchall()]
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500
    sent = 0
    failed = 0
    for username in users:
        ok, _ = send_telegram_message_to_user(username, message_text)
        if ok: sent += 1
        else: failed += 1
    log_activity(session.get('username', 'admin'), f"Broadcast Telegram to {sent} user(s)")
    return jsonify({'success': True, 'message': f"Sent to {sent} user(s). {failed} not linked."})


@app.route('/admin/dismiss_expiry_reminder', methods=['POST'])
def admin_dismiss_expiry_reminder():
    """
    Admin: dismiss the renewal-reminder to-do item for a specific user
    (payment received, handled manually, etc.). This becomes stale again
    automatically the next time their expiry actually changes, so it isn't
    a permanent "never remind me again" - just "handled for now".
    """
    if not is_admin():
        return jsonify({'success': False, 'message': 'Unauthorized'}), 403

    data = request.json or {}
    username = (data.get('username') or '').strip()
    if not username:
        return jsonify({'success': False, 'message': 'Username required.'}), 400

    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                "SELECT expiry_timestamp FROM portal_users WHERE LOWER(username) = LOWER(?)",
                (username.lower(),)
            )
            row = cursor.fetchone()
            if not row:
                return jsonify({'success': False, 'message': 'User not found.'}), 404

            cursor.execute(
                "UPDATE portal_users SET expiry_reminder_dismissed_for = ? WHERE LOWER(username) = LOWER(?)",
                (row['expiry_timestamp'], username.lower())
            )
            conn.commit()

        admin_user = session.get('username', 'admin')
        log_activity(admin_user, f"Dismissed renewal reminder for {username}")

        return jsonify({'success': True, 'message': f"Reminder dismissed for {username}."})
    except Exception as e:
        print("ADMIN_DISMISS_EXPIRY_REMINDER ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/admin/search_wallets')
def admin_search_wallets():
    """Search active referral wallets by username - used by the Wallet Manager search box."""
    if not is_admin():
        return jsonify([]), 403

    q = (request.args.get('q') or '').strip()

    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            if q:
                like = f"%{q}%"
                cursor.execute("""
                    SELECT username, (earned_balance - spent_balance) AS active_credit
                    FROM referral_wallets
                    WHERE (earned_balance - spent_balance) > 0 AND username LIKE ?
                    ORDER BY active_credit DESC
                    LIMIT 50
                """, (like,))
            else:
                cursor.execute("""
                    SELECT username, (earned_balance - spent_balance) AS active_credit
                    FROM referral_wallets
                    WHERE (earned_balance - spent_balance) > 0
                    ORDER BY active_credit DESC
                    LIMIT 10
                """)
            rows = cursor.fetchall()
        return jsonify([{'username': r['username'], 'active_credit': r['active_credit']} for r in rows])
    except Exception as e:
        print("ADMIN_SEARCH_WALLETS ERROR:", e)
        return jsonify([]), 500
