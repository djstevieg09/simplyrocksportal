"""Sport tab: football fixtures, team following.

Routes are registered on the shared Flask app from portal_core when
appy.py imports this module.
"""
from portal_core import (
    DB_FILE,
    FOOTBALL_API_KEY,
    FOOTBALL_COMPETITIONS,
    Thread,
    _football_api,
    app,
    datetime,
    json,
    jsonify,
    refresh_all_user_fixtures,
    refresh_team_fixture,
    request,
    session,
    sqlite3,
    timedelta,
)
from portal_themes import (
    apply_subscribe_theme,
    apply_unsubscribe_theme,
    backfill_missing_crests,
    default_crest_url,
    store_crest_url,
)
from team_themes import lookup_palette

# Competitions shown in the team picker
TEAM_PICKER_COMPETITIONS = {
    'PL': 'Premier League',
    'ELC': 'Championship',
}


@app.route('/sports/fixtures')
def sports_fixtures():
    """
    Return upcoming fixtures for PL and Championship for the next 14 days.
    Each match includes: id, home, away, date, competition, status.
    """
    if not session.get('logged_in'):
        return jsonify({'fixtures': []}), 401

    if not FOOTBALL_API_KEY:
        return jsonify({'fixtures': [], 'error': 'FOOTBALL_API_KEY not configured'})

    from datetime import timezone
    today = datetime.now().strftime('%Y-%m-%d')
    end = (datetime.now() + timedelta(days=14)).strftime('%Y-%m-%d')

    all_fixtures = []
    for comp_id, comp_name in FOOTBALL_COMPETITIONS.items():
        data = _football_api(
            f'competitions/{comp_id}/matches?dateFrom={today}&dateTo={end}&status=SCHEDULED,TIMED'
        )
        if not data:
            continue
        for m in data.get('matches', []):
            utc_date = m.get('utcDate', '')
            # Convert UTC to UK time (approximate — BST is UTC+1 in summer)
            try:
                dt_utc = datetime.strptime(utc_date, '%Y-%m-%dT%H:%M:%SZ')
                # Simple BST offset — proper tz handling not needed here
                from datetime import timezone as tz
                dt_local = dt_utc + timedelta(hours=1)
                date_display = dt_local.strftime('%a %d %b')
                time_display = dt_local.strftime('%H:%M')
            except Exception:
                date_display = utc_date[:10]
                time_display = utc_date[11:16]

            all_fixtures.append({
                'id': m.get('id'),
                'home': m['homeTeam'].get('shortName') or m['homeTeam'].get('name', ''),
                'away': m['awayTeam'].get('shortName') or m['awayTeam'].get('name', ''),
                'home_id': m['homeTeam'].get('id'),
                'away_id': m['awayTeam'].get('id'),
                'home_crest': m['homeTeam'].get('crest', ''),
                'away_crest': m['awayTeam'].get('crest', ''),
                'utc_date': utc_date,
                'date': date_display,
                'time': time_display,
                'competition': comp_name,
                'comp_id': comp_id,
                'status': m.get('status', ''),
            })

    all_fixtures.sort(key=lambda x: x['utc_date'])
    return jsonify({'fixtures': all_fixtures})


@app.route('/sports/teams')
def sports_teams():
    """Return all teams for PL and Championship for the team picker."""
    if not session.get('logged_in'):
        return jsonify({'teams': []}), 401

    teams = []
    seen_ids = set()
    for comp_id, comp_name in TEAM_PICKER_COMPETITIONS.items():
        data = _football_api(f'competitions/{comp_id}/teams')
        if not data:
            continue
        for t in data.get('teams', []):
            team_id = t.get('id')
            if team_id in seen_ids:
                continue
            seen_ids.add(team_id)
            team_name = t.get('shortName') or t.get('name', '')
            teams.append({
                'id': team_id,
                'name': team_name,
                'full_name': t.get('name', ''),
                'crest': t.get('crest', ''),
                'competition': comp_name,
                'comp_id': comp_id,
                'palette': lookup_palette(team_id, team_name),
            })

    teams.sort(key=lambda x: (x['competition'], x['name']))
    return jsonify({'teams': teams})


