"""Telegram webhook and account linking.

Routes are registered on the shared Flask app from portal_core when
appy.py imports this module.
"""
import portal_core
from portal_core import (
    DB_FILE,
    LEGACY_APP_SWITCH_INSTRUCTIONS_TEMPLATE,
    accept_new_line_job,
    accept_renewal_job,
    app,
    jsonify,
    log_activity,
    os,
    request,
    requests,
    secrets,
    send_telegram_message_raw,
    send_telegram_message_to_user,
    session,
    sqlite3,
    time,
    connect_db,
)

# --- TELEGRAM GROUP AUTO-REPLY ---
# When someone posts a message in your support GROUP that looks like a
# setup question, a fault report, or a general request/question, the bot
# auto-replies with the most relevant help. This is keyword-based, not real
# understanding of the message - it can't tell a genuine support question
# from someone just mentioning one of these words in passing, so false
# positives/negatives are expected. Edit these lists to tune what it catches.
# Checked in this order (most specific first) so e.g. "how do I install"
# gets the install guide, not the generic message.
TELEGRAM_GROUP_SETUP_KEYWORDS = [
    "how do i install", "how to install", "how do i set up", "how do i setup",
    "how to set up", "how to setup", "setup instructions", "install instructions",
    "installation guide", "how do i add the app", "how to add the app",
]

TELEGRAM_GROUP_ISSUE_KEYWORDS = [
    "not working", "not loading", "won't load", "wont load", "won't work", "wont work",
    "broken", "buffering", "freezing", "frozen", "black screen", "no picture", "no sound",
    "keeps crashing", "keeps freezing", "stopped working", "down again", "is down",
    "please fix", "having trouble", "having issues", "having an issue",
    "report a fault", "report an issue", "problem with", "issue with",
]

TELEGRAM_GROUP_REQUEST_KEYWORDS = [
    "please add", "can you add", "could you add", "can i request", "can i get",
    "any updates on", "when will", "need help", "help me",
]

# How long (in seconds) to wait before auto-replying again in the SAME
# group chat, even if more trigger messages come in - stops the bot
# replying to every single message in a burst and feeling spammy.
TELEGRAM_GROUP_AUTOREPLY_COOLDOWN_SECONDS = 300  # 5 minutes

TELEGRAM_GROUP_AUTOREPLY_TEXT = (
    "👋 For any requests, fault reports, or account questions, please use the portal "
    "rather than posting here - that way it's tracked properly and gets actioned:\n\n"
    f"{os.environ.get('PUBLIC_APP_URL', '').rstrip('/')}\n\n"
    "You can request movies/shows, report a channel/VOD/app issue, check your "
    "renewal date, and more - all from your dashboard."
)

TELEGRAM_GROUP_ISSUE_REPLY_TEXT = (
    "🔧 <b>A few quick things to try first</b> - these fix most issues:\n\n"
    "1️⃣ <b>Reload your playlist</b> in the app\n"
    "2️⃣ <b>Delete the playlist and re-add it</b>\n"
    "3️⃣ <b>Turn your router off for 2 minutes</b>, then switch it back on\n"
    "4️⃣ <b>Try running a VPN</b> - some issues are ISP-related\n\n"
    "Still not working after that? Please report it properly through the portal "
    "so it's tracked and actioned:\n\n"
    f"{os.environ.get('PUBLIC_APP_URL', '').rstrip('/')}"
)

# NOTE: the setup/install reply is built inside handle_support_keyword_autoreply()
# rather than as a constant here, since it reuses LEGACY_APP_SWITCH_INSTRUCTIONS_TEMPLATE
# which isn't defined until further down in this file - referencing it inside
# a function is safe since that only runs later, at actual request time.

_group_autoreply_last_sent = {}  # chat_id -> unix timestamp, in-memory only


# --- TELEGRAM INLINE BUTTON ACTIONS ---
# Lets the admin action things (mark a request added, accept a renewal,
# clear a fault ticket, etc.) straight from the Telegram alert itself, by
# tapping a button - no login required. Telegram delivers the tap to
# /telegram_webhook as a "callback_query", handled below.

def answer_telegram_callback(callback_id, text):
    """Required by Telegram - stops the button showing a loading spinner
    forever, and shows a small toast with `text` at the top of the chat."""
    try:
        bot_token = os.environ.get('TELEGRAM_BOT_TOKEN')
        if not bot_token:
            return
        requests.post(
            f"https://api.telegram.org/bot{bot_token}/answerCallbackQuery",
            json={"callback_query_id": callback_id, "text": (text or "")[:200], "show_alert": False},
            timeout=8
        )
    except Exception as e:
        print("ANSWER_TELEGRAM_CALLBACK ERROR:", type(e).__name__)


