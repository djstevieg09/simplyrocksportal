"""Payments, renewals, referrals, wallet and Spotify purchases.

Routes are registered on the shared Flask app from portal_core when
appy.py imports this module.
"""
from portal_core import (
    DB_FILE,
    FRIEND_RENEWAL_BONUS,
    NEW_FRIEND_BONUS,
    app,
    datetime,
    encrypt_spotify_password,
    get_wallet_balance,
    jsonify,
    log_activity,
    os,
    random,
    re,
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

# --- PAYPAL SERVER-SIDE VERIFICATION CONFIG ---
# These are DIFFERENT from the public JS SDK client-id used in dashboard.html.
# Create a REST app at developer.paypal.com to get a Client ID + Secret, then
# set them as environment variables. The secret must NEVER appear in any HTML
# or JS sent to the browser.
PAYPAL_CLIENT_ID = os.environ.get('PAYPAL_CLIENT_ID')
PAYPAL_CLIENT_SECRET = os.environ.get('PAYPAL_CLIENT_SECRET')
PAYPAL_API_BASE = os.environ.get('PAYPAL_API_BASE', 'https://api-m.paypal.com')

# Simple in-memory token cache so we don't re-authenticate with PayPal on every request.
_paypal_token_cache = {"token": None, "expires_at": 0}


# Fixed pricing
SPOTIFY_PRICE = 45.00  # GBP
REFERRAL_LINE_PRICE = 75.00  # GBP price of a new 1-year friend line

# Setup instructions sent to the referrer after a new friend line is
# created, with {username} and {password} filled in automatically at the
# two points where the guide asks for login credentials. The referrer
# copies this and passes it on to their friend however they like (text,
# WhatsApp, etc.) - there's no direct email/SMS sending built in.
REFERRAL_SETUP_INSTRUCTIONS_TEMPLATE = """🔵 AVATAR IPTV
Firestick App Installation – Quick Guide
Downloader Code: 9403064
🎮 Firestick Remote Button Guide
Select → Center circle button
Back → ⬅ button
Menu → ☰ (three lines)
Home → 🏠 button


Step 1: Enable Developer Options
Press Home 🏠
Go to Settings
Select My Fire TV
Click About
Highlight Fire TV Stick
Press Select 7 times
✅ Message appears: “You are now a developer”


Step 2: Install Downloader App
Press Home 🏠
Select Find → Search
Type Downloader
Select the Downloader app (orange icon)
Press Select on Download / Get
Open Downloader once installed


Step 3: Allow Apps from Unknown Sources (Downloader)
Press Home 🏠
Go to Settings
Select My Fire TV
Click Developer Options
Select Install Unknown Apps
Choose Downloader
Turn it ON


Step 4: Allow Downloader Permissions
Open Downloader
Select Allow
Click OK


Step 5: Install Avatar App Store
In Downloader, press Select on the URL box
Enter the code:
9403064
Click Go
Wait for the download to complete
Select Install
Click Done
When prompted, select Delete
Select Delete again


Step 6: Allow Unknown Sources for Avatar App Store (blue background on icon)
Press Home 🏠
Go to Settings
Select My Fire TV
Click Developer Options
Select Install Unknown Apps
Choose App Store (blue background)
Turn it ON


Step 7: Open the App Store
Press Home 🏠
Go to Settings
Select Applications
Click Manage Installed Applications
Select App Store
Click Open


Step 8: Log In to Avatar IPTV App Store
Select Login
Enter the Username provided by the Avatar IPTV Admin Team: {username}
Enter the Password provided by the Avatar IPTV Admin Team: {password}
Press Select to continue
✅ Login successful.


Step 9: Download & Install TiviMate (Top Option)
Inside the Avatar IPTV App Store, locate TiviMate
Select the TOP TiviMate option
Press Select on Download / Install
Wait for installation to complete


Step 10: Open Avatar IPTV (TiviMate Branded App)
Press Home 🏠
Go to Settings
Select Applications
Click Manage Installed Applications
Find Avatar IPTV (TiviMate Branded App)
Select Open


Step 11: Add Playlist & Connect to Server
When Avatar IPTV opens, select Add Playlist
Choose Main Server
Enter the Login Credentials provided by the Admin Team:
Username: {username}
Password: {password}
Click Next
Wait for channels and VOD to load
✅ Playlist successfully added.


⭐ Optional: Move Avatar IPTV to Home Screen
Press Home 🏠
Select Apps
Find Avatar IPTV
Press Menu ☰
Select Move to Front
✅ Setup Complete


🎉 Avatar IPTV is now fully installed, configured, and ready to stream on your Firestick."""

CONNECTION_TIER_PRICES = {"1": 75.00, "2": 100.00, "3": 125.00, "4": 150.00}  # GBP


# =============================================================================
# PAYPAL SERVER-SIDE VERIFICATION HELPERS
# =============================================================================
# The browser can be edited by anyone using its developer tools, so the price
# and "success" state that the front-end JS sends can never be trusted on
# their own. Before any of the money-related routes below grant a benefit
# (renewal, Spotify order, new referral line), they now ask PayPal directly
# "did this order really happen, and for how much?" using these helpers.

def get_paypal_access_token():
    """
    Fetch (and cache) an OAuth2 access token from PayPal using this app's
    server-side client credentials. This is completely separate from the
    public JS SDK client-id used in dashboard.html.
    """
    now = time.time()
    if _paypal_token_cache["token"] and _paypal_token_cache["expires_at"] > now + 30:
        return _paypal_token_cache["token"]

    if not PAYPAL_CLIENT_ID or not PAYPAL_CLIENT_SECRET:
        raise RuntimeError("PAYPAL_CLIENT_ID / PAYPAL_CLIENT_SECRET not configured.")

    resp = requests.post(
        f"{PAYPAL_API_BASE}/v1/oauth2/token",
        auth=(PAYPAL_CLIENT_ID, PAYPAL_CLIENT_SECRET),
        data={"grant_type": "client_credentials"},
        headers={"Accept": "application/json", "Accept-Language": "en_US"},
        timeout=10,
    )
    resp.raise_for_status()
    data = resp.json()

    _paypal_token_cache["token"] = data["access_token"]
    _paypal_token_cache["expires_at"] = now + data.get("expires_in", 300)
    return _paypal_token_cache["token"]


def verify_paypal_order(order_id, expected_amount, expected_currency="GBP"):
    """
    Fetch an order directly from PayPal and confirm it is real, was captured,
    and matches the amount we expect (within a 1p rounding tolerance).

    Returns (True, order_json) on success, or (False, reason_string) on failure.
    """
    if not order_id:
        return False, "Missing order_id"

    try:
        token = get_paypal_access_token()
    except Exception as e:
        return False, f"PayPal auth error: {e}"

    try:
        resp = requests.get(
            f"{PAYPAL_API_BASE}/v2/checkout/orders/{order_id}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
        )
    except Exception as e:
        return False, f"PayPal lookup error: {e}"

    if resp.status_code != 200:
        return False, f"PayPal order lookup failed ({resp.status_code})"

    order = resp.json()

    status = order.get("status")
    if status != "COMPLETED":
        return False, f"Order status is '{status}', expected COMPLETED"

    try:
        purchase_unit = order["purchase_units"][0]
        captured_amount = purchase_unit["payments"]["captures"][0]["amount"]
        actual_value = float(captured_amount["value"])
        actual_currency = captured_amount["currency_code"]
    except (KeyError, IndexError, ValueError):
        return False, "Could not read captured amount from PayPal order"

    if actual_currency != expected_currency:
        return False, f"Currency mismatch: got {actual_currency}, expected {expected_currency}"

    if abs(actual_value - float(expected_amount)) > 0.01:
        return False, f"Amount mismatch: PayPal shows {actual_value}, expected {expected_amount}"

    return True, order


def order_id_already_used(order_id):
    """Prevent replay: has this order_id already been logged in payments?"""
    with connect_db(DB_FILE) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT 1 FROM payments WHERE order_id = ?", (order_id,))
        return cursor.fetchone() is not None


def spend_wallet_credit(cursor, username, amount):
    """
    Atomically deduct wallet credit inside the caller's open transaction.
    The balance check and the deduction happen in ONE statement, so two
    requests fired at once (e.g. a double-tapped "Claim Free Renewal")
    can't both spend the same credit. Returns True if the credit was taken.
    """
    if amount <= 0:
        return True
    cursor.execute("""
        UPDATE referral_wallets
        SET spent_balance = spent_balance + ?
        WHERE LOWER(username) = LOWER(?)
          AND (earned_balance - spent_balance) >= ? - 0.01
    """, (amount, username, amount))
    return cursor.rowcount > 0


# --- RENEWAL JOBS: MANUAL LINE EXTENSION QUEUE ---
# Every paid line renewal (a user's own line, or a referred friend's line)
# creates a job here. The actual extension has to happen on the real IPTV
# panel by hand, so this queue is what the admin works through - accepting
# a job adds 365 days to whatever the account's expiry already was, exactly
# matching how the real panel extends a renewed line.

def create_renewal_job(username, renewal_type, connections, order_id, amount, referrer_username=None):
    """Insert a new pending renewal job for the admin to accept. Returns
    the new job's id (or None on failure) so callers can build a Telegram
    action button for it."""
    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO renewal_jobs (username, renewal_type, referrer_username, connections, order_id, amount, status)
                VALUES (?, ?, ?, ?, ?, ?, 'Pending')
            ''', (username, renewal_type, referrer_username, connections, order_id, amount))
            conn.commit()
            return cursor.lastrowid
    except Exception as e:
        print("CREATE_RENEWAL_JOB ERROR:", e)
        return None


# --- NEW LINE JOBS: MANUAL ACCOUNT CREATION QUEUE ---
# When a referrer pays to create a friend's new line, the local portal
# account isn't created right away - it's held as a pending job until the
# admin has actually set the real line up on the IPTV panel and clicks
# Accept, same manual-confirmation pattern as renewal_jobs.

def _clean_name_part(value):
    """Lowercase, letters/numbers only - used to build the username."""
    return re.sub(r'[^a-z0-9]', '', (value or '').lower())


def friend_username_is_taken(username):
    """Checks both real accounts and other still-pending jobs, so two
    referrals for people with the same name can't collide."""
    with connect_db(DB_FILE) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT 1 FROM portal_users WHERE LOWER(username) = LOWER(?)",
            (username.lower(),)
        )
        if cursor.fetchone():
            return True
        cursor.execute(
            "SELECT 1 FROM new_line_jobs WHERE LOWER(friend_username) = LOWER(?) AND status = 'Pending'",
            (username.lower(),)
        )
        return cursor.fetchone() is not None


def generate_friend_username(first_name, last_name):
    """Builds a "first-last" username, adding a numeric suffix only if
    that exact name is already taken (e.g. two different "John Smith"s)."""
    first_clean = _clean_name_part(first_name) or "user"
    last_clean = _clean_name_part(last_name) or "friend"
    base = f"{first_clean}-{last_clean}"

    candidate = base
    suffix = 2
    while friend_username_is_taken(candidate):
        candidate = f"{base}{suffix}"
        suffix += 1
    return candidate


def generate_friend_password():
    """8 characters, lowercase letters and numbers only."""
    return ''.join(random.choices(string.ascii_lowercase + string.digits, k=8))


@app.route('/get_referral_balance')
def get_referral_balance():
    """Return current referral wallet balance for logged in user."""
    if not session.get('logged_in'):
        return jsonify({'balance': 0.0}), 401

    username = session.get('username')
    try:
        balance = get_wallet_balance(username)
        print(f"WALLET BALANCE: user={username} balance={balance}", flush=True)
        return jsonify({'balance': balance})
    except Exception as e:
        print("GET_REFERRAL_BALANCE ERROR:", e)
        return jsonify({'balance': 0.0}), 500


# --- REFERRAL FRIENDS (MANAGED USERS) ---

@app.route('/get_referral_friends')
def get_referral_friends():
    """Return a list of referred friends, expiry from main portal data."""
    if not session.get('logged_in'):
        return jsonify([]), 401

    referrer = session.get('username')
    results = []
    now_ts = int(time.time())

    try:
        with connect_db(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()

            cursor.execute('''
                SELECT friend_username
                FROM referral_friends
                WHERE LOWER(referrer_username) = LOWER(?)
                ORDER BY created_at DESC
            ''', (referrer.lower(),))
            friends = cursor.fetchall()

            for row in friends:
                friend_user = row['friend_username']

                exp_ts = 0
                cursor.execute("""
                    SELECT expiry_timestamp
                    FROM portal_users
                    WHERE LOWER(username)=LOWER(?)
                """, (friend_user.lower(),))
                row_p = cursor.fetchone()
                if row_p and row_p['expiry_timestamp']:
                    exp_ts = int(row_p['expiry_timestamp'])

                if exp_ts <= 0:
                    cursor.execute("""
                        SELECT expiry_timestamp
                        FROM user_metadata
                        WHERE LOWER(username)=LOWER(?)
                    """, (friend_user.lower(),))
                    row_m = cursor.fetchone()
                    if row_m and row_m['expiry_timestamp']:
                        exp_ts = int(row_m['expiry_timestamp'])

                if exp_ts > 0:
                    readable = datetime.fromtimestamp(exp_ts).strftime('%B %d, %Y')
                    days_left = int((exp_ts - now_ts) / 86400)
                else:
                    readable = "Unknown"
                    days_left = None

                results.append({
                    'friend_username': friend_user,
                    'expiry_date': readable,
                    'days_left': days_left
                })
    except Exception as e:
        print("GET_REFERRAL_FRIENDS ERROR:", e)

    return jsonify(results)


@app.route('/add_connection', methods=['POST'])
def add_connection():
    """
    User purchases an extra simultaneous connection for £25.
    Creates a job in renewal_jobs for the admin to manually apply on the panel,
    same pattern as line renewals. Wallet credit is deducted server-side.
    """
    if not session.get('logged_in'):
        return jsonify({'success': False, 'message': 'Unauthorized'}), 401

    data = request.json or {}
    username = session.get('username')
    order_id = (data.get('orderID') or '').strip()
    amount_str = (data.get('amount') or '0').strip()
    discount_str = (data.get('discount_redeemed') or '0').strip()

    try:
        amount = float(amount_str)
        discount_redeemed = float(discount_str)
    except ValueError:
        return jsonify({'success': False, 'message': 'Invalid amount.'}), 400

    total = round(amount + discount_redeemed, 2)
    if total < 24.99:
        return jsonify({'success': False, 'message': 'Invalid payment amount.'}), 400

    try:
        # Deduct wallet credit
        if discount_redeemed > 0:
            real_balance = get_wallet_balance(username)
            if discount_redeemed > real_balance + 0.01:
                return jsonify({'success': False, 'message': 'Insufficient wallet credit.'}), 400
            with connect_db(DB_FILE) as conn:
                conn.execute('''
                    INSERT INTO referral_wallets (username, earned_balance, spent_balance)
                    VALUES (?, 0.0, ?)
                    ON CONFLICT(username) DO UPDATE SET spent_balance = spent_balance + ?
                ''', (username, discount_redeemed, discount_redeemed))
                conn.commit()

        # Create a job for the admin to action
        with connect_db(DB_FILE) as conn:
            conn.execute('''
                INSERT INTO connection_upgrade_jobs
                    (username, order_id, amount, discount_used, status)
                VALUES (?, ?, ?, ?, 'Pending')
            ''', (username, order_id, total, discount_redeemed))
            conn.commit()

        log_activity(username, f"Add connection request — £{total:.2f} (wallet: £{discount_redeemed:.2f})")

        send_telegram_alert_direct(
            f"<b>➕ ADD CONNECTION REQUEST</b>\n"
            f"<b>User:</b> <code>{username}</code>\n"
            f"<b>Amount:</b> £{total:.2f} (wallet credit: £{discount_redeemed:.2f})\n"
            f"<b>Order ID:</b> <code>{order_id}</code>"
        )
        send_telegram_message_to_user(
            username,
            "➕ Your request to add an extra connection has been received! "
            "We'll apply it to your account shortly."
        )

        return jsonify({'success': True, 'message': 'Request submitted! We\'ll add your extra connection shortly.'})
    except Exception as e:
        print(f"ADD_CONNECTION ERROR: {e}")
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/renew_friend_line', methods=['POST'])
def renew_friend_line():
    """
    User-initiated: renew a referred friend's IPTV line.
    Called after a PayPal payment from the dashboard - now verified server-side
    against PayPal directly before anything is written or credited.
    """
    if not session.get('logged_in'):
        return jsonify({'success': False, 'message': 'Unauthorized'}), 401

    data = request.json or {}
    referrer = session.get('username')
    friend_username = (data.get('friend_username') or '').strip()
    order_id = (data.get('orderID') or '').strip()
    discount_str = (data.get('discount_redeemed') or '0').strip()
    connections = (data.get('connections') or '1').strip()

    if not friend_username or not order_id:
        return jsonify({'success': False, 'message': 'Missing friend_username or orderID'}), 400

    try:
        discount_val = float(discount_str)
    except ValueError:
        discount_val = 0.0

    # Price comes from the server's own tier table, not whatever the browser sent.
    base_price = CONNECTION_TIER_PRICES.get(connections, 75.00)
    # Wallet credit can never be negative or more than the plan costs.
    discount_val = round(min(max(discount_val, 0.0), base_price), 2)

    # Reject a PayPal order_id that's already been logged for any payment.
    if order_id_already_used(order_id):
        return jsonify({'success': False, 'message': 'This order has already been processed.'}), 400

    # Check the referrer's real wallet balance before honoring any discount.
    real_balance = get_wallet_balance(referrer)
    if discount_val > real_balance + 0.01:
        return jsonify({'success': False, 'message': 'Wallet discount exceeds your available balance.'}), 400

    expected_amount = round(max(0.0, base_price - discount_val), 2)

    if expected_amount <= 0:
        # Fully wallet-funded friend renewal - no PayPal order exists.
        if not order_id.startswith("WALLET-FREE-FRIEND-"):
            return jsonify({'success': False, 'message': 'Invalid order reference for free redemption.'}), 400
    else:
        ok, result = verify_paypal_order(order_id, expected_amount, "GBP")
        if not ok:
            print(f"RENEW_FRIEND_LINE VERIFICATION FAILED for {referrer}: {result}")
            return jsonify({'success': False, 'message': 'Payment could not be verified.'}), 400

    amount_val = expected_amount

    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()

            # Take the wallet credit first, atomically, so a double-tap can't
            # spend the same credit twice.
            wallet_deduction_failed = False
            if discount_val > 0 and not spend_wallet_credit(cursor, referrer, discount_val):
                conn.rollback()
                wallet_deduction_failed = True
                if expected_amount <= 0:
                    return jsonify({'success': False, 'message': 'Not enough wallet credit for this renewal.'}), 400
                print(f"RENEW_FRIEND_LINE WALLET DEDUCTION FAILED for {referrer} (order {order_id}, £{discount_val:.2f})")

            cursor.execute('''
                INSERT INTO payments (username, order_id, amount, status)
                VALUES (?, ?, ?, 'Completed')
            ''', (referrer, order_id, f"{amount_val:.2f}"))

            # NOTE: the friend's actual expiry is NOT extended here anymore.
            # It used to be bumped immediately in this table, but that never
            # touched the friend's real portal_users record - meaning their
            # account expiry was never actually extended at all. The real
            # extension now only happens once the admin accepts the renewal
            # job below, via accept_renewal_job().

            cursor.execute("""
                INSERT INTO referral_wallets (username, earned_balance, spent_balance)
                VALUES (?, ?, 0.0)
                ON CONFLICT(username) DO UPDATE SET
                    earned_balance = earned_balance + ?
            """, (referrer, FRIEND_RENEWAL_BONUS, FRIEND_RENEWAL_BONUS))

            cursor.execute('''
                INSERT INTO referral_transactions (username, friend_username, type, amount)
                VALUES (?, ?, ?, ?)
            ''', (referrer, friend_username, 'FRIEND_RENEWAL', FRIEND_RENEWAL_BONUS))

            conn.commit()

        if wallet_deduction_failed:
            send_telegram_alert_direct(
                f"<b>⚠️ WALLET DEDUCTION FAILED</b>\n"
                f"<b>User:</b> <code>{referrer}</code>\n"
                f"<b>Order ID:</b> <code>{order_id}</code>\n"
                f"£{discount_val:.2f} wallet credit could not be taken - please check their wallet."
            )

        # Create the job the admin will accept to actually extend the
        # friend's line on the real panel (see accept_renewal_job()).
        renewal_job_id = create_renewal_job(
            username=friend_username,
            renewal_type='friend',
            connections=connections,
            order_id=order_id,
            amount=f"{amount_val:.2f}",
            referrer_username=referrer
        )

        send_telegram_alert_direct(
            f"<b>🔁 FRIEND LINE RENEWAL PAID</b>\n"
            f"<b>Referrer:</b> <code>{referrer}</code>\n"
            f"<b>Friend Line:</b> <code>{friend_username}</code>\n"
            f"<b>Order ID:</b> <code>{order_id}</code>\n"
            f"<b>Paid:</b> £{amount_val:.2f}\n"
            f"<b>Wallet Used:</b> £{discount_val:.2f}\n"
            f"<b>Connections:</b> {connections}\n"
            f"<b>Status:</b> Pending manual extension",
            buttons=[("✅ Accept Renewal", f"accept_renewal:{renewal_job_id}")]
        )

        log_activity(referrer, f"Renewed friend line {friend_username} ({connections} conn, order {order_id})")

        return jsonify({'success': True, 'message': f"Friend line '{friend_username}' renewed. Admin will extend it on the IPTV panel."})
    except Exception as e:
        print("RENEW_FRIEND_LINE ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/remove_managed_friend', methods=['POST'])
def remove_managed_friend():
    """
    Referrer: remove a managed friend from their referral_friends list.
    Does NOT delete the friend from portal_users or anywhere else.
    """
    if not session.get('logged_in'):
        return jsonify({'success': False, 'message': 'Unauthorized'}), 401

    data = request.json or {}
    friend_username = (data.get('friend_username') or '').strip()
    if not friend_username:
        return jsonify({'success': False, 'message': 'Missing friend_username'}), 400

    referrer = session.get('username')
    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                DELETE FROM referral_friends
                WHERE LOWER(referrer_username)=LOWER(?)
                  AND LOWER(friend_username)=LOWER(?)
            """, (referrer.lower(), friend_username.lower()))
            deleted = cursor.rowcount
            conn.commit()

        if deleted == 0:
            return jsonify({'success': False, 'message': 'No matching managed friend found.'}), 404

        log_activity(referrer, f"Removed managed friend '{friend_username}'")
        send_telegram_alert_direct(
            f"<b>🗑 MANAGED FRIEND REMOVED</b>\n"
            f"<b>Referrer:</b> <code>{referrer}</code>\n"
            f"<b>Friend:</b> <code>{friend_username}</code>"
        )

        return jsonify({'success': True, 'message': f"'{friend_username}' removed from your managed list."})
    except Exception as e:
        print("REMOVE_MANAGED_FRIEND ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


# --- PAYMENT & WALLET OPERATIONS (DASHBOARD) ---

@app.route('/log_payment', methods=['POST'])
def log_payment():
    """
    Log IPTV renewal payment from PayPal (or free wallet redemption).
    Now verified server-side against PayPal directly before anything is
    written or credited.
    """
    if not session.get('logged_in'):
        return jsonify({'success': False, 'message': 'Unauthorized'}), 401

    data = request.json or {}
    username = session.get('username')
    order_id = (data.get('orderID') or '').strip()
    discount_str = (data.get('discount_redeemed') or '0').strip()
    connections = (data.get('connections') or '1').strip()

    if not order_id:
        return jsonify({'success': False, 'message': 'Missing orderID'}), 400

    try:
        discount_val = float(discount_str)
    except ValueError:
        discount_val = 0.0

    # Price comes from the server's own tier table, not whatever the browser sent.
    base_price = CONNECTION_TIER_PRICES.get(connections, 75.00)
    # Wallet credit can never be negative or more than the plan costs.
    discount_val = round(min(max(discount_val, 0.0), base_price), 2)

    # Reject a PayPal order_id that's already been logged for any payment.
    if order_id_already_used(order_id):
        return jsonify({'success': False, 'message': 'This order has already been processed.'}), 400

    # Check the user's real wallet balance before honoring any discount.
    if discount_val > 0:
        real_balance = get_wallet_balance(username)
        if discount_val > real_balance + 0.01:
            return jsonify({'success': False, 'message': 'Wallet discount exceeds your available balance.'}), 400

    expected_amount = round(max(0.0, base_price - discount_val), 2)

    if expected_amount <= 0:
        # Free wallet redemption path - no PayPal order exists at all, so there
        # is nothing to check with PayPal, but the wallet balance check above
        # already confirmed the "free" renewal is genuinely covered by credit.
        if not order_id.startswith("WALLET-FREE-REDEEM-"):
            return jsonify({'success': False, 'message': 'Invalid order reference for free redemption.'}), 400
    else:
        ok, result = verify_paypal_order(order_id, expected_amount, "GBP")
        if not ok:
            print(f"LOG_PAYMENT VERIFICATION FAILED for {username}: {result}")
            return jsonify({'success': False, 'message': 'Payment could not be verified.'}), 400

    amount_val = expected_amount

    try:
        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()

            wallet_deduction_failed = False
            if discount_val > 0 and not spend_wallet_credit(cursor, username, discount_val):
                conn.rollback()
                wallet_deduction_failed = True
                if expected_amount <= 0:
                    return jsonify({'success': False, 'message': 'Not enough wallet credit for this renewal.'}), 400
                # PayPal has already taken the rest of the payment, so still
                # log the renewal - flag it so the admin can check the wallet.
                print(f"LOG_PAYMENT WALLET DEDUCTION FAILED for {username} (order {order_id}, £{discount_val:.2f})")

            cursor.execute('''
                INSERT INTO payments (username, order_id, amount, status)
                VALUES (?, ?, ?, ?)
            ''', (username, order_id, f"{amount_val:.2f}", 'Pending Manual'))

            conn.commit()

        if wallet_deduction_failed:
            send_telegram_alert_direct(
                f"<b>⚠️ WALLET DEDUCTION FAILED</b>\n"
                f"<b>User:</b> <code>{username}</code>\n"
                f"<b>Order ID:</b> <code>{order_id}</code>\n"
                f"£{discount_val:.2f} wallet credit could not be taken - please check their wallet."
            )

        # Create the job the admin will accept to actually extend this
        # account's expiry on the real panel (see accept_renewal_job()).
        renewal_job_id = create_renewal_job(
            username=username,
            renewal_type='self',
            connections=connections,
            order_id=order_id,
            amount=f"{amount_val:.2f}"
        )

        readable_connections = f"{connections} connection{'s' if str(connections) != '1' else ''}"

        send_telegram_alert_direct(
            f"<b>💳 IPTV RENEWAL PAYMENT</b>\n"
            f"<b>User:</b> <code>{username}</code>\n"
            f"<b>Order ID:</b> <code>{order_id}</code>\n"
            f"<b>Plan:</b> {readable_connections}\n"
            f"<b>Paid:</b> £{amount_val:.2f}\n"
            f"<b>Wallet Used:</b> £{discount_val:.2f}\n"
            f"<b>Status:</b> Pending manual extension",
            buttons=[("✅ Accept Renewal", f"accept_renewal:{renewal_job_id}")]
        )

        log_activity(username, f"IPTV renewal payment logged (order {order_id}, {connections} conn)")

        return jsonify({'success': True, 'message': 'Payment logged; admin will extend your line.'})
    except Exception as e:
        print("LOG_PAYMENT ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/buy_spotify', methods=['POST'])
def buy_spotify():
    """
    Log a Spotify order and apply wallet discount.
    Now verified server-side against PayPal directly before anything is
    written or credited.
    """
    if not session.get('logged_in'):
        return jsonify({'success': False, 'message': 'Unauthorized'}), 401

    data = request.json or {}
    portal_user = session.get('username')
    order_id = (data.get('orderID') or '').strip()
    su = (data.get('spotify_username') or '').strip()
    sp = (data.get('spotify_password') or '').strip()
    discount_str = (data.get('discount_redeemed') or '0').strip()

    if not order_id or not su or not sp:
        return jsonify({'success': False, 'message': 'Missing Spotify details or orderID'}), 400

    try:
        discount_val = float(discount_str)
    except ValueError:
        discount_val = 0.0

    if order_id_already_used(order_id):
        return jsonify({'success': False, 'message': 'This order has already been processed.'}), 400

    real_balance = get_wallet_balance(portal_user)
    if discount_val > real_balance + 0.01:
        return jsonify({'success': False, 'message': 'Wallet discount exceeds your available balance.'}), 400

    amount_val = max(0.0, SPOTIFY_PRICE - discount_val)

    if amount_val > 0:
        ok, result = verify_paypal_order(order_id, amount_val, "GBP")
        if not ok:
            print(f"BUY_SPOTIFY VERIFICATION FAILED for {portal_user}: {result}")
            return jsonify({'success': False, 'message': 'Payment could not be verified.'}), 400

    try:
        encrypted_sp = encrypt_spotify_password(sp)

        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()

            cursor.execute('''
                INSERT INTO spotify_orders (
                    portal_username, spotify_username, spotify_password,
                    amount, discount_used, status
                )
                VALUES (?, ?, ?, ?, ?, ?)
            ''', (
                portal_user, su, encrypted_sp,
                amount_val, discount_val, 'Pending'
            ))
            new_spotify_order_id = cursor.lastrowid

            cursor.execute('''
                INSERT INTO payments (username, order_id, amount, status)
                VALUES (?, ?, ?, ?)
            ''', (portal_user, order_id, f"{amount_val:.2f}", 'Completed'))

            if discount_val > 0:
                cursor.execute('''
                    INSERT INTO referral_wallets (username, earned_balance, spent_balance)
                    VALUES (?, 0.0, ?)
                    ON CONFLICT(username) DO UPDATE SET
                        spent_balance = spent_balance + ?
                ''', (portal_user, discount_val, discount_val))

            conn.commit()

        send_telegram_alert_direct(
            f"<b>🎵 NEW SPOTIFY ORDER</b>\n"
            f"<b>Portal User:</b> <code>{portal_user}</code>\n"
            f"<b>Spotify User:</b> <code>{su}</code>\n"
            f"<b>Order ID:</b> <code>{order_id}</code>\n"
            f"<b>Paid:</b> £{amount_val:.2f}\n"
            f"<b>Wallet Used:</b> £{discount_val:.2f}\n"
            f"<b>Status:</b> Pending upgrade",
            buttons=[("✅ Mark Upgraded", f"mark_spotify:{new_spotify_order_id}")]
        )

        log_activity(portal_user, f"Spotify order logged for {su} (order {order_id})")

        return jsonify({'success': True, 'message': 'Spotify order logged.'})
    except Exception as e:
        print("BUY_SPOTIFY ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/create_referral_line', methods=['POST'])
def create_referral_line():
    """
    Create a new friend line + reward referrer.
    Requires and verifies a real PayPal order server-side before doing
    anything. The local portal account is NOT created here anymore - it's
    held as a pending job (new_line_jobs) until the admin has actually set
    the real line up on the panel and clicks Accept. This matches the same
    manual-confirmation pattern already used for renewal jobs.
    """
    if not session.get('logged_in'):
        return jsonify({'success': False, 'message': 'Unauthorized'}), 401

    data = request.json or {}
    referrer = session.get('username')
    first_name = (data.get('first_name') or '').strip()
    last_name = (data.get('last_name') or '').strip()
    phone = (data.get('phone') or '').strip()
    order_id = (data.get('orderID') or '').strip()

    if not first_name or not last_name or not phone:
        return jsonify({'success': False, 'message': 'Missing friend details'}), 400
    if not order_id:
        return jsonify({'success': False, 'message': 'Missing orderID'}), 400
    if order_id_already_used(order_id):
        return jsonify({'success': False, 'message': 'This order has already been processed.'}), 400

    ok, result = verify_paypal_order(order_id, REFERRAL_LINE_PRICE, "GBP")
    if not ok:
        print(f"CREATE_REFERRAL_LINE VERIFICATION FAILED for {referrer}: {result}")
        return jsonify({'success': False, 'message': 'Payment could not be verified.'}), 400

    try:
        # Username: "first-last" (lowercase, letters/numbers only), with a
        # numeric suffix only if that exact name is already taken.
        friend_username = generate_friend_username(first_name, last_name)
        # Password: 8 characters, lowercase letters and numbers only.
        plain_password = generate_friend_password()

        with connect_db(DB_FILE) as conn:
            cursor = conn.cursor()

            cursor.execute('''
                INSERT INTO new_line_jobs
                    (referrer_username, friend_username, friend_password, first_name, last_name, phone, order_id, amount, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Pending')
            ''', (referrer, friend_username, plain_password, first_name, last_name, phone, order_id, f"{REFERRAL_LINE_PRICE:.2f}"))
            new_line_job_id = cursor.lastrowid

            cursor.execute('''
                INSERT INTO referral_wallets (username, earned_balance, spent_balance)
                VALUES (?, ?, 0.0)
                ON CONFLICT(username) DO UPDATE SET
                    earned_balance = earned_balance + ?
            ''', (referrer, NEW_FRIEND_BONUS, NEW_FRIEND_BONUS))

            cursor.execute('''
                INSERT INTO referral_transactions (username, friend_username, type, amount)
                VALUES (?, ?, ?, ?)
            ''', (referrer, friend_username, 'NEW_FRIEND', NEW_FRIEND_BONUS))

            # This payment was never logged before. Logging it also means
            # order_id_already_used() correctly blocks a replay of this
            # exact order on any future request.
            cursor.execute('''
                INSERT INTO payments (username, order_id, amount, status)
                VALUES (?, ?, ?, 'Completed')
            ''', (referrer, order_id, f"{REFERRAL_LINE_PRICE:.2f}"))

            conn.commit()

        send_telegram_alert_direct(
            f"<b>🆕 NEW FRIEND LINE - NEEDS SETUP</b>\n"
            f"<b>Referrer:</b> <code>{referrer}</code>\n"
            f"<b>Friend:</b> <code>{first_name} {last_name}</code>\n"
            f"<b>Username to create:</b> <code>{friend_username}</code>\n"
            f"<b>Password to create:</b> <code>{plain_password}</code>\n"
            f"<b>Phone:</b> <code>{phone}</code>\n"
            f"<b>Order ID:</b> <code>{order_id}</code>\n"
            f"<b>Referrer Wallet Bonus:</b> £{NEW_FRIEND_BONUS:.2f}\n\n"
            f"⚠️ Create this line on the real panel, then tap Accept below (or in the admin panel).",
            buttons=[("✅ Accept Setup", f"accept_newline:{new_line_job_id}")]
        )

        log_activity(referrer, f"Requested new friend line '{friend_username}' (order {order_id}) - pending admin setup")

        setup_instructions = REFERRAL_SETUP_INSTRUCTIONS_TEMPLATE.format(
            username=friend_username,
            password=plain_password
        )

        return jsonify({
            'success': True,
            'generated_user': friend_username,
            'generated_pass': plain_password,
            'setup_instructions': setup_instructions
        })
    except Exception as e:
        print("CREATE_REFERRAL_LINE ERROR:", e)
        return jsonify({'success': False, 'message': str(e)}), 500