@app.route('/sports/my_teams')
def sports_my_teams():
    """Return the teams this user has subscribed to."""
    if not session.get('logged_in'):
        return jsonify({'teams': []}), 401
    username = session.get('username')
    backfill_missing_crests(DB_FILE, username)
    with sqlite3.connect(DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute(
            "SELECT team_id, team_name, league, crest_url FROM sports_team_subscriptions WHERE username = ?",
            (username,)
        )
        teams = []
        for row in cursor.fetchall():
            item = dict(row)
            item['crest_url'] = item.get('crest_url') or default_crest_url(item.get('team_id'))
            item['palette'] = lookup_palette(item.get('team_id'), item.get('team_name'))
            teams.append(item)
        return jsonify({'teams': teams})


@app.route('/sports/subscribe', methods=['POST'])
def sports_subscribe():
    """Subscribe to a team — user will get a 30-min pre-match alert via Telegram."""
    if not session.get('logged_in'):
        return jsonify({'success': False}), 401
    data = request.json or {}
    username = session.get('username')
    team_id = data.get('team_id')
    team_name = (data.get('team_name') or '').strip()
    league = (data.get('league') or '').strip()
    crest_url = (data.get('crest') or data.get('crest_url') or '').strip() or default_crest_url(team_id)
    if not team_id or not team_name:
        return jsonify({'success': False, 'message': 'Missing team info'}), 400
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.execute(
                'INSERT OR IGNORE INTO sports_team_subscriptions (username, team_id, team_name, league, crest_url) VALUES (?,?,?,?,?)',
                (username, team_id, team_name, league, crest_url)
            )
            conn.commit()
        store_crest_url(DB_FILE, username, team_id, crest_url)
        theme = apply_subscribe_theme(DB_FILE, username, team_id, team_name)
        # Refresh fixture cache in background — don't block the response
        Thread(target=refresh_team_fixture, args=(team_id, team_name), daemon=True).start()
        return jsonify({
            'success': True,
            'message': f'Subscribed to {team_name}',
            'theme': theme,
        })
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/sports/unsubscribe', methods=['POST'])
def sports_unsubscribe():
    """Unsubscribe from a team."""
    if not session.get('logged_in'):
        return jsonify({'success': False}), 401
    data = request.json or {}
    username = session.get('username')
    team_id = data.get('team_id')
    try:
        with sqlite3.connect(DB_FILE) as conn:
            conn.execute(
                'DELETE FROM sports_team_subscriptions WHERE username = ? AND team_id = ?',
                (username, team_id)
            )
            conn.commit()
        theme = apply_unsubscribe_theme(DB_FILE, username, team_id)
        return jsonify({'success': True, 'theme': theme})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/sports/refresh_fixtures', methods=['POST'])
def sports_refresh_fixtures():
    """Manually refresh fixtures for all teams the user follows."""
    if not session.get('logged_in'):
        return jsonify({'success': False}), 401
    username = session.get('username')
    def _do_refresh():
        refresh_all_user_fixtures(username)
    Thread(target=_do_refresh, daemon=True).start()
    return jsonify({'success': True, 'message': 'Refreshing fixtures in the background — check back in 15 seconds.'})


@app.route('/sports/next_fixtures')
def sports_next_fixtures():
    """Read cached fixtures from DB — instant response, no API calls."""
    if not session.get('logged_in'):
        return jsonify({'teams': []}), 401

    username = session.get('username')
    try:
        backfill_missing_crests(DB_FILE, username)
        with sqlite3.connect(DB_FILE) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                "SELECT team_id, team_name, league, next_fixture_json, next_channel, crest_url FROM sports_team_subscriptions WHERE username = ?",
                (username,)
            )
            rows = cursor.fetchall()

        teams = []
        for row in rows:
            fixtures = []
            if row['next_fixture_json']:
                try:
                    parsed = json.loads(row['next_fixture_json'])
                    # Handle both old single-fixture format and new list format
                    if isinstance(parsed, list):
                        fixtures = parsed
                    elif isinstance(parsed, dict):
                        parsed['channel'] = row['next_channel']
                        fixtures = [parsed]
                except Exception:
                    pass
            teams.append({
                'team_id': row['team_id'],
                'team_name': row['team_name'],
                'league': row['league'],
                'crest_url': row['crest_url'] or default_crest_url(row['team_id']),
                'palette': lookup_palette(row['team_id'], row['team_name']),
                'fixtures': fixtures,
            })

        return jsonify({'teams': teams})
    except Exception as e:
        return jsonify({'teams': [], 'error': str(e)})