def mark_telegram_message_actioned(callback_query, result_text):
    """Replaces the tapped button with a plain '✅ done' label (itself
    inert), so the same action can't accidentally be triggered twice."""
    try:
        bot_token = os.environ.get('TELEGRAM_BOT_TOKEN')
        message = callback_query.get('message') or {}
        chat_id = message.get('chat', {}).get('id')
        message_id = message.get('message_id')
        if not bot_token or not chat_id or not message_id:
            return
        requests.post(
            f"https://api.telegram.org/bot{bot_token}/editMessageReplyMarkup",
            json={
                "chat_id": chat_id,
                "message_id": message_id,
                "reply_markup": {"inline_keyboard": [[{"text": f"✅ {result_text[:40]}", "callback_data": "noop"}]]}
            },
            timeout=8
        )
    except Exception as e:
        print("MARK_TELEGRAM_MESSAGE_ACTIONED ERROR:", type(e).__name__)


def handle_telegram_callback(callback_query):
    """
    Runs whenever the admin taps an inline button on an alert. Security:
    only the admin's own configured TELEGRAM_CHAT_ID can trigger anything
    here - if some other chat somehow sends a callback (shouldn't be
    possible since buttons are only ever included in admin-alert messages),
    it's rejected outright.
    """
    callback_id = callback_query.get('id')
    data = (callback_query.get('data') or '').strip()
    chat_id = callback_query.get('message', {}).get('chat', {}).get('id')

    if data == 'noop':
        answer_telegram_callback(callback_id, "Already actioned.")
        return

    admin_chat_id = os.environ.get('TELEGRAM_CHAT_ID')
    if not admin_chat_id or str(chat_id) != str(admin_chat_id):
        answer_telegram_callback(callback_id, "Not authorized.")
        return

    action, _, raw_id = data.partition(':')
    result_text = "Done."
    success = True

    try:
        if action == 'mark_added':
            req_id = int(raw_id)
            notify_user = None
            notify_title = None
            with connect_db(DB_FILE) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute('SELECT username, title FROM requests WHERE id = ?', (req_id,))
                req_row = cursor.fetchone()
                if not req_row:
                    success = False
                    result_text = "Request not found."
                else:
                    cursor.execute(
                        "UPDATE requests SET status = 'Completed', completed_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (req_id,)
                    )
                    conn.commit()
                    notify_user = req_row['username']
                    notify_title = req_row['title']
                    result_text = f"Marked '{req_row['title']}' as added"
            if notify_user:
                send_telegram_message_to_user(
                    notify_user,
                    f"🎉 Good news! Your request for \"{notify_title}\" has been added to the system."
                )

        elif action == 'clear_channel':
            report_id = int(raw_id)
            notify_user = None
            notify_channel = None
            with connect_db(DB_FILE) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute('SELECT username, channel_name FROM channel_reports WHERE id = ?', (report_id,))
                row = cursor.fetchone()
                if not row:
                    success = False
                    result_text = "Report not found."
                else:
                    cursor.execute('DELETE FROM channel_reports WHERE id = ?', (report_id,))
                    conn.commit()
                    notify_user = row['username']
                    notify_channel = row['channel_name']
                    result_text = f"Fixed: {row['channel_name']}"
            if notify_user:
                send_telegram_message_to_user(
                    notify_user,
                    f"✅ Your channel fault report for \"{notify_channel}\" has been fixed."
                )

        elif action == 'clear_vod':
            report_id = int(raw_id)
            notify_user = None
            notify_title = None
            with connect_db(DB_FILE) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute('SELECT username, title FROM vod_reports WHERE id = ?', (report_id,))
                row = cursor.fetchone()
                if not row:
                    success = False
                    result_text = "Report not found."
                else:
                    cursor.execute('DELETE FROM vod_reports WHERE id = ?', (report_id,))
                    conn.commit()
                    notify_user = row['username']
                    notify_title = row['title']
                    result_text = f"Fixed: {row['title']}"
            if notify_user:
                send_telegram_message_to_user(
                    notify_user,
                    f"✅ Your VOD fault report for \"{notify_title}\" has been fixed."
                )

        elif action == 'clear_app':
            report_id = int(raw_id)
            notify_user = None
            notify_app = None
            with connect_db(DB_FILE) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute('SELECT username, app_name FROM app_reports WHERE id = ?', (report_id,))
                row = cursor.fetchone()
                if not row:
                    success = False
                    result_text = "Report not found."
                else:
                    cursor.execute('DELETE FROM app_reports WHERE id = ?', (report_id,))
                    conn.commit()
                    notify_user = row['username']
                    notify_app = row['app_name']
                    result_text = f"Resolved: {row['app_name']} ({row['username']})"
            if notify_user:
                send_telegram_message_to_user(
                    notify_user,
                    f"✅ Your app issue report ({notify_app}) has been resolved."
                )

        elif action == 'accept_renewal':
            job_id = int(raw_id)
            ok, result = accept_renewal_job(job_id)
            if ok:
                send_telegram_message_to_user(
                    result['username'],
                    f"✅ Your line has been renewed! New expiry date: {result['new_expiry_date']}."
                )
                result_text = f"Renewed {result['username']} -> {result['new_expiry_date']}"
            else:
                success = False

        elif action == 'accept_connection_upgrade':
            job_id = int(raw_id)
            try:
                notify_user = None
                with connect_db(DB_FILE) as conn:
                    conn.row_factory = sqlite3.Row
                    cursor2 = conn.cursor()
                    cursor2.execute("SELECT * FROM connection_upgrade_jobs WHERE id = ?", (job_id,))
                    job = cursor2.fetchone()
                    if not job:
                        success = False
                        result_text = "Job not found"
                    else:
                        cursor2.execute(
                            "UPDATE connection_upgrade_jobs SET status = 'Done' WHERE id = ?",
                            (job_id,)
                        )
                        conn.commit()
                        notify_user = job['username']
                        result_text = f"Connection upgrade marked done for {job['username']}"
                if notify_user:
                    send_telegram_message_to_user(
                        notify_user,
                        "➕ Your extra connection has been added! You can now stream on an additional device."
                    )
                    log_activity("Admin (Telegram)", f"Connection upgrade applied for {notify_user}")
            except Exception as e:
                success = False
                result_text = str(e)
                result_text = str(result)

        elif action == 'accept_newline':
            job_id = int(raw_id)
            ok, result = accept_new_line_job(job_id)
            if ok:
                send_telegram_message_to_user(
                    result['referrer_username'],
                    f"✅ Your friend's line for \"{result['friend_username']}\" is now set up and ready to use."
                )
                result_text = f"Set up: {result['friend_username']}"
            else:
                success = False
                result_text = str(result)

        elif action == 'mark_spotify':
            order_id = int(raw_id)
            notify_user = None
            with connect_db(DB_FILE) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute('SELECT portal_username, spotify_username, status FROM spotify_orders WHERE id = ?', (order_id,))
                order = cursor.fetchone()
                if not order:
                    success = False
                    result_text = "Order not found."
                elif order['status'] == 'Upgraded':
                    success = False
                    result_text = "Already marked upgraded."
                else:
                    cursor.execute("UPDATE spotify_orders SET status = 'Upgraded' WHERE id = ?", (order_id,))
                    conn.commit()
                    notify_user = order['portal_username']
                    result_text = f"Upgraded: {order['spotify_username']}"
            if notify_user:
                send_telegram_message_to_user(notify_user, "🎵 Your Spotify account has been upgraded!")

        else:
            success = False
            result_text = "Unknown action."

    except Exception as e:
        print("HANDLE_TELEGRAM_CALLBACK ERROR:", type(e).__name__, str(e))
        success = False
        result_text = "Error processing that action - check the admin panel."

    answer_telegram_callback(callback_id, result_text)
    if success:
        mark_telegram_message_actioned(callback_query, result_text)


