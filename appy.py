"""SimplyRocks / Nags Head IPTV portal - entry point.

Render starts this with `gunicorn appy:app`. The app itself is built in
portal_core.py; each routes_*.py module adds one area's pages to it:

    routes_customer.py  - login, dashboard, media requests, reports, suggestions
    routes_billing.py   - payments, renewals, referrals, wallet, Spotify
    routes_admin.py     - admin console pages and actions
    routes_player.py    - TV player (iOS web player) and stream proxy
    routes_sports.py    - Sport tab: fixtures and team following
    routes_telegram.py  - Telegram webhook and account linking
    /account/theme      - customer portal theme and seasonal overlay (routes_customer.py)
    /sports/matchday    - today's followed-team fixtures (routes_customer.py)
    /service_status     - customer service status pill (routes_customer.py)

New routes go in the module for their area. Every route needs its
@app.route(...) line, or the page will 404.
"""
from portal_core import app  # noqa: F401  (gunicorn looks for appy:app)

import routes_customer  # noqa: F401,E402
import routes_billing  # noqa: F401,E402
import routes_admin  # noqa: F401,E402
import routes_player  # noqa: F401,E402
import routes_sports  # noqa: F401,E402
import routes_telegram  # noqa: F401,E402

if __name__ == '__main__':
    app.run(debug=False, port=5000)