def handle_support_keyword_autoreply(message):
    """
    If a message - in the support GROUP, or sent DIRECTLY/privately to the
    bot - looks like a setup question, a fault report, or a general
    request/question, auto-reply with the most relevant help. Subject to a
    per-chat cooldown so it doesn't reply to every single message in a
    burst. Private chats still handle "/start <token>" separately for
    account linking BEFORE this ever runs - see telegram_webhook().
    """
    chat = message.get('chat') or {}
    chat_type = chat.get('type')
    text = (message.get('text') or '').strip()

    print(f"SUPPORT AUTOREPLY: received chat_type={chat_type!r} text={text!r}", flush=True)

    if chat_type not in ('group', 'supergroup', 'private'):
        print("SUPPORT AUTOREPLY: skipped - unrecognized chat type", flush=True)
        return

    if not text or text.startswith('/'):
        print("SUPPORT AUTOREPLY: skipped - empty text or a command", flush=True)
        return

    sender = message.get('from') or {}
    if sender.get('is_bot'):
        print("SUPPORT AUTOREPLY: skipped - sender is a bot", flush=True)
        return

    admin_chat_id = os.environ.get('TELEGRAM_CHAT_ID')
    this_chat_id = chat.get('id')
    if chat_type == 'private' and admin_chat_id and str(this_chat_id) == str(admin_chat_id):
        print("SUPPORT AUTOREPLY: skipped - this is the admin's own private chat with the bot", flush=True)
        return

    lowered = text.lower()

    # Checked in priority order - most specific first - so "how do I
    # install the app" gets the install guide, not the generic message.
    setup_match = next((k for k in TELEGRAM_GROUP_SETUP_KEYWORDS if k in lowered), None)
    issue_match = None if setup_match else next((k for k in TELEGRAM_GROUP_ISSUE_KEYWORDS if k in lowered), None)
    request_match = None if (setup_match or issue_match) else next((k for k in TELEGRAM_GROUP_REQUEST_KEYWORDS if k in lowered), None)

    if setup_match:
        matched_keyword, category = setup_match, "setup"
        reply_text = (
            "📲 Here's how to get set up:\n\n"
            f"{LEGACY_APP_SWITCH_INSTRUCTIONS_TEMPLATE}"
        )
        use_html = False  # this guide contains raw "&" which HTML parse mode would reject
    elif issue_match:
        matched_keyword, category = issue_match, "issue"
        reply_text = TELEGRAM_GROUP_ISSUE_REPLY_TEXT
        use_html = True  # uses <b> tags for bold formatting
    elif request_match:
        matched_keyword, category = request_match, "request"
        reply_text = TELEGRAM_GROUP_AUTOREPLY_TEXT
        use_html = False
    else:
        print(f"SUPPORT AUTOREPLY: skipped - no keyword matched in {text!r}", flush=True)
        return

    print(f"SUPPORT AUTOREPLY: matched '{matched_keyword}' (category: {category})", flush=True)

    chat_id = chat.get('id')
    if not chat_id:
        print("SUPPORT AUTOREPLY: skipped - no chat_id on message", flush=True)
        return

    now = time.time()
    last_sent = _group_autoreply_last_sent.get(chat_id, 0)
    seconds_since_last = now - last_sent
    if seconds_since_last < TELEGRAM_GROUP_AUTOREPLY_COOLDOWN_SECONDS:
        print(f"SUPPORT AUTOREPLY: skipped - cooldown active ({seconds_since_last:.0f}s since last reply, needs {TELEGRAM_GROUP_AUTOREPLY_COOLDOWN_SECONDS}s)", flush=True)
        return

    try:
        bot_token = os.environ.get('TELEGRAM_BOT_TOKEN')
        if not bot_token:
            print("SUPPORT AUTOREPLY: skipped - TELEGRAM_BOT_TOKEN not set", flush=True)
            return

        send_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        send_payload = {
            "chat_id": chat_id,
            "text": reply_text,
            "reply_to_message_id": message.get('message_id')
        }
        if use_html:
            send_payload["parse_mode"] = "HTML"

        resp = requests.post(send_url, json=send_payload, timeout=8)
        print(f"SUPPORT AUTOREPLY: sendMessage (in-thread) -> HTTP {resp.status_code}: {resp.text[:300]}", flush=True)

        if resp.status_code == 200:
            # Only start the cooldown once a reply has actually gone out -
            # a failed attempt (e.g. a closed topic) shouldn't block a
            # genuine retry from happening within the cooldown window.
            _group_autoreply_last_sent[chat_id] = now
        else:
            # Replying in-thread failed (e.g. TOPIC_CLOSED if this group
            # has Topics/forum mode enabled and that specific topic is
            # locked) - fall back to a plain message with no threading
            # rather than losing the reply entirely.
            fallback_payload = {"chat_id": chat_id, "text": reply_text}
            if use_html:
                fallback_payload["parse_mode"] = "HTML"
            fallback_resp = requests.post(send_url, json=fallback_payload, timeout=8)
            print(f"SUPPORT AUTOREPLY: sendMessage (fallback, no thread) -> HTTP {fallback_resp.status_code}: {fallback_resp.text[:300]}", flush=True)
            if fallback_resp.status_code == 200:
                _group_autoreply_last_sent[chat_id] = now
    except Exception as e:
        print(f"GROUP_AUTOREPLY ERROR: {type(e).__name__}: {e}", flush=True)


@app.route('/telegram_webhook', methods=['POST'])
def telegram_webhook():
    """
    Telegram POSTs here whenever something happens in the chat with our
    bot. Three things we care about:
      - "callback_query": the admin tapped an inline action button on an
        alert - handled by handle_telegram_callback().
      - A message in a GROUP chat, OR a private/direct message to the bot
        that isn't a /start command - keyword-based auto-reply, handled by
        handle_support_keyword_autoreply().
      - "/start <token>" in a PRIVATE chat: someone opened their personal
        t.me linking link from the dashboard - handled below as before.
    Everything else is just ignored (always replying 200 OK regardless,
    since Telegram will retry deliveries that don't get an OK response).
    """
    try:
        update = request.get_json(force=True, silent=True) or {}

        callback_query = update.get('callback_query')
        if callback_query:
            handle_telegram_callback(callback_query)
            return jsonify({'ok': True})

        message = update.get('message') or {}
        text = (message.get('text') or '').strip()
        chat = message.get('chat') or {}
        chat_id = chat.get('id')
        chat_type = chat.get('type')

        # Group messages: keyword-based auto-reply.
        if chat_type in ('group', 'supergroup'):
            handle_support_keyword_autoreply(message)
            return jsonify({'ok': True})

        # Private chat: "/start <token>" is always the account-linking
        # flow (handled below). Anything else private that isn't a
        # command gets the same keyword-based auto-reply as the group -
        # this is what lets people message the bot directly instead of
        # your personal account and still get useful answers.
        if chat_type == 'private' and not text.startswith('/start'):
            handle_support_keyword_autoreply(message)
            return jsonify({'ok': True})

        if chat_type != 'private' or not chat_id or not text.startswith('/start'):
            return jsonify({'ok': True})

        parts = text.split(maxsplit=1)
        token = parts[1].strip() if len(parts) > 1 else ''

        if not token:
            send_telegram_message_raw(
                chat_id,
                "Please use the \"Link My Telegram\" button on your portal dashboard to get a personal link."
            )
            return jsonify({'ok': True})

        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute("SELECT username, used FROM telegram_link_tokens WHERE token = ?", (token,))
            row = cursor.fetchone()

            if not row:
                link_error = "This link is invalid or has expired. Please generate a new one from the portal dashboard."
                username = None
            elif row['used']:
                link_error = "This link has already been used."
                username = None
            else:
                link_error = None
                username = row['username']
                cursor.execute(
                    "UPDATE portal_users SET telegram_chat_id = ? WHERE LOWER(username) = LOWER(?)",
                    (str(chat_id), username.lower())
                )
                cursor.execute("UPDATE telegram_link_tokens SET used = 1 WHERE token = ?", (token,))
                conn.commit()

        if link_error:
            send_telegram_message_raw(chat_id, link_error)
            return jsonify({'ok': True})

        send_telegram_message_raw(
            chat_id,
            f"✅ Your Telegram is now linked to your portal account (<b>{username}</b>). "
            f"You'll get updates here about your requests and renewals from now on."
        )
        log_activity(username, "Linked Telegram account")
    except Exception as e:
        print("TELEGRAM_WEBHOOK ERROR:", e)

    return jsonify({'ok': True})


@app.route('/get_telegram_link', methods=['POST'])
def get_telegram_link():
    """
    Generate a one-time linking token + t.me deep link for the logged-in
    user. Opening this link starts a chat with the bot and completes the
    link automatically (see /telegram_webhook above).
    """
    if not session.get('logged_in'):
        return jsonify({'success': False, 'message': 'Unauthorized'}), 401

    if not portal_core.TELEGRAM_BOT_USERNAME:
        return jsonify({
            'success': False,
            'message': 'Telegram linking is not set up yet - contact the admin.'
        }), 400

    username = session.get('username')
    token = secrets.token_urlsafe(16)

    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO telegram_link_tokens (token, username) VALUES (?, ?)",
                (token, username)
            )
            conn.commit()

        link = f"https://t.me/{portal_core.TELEGRAM_BOT_USERNAME}?start={token}"
        return jsonify({'success': True, 'link': link})
    except Exception as e:
        print("GET_TELEGRAM_LINK ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/check_telegram_link_status')
def check_telegram_link_status():
    """
    Polled by the dashboard after generating a linking link, so the page
    can detect linking completed and update itself automatically - without
    this, the person would have to manually refresh the page to see it.
    """
    if not session.get('logged_in'):
        return jsonify({'linked': False}), 401

    username = session.get('username')
    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                "SELECT telegram_chat_id FROM portal_users WHERE LOWER(username) = LOWER(?)",
                (username.lower(),)
            )
            row = cursor.fetchone()
        return jsonify({'linked': bool(row and row['telegram_chat_id'])})
    except Exception as e:
        print("CHECK_TELEGRAM_LINK_STATUS ERROR:", e)
        return jsonify({'linked': False}), 500
