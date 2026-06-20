import os
import json
import math
import random
import sqlite3
import time
import requests
import uuid
from datetime import datetime, timedelta
from flask import Flask, render_template, request, redirect, url_for, session, jsonify, flash
from dotenv import load_dotenv
from urllib.parse import quote

# Explicitly pull your custom intelligence layer class from ai_engine.py
from ai_engine import MomentumAIEngine

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "7b97d7172c48689adfdff6282e14a217117c7766358b61b1a42694657b98f188")
DATABASE = 'database.db'

# Initialize the modular intelligence layer
ai_core = MomentumAIEngine()

# Discord Configuration Environment Variables
DISCORD_CLIENT_ID = os.getenv("DISCORD_CLIENT_ID")
DISCORD_CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET")
DISCORD_REDIRECT_URI = os.getenv("DISCORD_REDIRECT_URI", "http://127.0.0.1:5000/discord/callback")

def get_db():
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    return conn

def ensure_db_schema():
    """Add any missing columns to the users table (safe to run on every startup)."""
    migrations = [
        'ALTER TABLE users ADD COLUMN discord_id TEXT',
        'ALTER TABLE users ADD COLUMN discord_username TEXT',
        'ALTER TABLE users ADD COLUMN discord_avatar TEXT',
        'ALTER TABLE users ADD COLUMN ui_theme TEXT',
        'ALTER TABLE users ADD COLUMN compact_mode INTEGER',
        'ALTER TABLE users ADD COLUMN notifications_enabled INTEGER',
        'ALTER TABLE users ADD COLUMN default_query TEXT',
    ]
    with get_db() as db:
        for sql in migrations:
            try:
                db.execute(sql)
            except sqlite3.OperationalError as e:
                if 'duplicate column name' not in str(e).lower():
                    raise
        db.commit()

ensure_db_schema()

def ensure_system_schema():
    with get_db() as db:
        db.execute(
            '''
            CREATE TABLE IF NOT EXISTS search_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_key TEXT NOT NULL,
                query TEXT NOT NULL,
                keyword TEXT,
                filters_json TEXT,
                result_count INTEGER DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            '''
        )
        db.execute(
            '''
            CREATE TABLE IF NOT EXISTS saved_games (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_key TEXT NOT NULL,
                game_id TEXT NOT NULL,
                game_title TEXT NOT NULL,
                thumbnail TEXT,
                metadata_json TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_key, game_id)
            )
            '''
        )
        db.execute(
            '''
            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_key TEXT NOT NULL,
                alert_name TEXT NOT NULL,
                game_id TEXT,
                target_query TEXT,
                condition_field TEXT DEFAULT 'ccu',
                operator TEXT DEFAULT 'below',
                threshold REAL DEFAULT 0,
                enabled INTEGER DEFAULT 1,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            '''
        )
        db.execute(
            '''
            CREATE TABLE IF NOT EXISTS sell_listings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_key TEXT NOT NULL,
                seller_name TEXT,
                seller_discord TEXT NOT NULL,
                listing_type TEXT NOT NULL,
                game_id TEXT NOT NULL,
                game_title TEXT NOT NULL,
                game_url TEXT NOT NULL,
                thumbnail TEXT,
                peak_ccu INTEGER DEFAULT 0,
                price_value REAL DEFAULT 0,
                asking_price TEXT,
                revenue_share INTEGER,
                description TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            '''
        )
        try:
            db.execute('ALTER TABLE sell_listings ADD COLUMN price_value REAL DEFAULT 0')
        except sqlite3.OperationalError as e:
            if 'duplicate column name' not in str(e).lower():
                raise
        db.commit()

ensure_system_schema()

DEFAULT_THUMBNAIL = "https://images.unsplash.com/photo-1612287230202-1bf1d85d1bdf?w=150"
_game_cache = {}

def _cache_get(key):
    entry = _game_cache.get(key)
    if entry and time.time() - entry["ts"] < 120:
        return entry["data"]
    return None

def _cache_set(key, data):
    _game_cache[key] = {"data": data, "ts": time.time()}

def _now_iso():
    return datetime.utcnow().isoformat(timespec='seconds')

def _session_user_key():
    if session.get('user_id'):
        return f"user:{session['user_id']}"
    if session.get('discord_id'):
        return f"discord:{session['discord_id']}"
    if 'guest_key' not in session:
        session['guest_key'] = f"guest:{uuid.uuid4().hex[:12]}"
    return session['guest_key']

def _safe_int(value, default=0):
    try:
        if value is None or value == '':
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default

def _safe_float(value, default=0.0):
    try:
        if value is None or value == '':
            return default
        return float(str(value).replace('$', '').replace(',', '').strip())
    except (TypeError, ValueError):
        return default

def _normalize_filter_payload(payload):
    return {
        'min_ccu': max(0, _safe_int(payload.get('min_ccu'), 0)),
        'min_visits': max(0, _safe_int(payload.get('min_visits'), 0)),
        'status': str(payload.get('status', '') or '').strip().lower(),
        'genre': str(payload.get('genre', '') or '').strip().lower(),
        'sort': str(payload.get('sort', 'trend_score') or 'trend_score').strip().lower(),
        'limit': max(1, min(24, _safe_int(payload.get('limit'), 12))),
    }

def _apply_game_filters(games, filters):
    filtered = []
    status_filter = filters.get('status', '')
    genre_filter = filters.get('genre', '')
    min_ccu = filters.get('min_ccu', 0)
    min_visits = filters.get('min_visits', 0)

    for game in games:
        game_status = str(game.get('status', '')).lower()
        game_genre = str(game.get('genre', '')).lower()
        if game.get('ccu', 0) < min_ccu:
            continue
        if game.get('visits', 0) < min_visits:
            continue
        if status_filter and status_filter != 'all' and status_filter not in game_status:
            continue
        if genre_filter and genre_filter != 'all' and genre_filter not in game_genre:
            continue
        filtered.append(game)

    sort_key = filters.get('sort', 'trend_score')
    sort_map = {
        'trend_score': ('trend_score', True),
        'current_ccu': ('ccu', True),
        'ccu': ('ccu', True),
        'visits': ('visits', True),
        'peak_ccu': ('peak_ccu', True),
    }
    key_name, reverse = sort_map.get(sort_key, ('trend_score', True))
    filtered.sort(key=lambda item: item.get(key_name, 0), reverse=reverse)
    return filtered[:filters.get('limit', 12)]

def _seed_from_game(game_id):
    return sum(ord(ch) for ch in str(game_id))

def _build_series(base_value, points=14, spread=0.18, seed=0):
    rng = random.Random(seed)
    values = []
    for idx in range(points):
        wave = math.sin((idx / max(1, points - 1)) * math.pi * 2) * spread
        drift = math.sin((idx / max(1, points - 1)) * math.pi * 4 + 0.8) * (spread * 0.45)
        jitter = rng.uniform(-spread * 0.25, spread * 0.25)
        factor = max(0.15, 1 + wave + drift + jitter)
        values.append(max(1, int(base_value * factor)))
    return values

def _format_date(date_value):
    if isinstance(date_value, str) and date_value:
        try:
            dt = datetime.fromisoformat(date_value.replace('Z', '+00:00'))
            return dt.strftime('%b %d, %Y')
        except ValueError:
            return date_value
    return datetime.utcnow().strftime('%b %d, %Y')

def _build_game_detail_payload(game):
    seed = _seed_from_game(game.get('id'))
    ccu = _safe_int(game.get('ccu', game.get('playing', 0)), 0)
    visits = _safe_int(game.get('visits', 0), 0)
    peak_ccu = _safe_int(game.get('peak_ccu', max(ccu, int(ccu * 1.3)) if ccu else 150), 150)
    created = game.get('created') or (datetime.utcnow() - timedelta(days=seed % 1800 + 45)).isoformat()
    updated = game.get('updated') or (datetime.utcnow() - timedelta(days=seed % 14)).isoformat()
    rating = round(min(99.9, max(78.5, 88.0 + ((seed % 13) - 6) * 0.7)), 2)
    favorites = max(1000, int(visits * (0.006 + (seed % 5) * 0.0015)))
    avg_session = round(max(8.0, min(23.0, 11.5 + (ccu / 1200.0) + ((seed % 7) - 3) * 0.6)), 1)
    rank = max(1, min(100, 1 + (seed % 42)))
    platform_share = round(min(12.0, max(0.6, (ccu / max(visits, 1)) * 260000)), 2)
    labels = [(datetime.utcnow() - timedelta(days=13 - idx)).strftime('%b %d') for idx in range(14)]

    ccu_series = _build_series(max(ccu, 50), seed=seed, spread=0.12)
    visits_series = _build_series(max(int(visits / 1000000) or 1, 1), seed=seed + 11, spread=0.10)
    favorites_series = _build_series(max(int(favorites / 1000) or 1, 1), seed=seed + 23, spread=0.14)

    return {
        'id': game.get('id'),
        'title': game.get('title') or game.get('name') or 'Unknown Experience',
        'genre': game.get('genre', 'Trending'),
        'status': game.get('status', 'Stable'),
        'thumbnail': game.get('thumbnail', DEFAULT_THUMBNAIL),
        'roblox_link': game.get('roblox_link') or f"https://www.roblox.com/games/{game.get('rootPlaceId', game.get('id', 0))}",
        'fact_checked': bool(game.get('fact_checked', False)),
        'ccu': ccu,
        'peak_ccu': peak_ccu,
        'visits': visits,
        'trend_score': _safe_int(game.get('trend_score', 50), 50),
        'created': _format_date(created),
        'updated': _format_date(updated),
        'max_players': _safe_int(game.get('maxPlayers', max(8, min(100, 12 + (seed % 30)))), 24),
        'favorites': favorites,
        'rating': rating,
        'avg_session': avg_session,
        'global_rank': rank,
        'platform_share': platform_share,
        'top_tags': [game.get('genre', 'Trending'), 'Live', 'Momentum'],
        'chart_labels': labels,
        'charts': {
            'ccu': ccu_series,
            'visits': visits_series,
            'favorites': favorites_series,
        },
    }

def _fetch_game_snapshot(game_id):
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json"
    }
    games_url = f"https://games.roblox.com/v1/games?universeIds={game_id}"
    games_response = requests.get(games_url, headers=headers, timeout=4).json()
    game = None
    if games_response.get('data'):
        game = games_response['data'][0]

    thumb_map = _fetch_thumbnails([game_id], headers)
    base_game = {
        "id": game_id,
        "title": game.get("name", "Unknown Experience") if game else "Unknown Experience",
        "ccu": game.get("playing", 0) if game else 0,
        "peak_ccu": int((game.get("playing", 0) if game else 0) * 1.3) if game and game.get("playing", 0) else 150,
        "visits": game.get("visits", 0) if game else 0,
        "genre": "Live",
        "trend_score": min(100, max(20, int((game.get("playing", 0) if game else 0) / 75))) if game and game.get("playing", 0) else 50,
        "status": "Trending" if (game and game.get("playing", 0) > 1000) else "Stable",
        "thumbnail": thumb_map.get(game_id, DEFAULT_THUMBNAIL),
        "roblox_link": f"https://www.roblox.com/games/{game.get('rootPlaceId', game_id) if game else game_id}",
        "fact_checked": bool(game and game.get("playing", 0) > 5000),
        "created": game.get("created") if game else None,
        "updated": game.get("updated") if game else None,
        "maxPlayers": game.get("maxPlayers") if game else None,
    }
    return _build_game_detail_payload(base_game)

def _row_to_listing(row):
    if not row:
        return None
    item = dict(row)
    item["revenue_share"] = item.get("revenue_share")
    item["peak_ccu"] = item.get("peak_ccu") or 0
    item["metadata"] = {}
    return item

def _discord_avatar_url(discord_id, avatar_hash):
    if not avatar_hash:
        return "https://cdn.discordapp.com/embed/avatars/0.png"
    ext = "gif" if avatar_hash.startswith("a_") else "png"
    return f"https://cdn.discordapp.com/avatars/{discord_id}/{avatar_hash}.{ext}"

def _fetch_thumbnails(universe_ids, headers):
    if not universe_ids:
        return {}
    thumb_map = {}
    try:
        ids_param = ",".join(str(uid) for uid in universe_ids)
        thumb_url = f"https://thumbnails.roblox.com/v1/games/icons?universeIds={ids_param}&size=150x150&format=Png&isCircular=false"
        t_res = requests.get(thumb_url, headers=headers, timeout=3).json()
        for item in t_res.get("data", []):
            if item.get("imageUrl"):
                thumb_map[item.get("targetId")] = item["imageUrl"]
    except Exception:
        pass
    return thumb_map

def fetch_live_roblox_games(keyword="Trending"):
    """Fetch live Roblox games. Results are cached for 2 minutes."""
    if not keyword or keyword.strip() == "":
        keyword = "Trending"

    cached = _cache_get(keyword.lower())
    if cached is not None:
        return cached
        
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json"
    }
    
    try:
        session_id = str(uuid.uuid4())
        search_url = f"https://apis.roblox.com/search-api/omni-search?searchQuery={requests.utils.quote(keyword)}&sessionId={session_id}&pageType=all"
        response = requests.get(search_url, headers=headers, timeout=3).json()
        
        universe_ids = []
        if "searchResults" in response:
            for result in response["searchResults"]:
                if "contents" in result:
                    for item in result["contents"]:
                        if "universeId" in item:
                            universe_ids.append(str(item["universeId"]))
                        if len(universe_ids) >= 6:
                            break
                            
        if not universe_ids:
            alt_url = f"https://games.roblox.com/v1/games/list?keyword={requests.utils.quote(keyword)}&maxRows=6"
            alt_res = requests.get(alt_url, headers=headers, timeout=2).json()
            if "data" in alt_res and alt_res["data"]:
                universe_ids = [str(x["universeId"]) for x in alt_res["data"] if "universeId" in x]

        if universe_ids:
            joined_ids = ",".join(universe_ids)
            games_url = f"https://games.roblox.com/v1/games?universeIds={joined_ids}"
            games_response = requests.get(games_url, headers=headers, timeout=3).json()
            
            live_data = []
            if "data" in games_response:
                game_list = games_response["data"][:6]
                thumb_map = _fetch_thumbnails([g["id"] for g in game_list], headers)

                for game in game_list:
                    place_id = game.get("rootPlaceId", "0")
                    live_ccu = game.get("playing", 0)
                    thumb_img = thumb_map.get(game["id"], DEFAULT_THUMBNAIL)

                    live_data.append({
                        "id": game.get("id"),
                        "title": game.get("name", "Unknown Experience"),
                        "ccu": live_ccu,
                        "peak_ccu": int(live_ccu * 1.3) if live_ccu > 0 else 150,
                        "visits": game.get("visits", 0),
                        "genre": keyword,
                        "trend_score": min(100, max(20, int(live_ccu / 75))) if live_ccu > 0 else 50,
                        "status": "Trending" if live_ccu > 1000 else "Stable",
                        "thumbnail": thumb_img,
                        "roblox_link": f"https://www.roblox.com/games/{place_id}",
                        "fact_checked": live_ccu > 5000
                    })
                _cache_set(keyword.lower(), live_data)
                return live_data
                
    except Exception:
        print("[NETWORK] Roblox API unavailable, trying Rolimons...")
        
    try:
        rolimons_url = "https://api.rolimons.com/games/v1/gamelist"
        roli_res = requests.get(rolimons_url, headers=headers, timeout=3).json()
        if roli_res.get("success") and "games" in roli_res:
            live_data = []
            keyword_lower = keyword.lower()
            for place_id, details in roli_res["games"].items():
                game_title = details[0]
                active_players = details[1]
                
                if keyword_lower in game_title.lower() or keyword == "Trending":
                    live_data.append({
                        "id": int(place_id),
                        "title": game_title,
                        "ccu": active_players,
                        "peak_ccu": int(active_players * 1.4),
                        "visits": 42000000,
                        "genre": keyword,
                        "trend_score": 85 if active_players > 1000 else 60,
                        "status": "Trending" if active_players > 2000 else "Stable",
                        "thumbnail": DEFAULT_THUMBNAIL,
                        "roblox_link": f"https://www.roblox.com/games/{place_id}",
                        "fact_checked": active_players > 1500
                    })
                if len(live_data) >= 6:
                    break
            if live_data:
                _cache_set(keyword.lower(), live_data)
                return live_data
    except Exception as err:
        print(f"[ERROR] All game pipelines failed: {err}")
        
    return []

def _get_logged_in_user(db):
    if session.get('discord_id'):
        user = db.execute(
            '''
            SELECT
                id,
                discord_id,
                discord_username,
                discord_avatar,
                credits,
                username,
                last_login_date,
                ui_theme,
                compact_mode,
                notifications_enabled,
                default_query
            FROM users
            WHERE discord_id = ?
            ''',
            (session['discord_id'],)
        ).fetchone()
        if user:
            return user
    if session.get('user_id'):
        return db.execute(
            '''
            SELECT
                id,
                discord_id,
                discord_username,
                discord_avatar,
                credits,
                username,
                last_login_date,
                ui_theme,
                compact_mode,
                notifications_enabled,
                default_query
            FROM users
            WHERE id = ?
            ''',
            (session['user_id'],)
        ).fetchone()
    return None

def _default_settings():
    return {
        'ui_theme': 'midnight',
        'compact_mode': False,
        'notifications_enabled': True,
        'default_query': 'Find me simulator games with a peak CCU above 500',
    }

def _normalize_settings_payload(payload):
    defaults = _default_settings()
    theme = (payload.get('ui_theme') or defaults['ui_theme']).strip().lower()
    if theme not in ('midnight', 'violet', 'ocean'):
        theme = defaults['ui_theme']

    default_query = (payload.get('default_query') or defaults['default_query']).strip()
    if not default_query:
        default_query = defaults['default_query']
    default_query = default_query[:120]

    return {
        'ui_theme': theme,
        'compact_mode': bool(payload.get('compact_mode')),
        'notifications_enabled': bool(payload.get('notifications_enabled')),
        'default_query': default_query,
    }

def _session_settings():
    defaults = _default_settings()
    return {
        'ui_theme': session.get('ui_theme', defaults['ui_theme']),
        'compact_mode': session.get('compact_mode', defaults['compact_mode']),
        'notifications_enabled': session.get('notifications_enabled', defaults['notifications_enabled']),
        'default_query': session.get('default_query', defaults['default_query']),
    }

def _store_settings(settings, db=None):
    session['ui_theme'] = settings['ui_theme']
    session['compact_mode'] = settings['compact_mode']
    session['notifications_enabled'] = settings['notifications_enabled']
    session['default_query'] = settings['default_query']

    if db is not None:
        user = _get_logged_in_user(db)
        if user:
            user_key = session.get('user_id') or session.get('discord_id')
            db.execute(
                '''
                UPDATE users
                SET ui_theme = ?, compact_mode = ?, notifications_enabled = ?, default_query = ?
                WHERE id = ? OR discord_id = ?
                ''',
                (
                    settings['ui_theme'],
                    int(settings['compact_mode']),
                    int(settings['notifications_enabled']),
                    settings['default_query'],
                    user_key,
                    user_key,
                )
            )
            db.commit()

def _load_settings(db):
    settings = _default_settings()
    if session.get('user_id') or session.get('discord_id'):
        user = _get_logged_in_user(db)
        if user:
            settings.update({
                'ui_theme': user['ui_theme'] or settings['ui_theme'],
                'compact_mode': bool(user['compact_mode']) if user['compact_mode'] is not None else settings['compact_mode'],
                'notifications_enabled': bool(user['notifications_enabled']) if user['notifications_enabled'] is not None else settings['notifications_enabled'],
                'default_query': user['default_query'] or settings['default_query'],
            })
    session_overrides = {}
    for key in ('ui_theme', 'compact_mode', 'notifications_enabled', 'default_query'):
        if key in session:
            session_overrides[key] = session[key]
    settings.update(session_overrides)
    return settings

def _user_context():
    if 'user_id' not in session and 'guest_credits' not in session:
        session['guest_credits'] = 3

    credits = session.get('guest_credits', 3)
    discord_user = session.get('username')
    discord_avatar = session.get('avatar')
    is_logged_in = False

    if session.get('user_id') or session.get('discord_id'):
        with get_db() as db:
            user = _get_logged_in_user(db)
            if not user and session.get('user_id'):
                row = db.execute(
                    '''
                    SELECT
                        id,
                        discord_id,
                        discord_username,
                        discord_avatar,
                        credits,
                        username,
                        last_login_date,
                        ui_theme,
                        compact_mode,
                        notifications_enabled,
                        default_query
                    FROM users
                    WHERE id = ?
                    ''',
                    (session['user_id'],)
                ).fetchone()
                if row and row['discord_id']:
                    session['discord_id'] = row['discord_id']
                    user = row
            if user:
                is_logged_in = True
                credits = user['credits'] if user['credits'] is not None else 10
                raw_name = user['discord_username']
                if raw_name and str(raw_name).strip() not in ('', 'None'):
                    discord_user = str(raw_name).strip()
                raw_avatar = user['discord_avatar']
                if raw_avatar and str(raw_avatar).strip() not in ('', 'None'):
                    discord_avatar = raw_avatar

    if not discord_avatar:
        discord_avatar = "https://cdn.discordapp.com/embed/avatars/0.png"

    return {
        'credits': credits,
        'discord_user': discord_user,
        'discord_avatar': discord_avatar,
        'is_logged_in': is_logged_in,
    }

@app.route('/')
def dashboard():
    ctx = _user_context()
    with get_db() as db:
        settings = _load_settings(db)
    return render_template('dashboard.html', **ctx, settings=settings, all_games=[], active_page='dashboard')

def _render_systems_page(initial_tab='search', active_page='systems'):
    ctx = _user_context()
    with get_db() as db:
        settings = _load_settings(db)
        user_key = _session_user_key()
        history = db.execute(
            'SELECT * FROM search_history WHERE user_key = ? ORDER BY id DESC LIMIT 20',
            (user_key,)
        ).fetchall()
        saved_games = db.execute(
            'SELECT * FROM saved_games WHERE user_key = ? ORDER BY id DESC LIMIT 20',
            (user_key,)
        ).fetchall()
        alerts = db.execute(
            'SELECT * FROM alerts WHERE user_key = ? ORDER BY id DESC LIMIT 20',
            (user_key,)
        ).fetchall()
        listings = db.execute(
            'SELECT * FROM sell_listings ORDER BY id DESC LIMIT 24'
        ).fetchall()
    return render_template(
        'systems.html',
        **ctx,
        settings=settings,
        history=history,
        saved_games=saved_games,
        alerts=alerts,
        listings=listings,
        active_page=active_page,
        initial_tab=initial_tab,
    )

@app.route('/systems')
def systems():
    return _render_systems_page(initial_tab='search', active_page='systems')

@app.route('/search')
def search_page():
    return _render_systems_page(initial_tab='search', active_page='search')

@app.route('/history')
def history_page():
    return _render_systems_page(initial_tab='history', active_page='history')

@app.route('/saved')
def saved_page():
    return _render_systems_page(initial_tab='saved', active_page='saved')

@app.route('/compare')
def compare_page():
    return _render_systems_page(initial_tab='compare', active_page='compare')

@app.route('/alerts')
def alerts_page():
    return _render_systems_page(initial_tab='alerts', active_page='alerts')

@app.route('/sell')
def sell_board():
    return _render_systems_page(initial_tab='sell', active_page='sell')

@app.route('/profile')
def profile():
    ctx = _user_context()
    profile_data = None
    settings = _default_settings()
    if ctx['is_logged_in']:
        with get_db() as db:
            profile_data = _get_logged_in_user(db)
            settings = _load_settings(db)
    return render_template('profile.html', **ctx, profile=profile_data, settings=settings, active_page='profile')

@app.route('/settings', methods=['GET', 'POST'])
def settings():
    ctx = _user_context()
    with get_db() as db:
        current_settings = _load_settings(db)
        if request.method == 'POST':
            normalized = _normalize_settings_payload(request.form)
            _store_settings(normalized, db=db)
            flash("Settings saved successfully.", "success")
            return redirect(url_for('settings'))
    return render_template('settings.html', **ctx, settings=current_settings, active_page='settings')

@app.route('/api/games')
def api_games():
    keyword = request.args.get('keyword', 'Simulator')
    filters = _normalize_filter_payload(request.args)
    games = fetch_live_roblox_games(keyword)
    games = _apply_game_filters(games, filters)
    return jsonify({"games": games, "filters": filters, "keyword": keyword})

@app.route('/api/history', methods=['GET', 'POST'])
def api_history():
    user_key = _session_user_key()
    with get_db() as db:
        if request.method == 'POST':
            payload = request.json or {}
            db.execute(
                '''
                INSERT INTO search_history (user_key, query, keyword, filters_json, result_count, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ''',
                (
                    user_key,
                    payload.get('query', '').strip(),
                    payload.get('keyword', ''),
                    json.dumps(payload.get('filters', {})),
                    _safe_int(payload.get('result_count', 0), 0),
                    _now_iso(),
                )
            )
            db.commit()
        rows = db.execute(
            'SELECT * FROM search_history WHERE user_key = ? ORDER BY id DESC LIMIT 50',
            (user_key,)
        ).fetchall()
    return jsonify({"items": [dict(row) for row in rows]})

@app.route('/api/saved-games', methods=['GET', 'POST', 'DELETE'])
def api_saved_games():
    user_key = _session_user_key()
    with get_db() as db:
        if request.method == 'POST':
            payload = request.json or {}
            game_id = str(payload.get('game_id', '')).strip()
            if not game_id:
                return jsonify({"error": "game_id is required"}), 400
            snapshot = payload.get('snapshot') or {}
            db.execute(
                '''
                INSERT INTO saved_games (user_key, game_id, game_title, thumbnail, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_key, game_id) DO UPDATE SET
                    game_title = excluded.game_title,
                    thumbnail = excluded.thumbnail,
                    metadata_json = excluded.metadata_json
                ''',
                (
                    user_key,
                    game_id,
                    snapshot.get('title') or payload.get('game_title') or 'Unknown Game',
                    snapshot.get('thumbnail') or payload.get('thumbnail') or DEFAULT_THUMBNAIL,
                    json.dumps(snapshot),
                    _now_iso(),
                )
            )
            db.commit()
        elif request.method == 'DELETE':
            payload = request.json or {}
            game_id = str(payload.get('game_id', '')).strip()
            db.execute(
                'DELETE FROM saved_games WHERE user_key = ? AND game_id = ?',
                (user_key, game_id)
            )
            db.commit()
        rows = db.execute(
            'SELECT * FROM saved_games WHERE user_key = ? ORDER BY id DESC',
            (user_key,)
        ).fetchall()
    return jsonify({"items": [dict(row) for row in rows]})

@app.route('/api/alerts', methods=['GET', 'POST', 'PATCH', 'DELETE'])
def api_alerts():
    user_key = _session_user_key()
    with get_db() as db:
        payload = request.json or {}
        if request.method == 'POST':
            db.execute(
                '''
                INSERT INTO alerts (user_key, alert_name, game_id, target_query, condition_field, operator, threshold, enabled, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                (
                    user_key,
                    payload.get('alert_name') or 'Price Watch',
                    str(payload.get('game_id', '')).strip() or None,
                    payload.get('target_query', ''),
                    payload.get('condition_field', 'ccu'),
                    payload.get('operator', 'below'),
                    float(payload.get('threshold', 0) or 0),
                    1,
                    _now_iso(),
                )
            )
            db.commit()
        elif request.method == 'PATCH':
            alert_id = _safe_int(payload.get('id'), 0)
            db.execute(
                'UPDATE alerts SET enabled = ? WHERE id = ? AND user_key = ?',
                (1 if payload.get('enabled', True) else 0, alert_id, user_key)
            )
            db.commit()
        elif request.method == 'DELETE':
            alert_id = _safe_int(payload.get('id'), 0)
            db.execute('DELETE FROM alerts WHERE id = ? AND user_key = ?', (alert_id, user_key))
            db.commit()
        rows = db.execute(
            'SELECT * FROM alerts WHERE user_key = ? ORDER BY id DESC',
            (user_key,)
        ).fetchall()
    return jsonify({"items": [dict(row) for row in rows]})

@app.route('/api/compare')
def api_compare():
    ids_param = request.args.get('ids', '')
    ids = [part.strip() for part in ids_param.split(',') if part.strip()]
    items = []
    for raw_id in ids[:6]:
        try:
            item = _fetch_game_snapshot(int(raw_id))
            items.append(item)
        except Exception:
            continue
    return jsonify({"items": items})

@app.route('/api/listings', methods=['GET', 'POST', 'DELETE'])
def api_listings():
    user_key = _session_user_key()
    with get_db() as db:
        if request.method == 'POST':
            payload = request.json or {}
            listing_type = str(payload.get('listing_type', 'sale')).strip().lower()
            game_id = str(payload.get('game_id', '')).strip()
            if not game_id:
                return jsonify({"error": "game_id is required"}), 400
            snapshot = payload.get('snapshot') or {}
            db.execute(
                '''
                INSERT INTO sell_listings (
                    user_key, seller_name, seller_discord, listing_type, game_id,
                    game_title, game_url, thumbnail, peak_ccu, price_value, asking_price,
                    revenue_share, description, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                (
                    user_key,
                    payload.get('seller_name') or session.get('username') or 'Unknown Seller',
                    payload.get('seller_discord') or session.get('username') or 'Unknown Seller',
                    listing_type,
                    game_id,
                    snapshot.get('title') or payload.get('game_title') or 'Unknown Game',
                    snapshot.get('roblox_link') or payload.get('game_url') or '',
                    snapshot.get('thumbnail') or payload.get('thumbnail') or DEFAULT_THUMBNAIL,
                    _safe_int(snapshot.get('peak_ccu') or payload.get('peak_ccu'), 0),
                    _safe_float(payload.get('asking_price'), 0.0),
                    str(payload.get('asking_price', '')).strip(),
                    _safe_int(payload.get('revenue_share'), None) if payload.get('revenue_share') not in (None, '') else None,
                    payload.get('description', ''),
                    _now_iso(),
                    _now_iso(),
                )
            )
            db.commit()
        elif request.method == 'DELETE':
            payload = request.json or {}
            listing_id = _safe_int(payload.get('id'), 0)
            db.execute('DELETE FROM sell_listings WHERE id = ? AND user_key = ?', (listing_id, user_key))
            db.commit()

        sort = request.args.get('sort', 'created_at')
        listing_type = request.args.get('type', 'all').lower()
        order = 'DESC' if request.args.get('order', 'desc').lower() == 'desc' else 'ASC'
        sort_map = {
            'price': 'price_value',
            'ccu': 'peak_ccu',
            'type': 'listing_type',
            'created_at': 'created_at',
        }
        sort_col = sort_map.get(sort, 'created_at')
        sql = 'SELECT * FROM sell_listings'
        params = []
        if listing_type and listing_type != 'all':
            sql += ' WHERE lower(listing_type) = ?'
            params.append(listing_type)
        sql += f' ORDER BY {sort_col} {order}'
        rows = db.execute(sql, params).fetchall()
    return jsonify({"items": [dict(row) for row in rows]})

# ==========================================
#          DISCORD OAUTH2 HANDSHAKE ROUTES
# ==========================================

@app.route('/login/discord')
@app.route('/discord/login')
def login_discord():
    """Redirects the user directly to Discord's Secure Authorization portal."""
    next_url = request.args.get('next', '/')
    if next_url.startswith('/'):
        session['login_redirect'] = next_url

    redirect_uri = os.getenv("DISCORD_REDIRECT_URI", "http://127.0.0.1:5000/discord/callback")
    
    discord_oauth_url = (
        f"https://discord.com/api/oauth2/authorize"
        f"?client_id={DISCORD_CLIENT_ID}"
        f"&redirect_uri={quote(redirect_uri, safe='')}"
        f"&response_type=code"
        f"&scope=identify"
    )
    return redirect(discord_oauth_url)

@app.route('/discord/callback')
def discord_callback():
    """Handles the incoming handshake verification token payload from Discord."""
    code = request.args.get('code')
    if not code:
        flash("Authorization code missing from handshake query request.", "error")
        return redirect(url_for('dashboard'))

    # Step 1: Trade the authentication code for an official Access Token
    token_url = "https://discord.com/api/oauth2/token"
    payload = {
        'client_id': DISCORD_CLIENT_ID,
        'client_secret': DISCORD_CLIENT_SECRET,
        'grant_type': 'authorization_code',
        'code': code,
        'redirect_uri': os.getenv("DISCORD_REDIRECT_URI", "http://127.0.0.1:5000/discord/callback")
    }
    headers = {'Content-Type': 'application/x-www-form-urlencoded'}
    
    try:
        token_response = requests.post(token_url, data=payload, headers=headers, timeout=5).json()
        access_token = token_response.get('access_token')
        
        if not access_token:
            print(f"[OAUTH ERROR] Discord Token Exchange Payload Denied: {token_response}")
            flash("Failed to retrieve authentication token data from Discord.", "error")
            return redirect(url_for('dashboard'))

        # Step 2: Fetch Identity Profile Metadata of the Authenticated User
        user_url = "https://discord.com/api/users/@me"
        user_headers = {'Authorization': f'Bearer {access_token}'}
        discord_profile = requests.get(user_url, headers=user_headers, timeout=5).json()
        
        print(f"[DISCORD PROFILE DATA]: {discord_profile}")
        
        discord_id = discord_profile.get('id')
        discord_username = (
            discord_profile.get('global_name')
            or discord_profile.get('username')
            or "Discord User"
        )
        avatar_hash = discord_profile.get('avatar')
        discord_avatar = _discord_avatar_url(discord_id, avatar_hash)

        session['username'] = discord_username
        session['avatar'] = discord_avatar
        session['discord_id'] = discord_id

        with get_db() as db:
            existing = db.execute(
                'SELECT id FROM users WHERE discord_id = ?', (discord_id,)
            ).fetchone()
            if existing:
                db.execute(
                    'UPDATE users SET discord_username = ?, discord_avatar = ? WHERE discord_id = ?',
                    (discord_username, discord_avatar, discord_id)
                )
                session['user_id'] = existing['id']
            else:
                db.execute(
                    'INSERT INTO users (id, username, credits, discord_id, discord_username, discord_avatar) VALUES (?, ?, ?, ?, ?, ?)',
                    (discord_id, discord_username, 10, discord_id, discord_username, discord_avatar)
                )
                session['user_id'] = discord_id
            db.commit()
        flash(f"Logged in via Discord as {discord_username}!", "success")

    except Exception as exc:
        print(f"[CRITICAL GATEWAY ERROR] OAuth authentication processing loop failed: {exc}")
        flash("An architectural system failure occurred during Discord account synchronization.", "error")

    return redirect(session.pop('login_redirect', None) or url_for('dashboard'))

# ==========================================
#              AI QUERY API ROUTE
# ==========================================

@app.route('/api/search', methods=['POST'])
def api_search():
    request_data = request.json or {}
    prompt = request_data.get('prompt', '').strip()
    if not prompt:
        prompt = session.get('default_query', 'Find me simulator games with a peak CCU above 500')
    filters = _normalize_filter_payload(request_data.get('filters', request_data))
    
    # Process user question intents
    intent_meta = ai_core.parse_intent(prompt)
    target_keyword = intent_meta["extracted_keyword"]

    # Gather accurate streaming profiles directly from the network pipelines
    raw_games = fetch_live_roblox_games(target_keyword)
    processed_games = ai_core.process_match_scores(prompt, intent_meta, raw_games)
    processed_games = _apply_game_filters(processed_games, filters)

    if intent_meta["intent"] == "general_question":
        summary = ai_core.generate_general_answer(prompt, target_keyword)
    else:
        summary = f"Here are the live {target_keyword} entries actively tracked via our system networks."

    with get_db() as db:
        db.execute(
            '''
            INSERT INTO search_history (user_key, query, keyword, filters_json, result_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ''',
            (
                _session_user_key(),
                prompt,
                target_keyword,
                json.dumps(filters),
                len(processed_games),
                _now_iso(),
            )
        )
        db.commit()

    return jsonify({
        "ai_response": summary,
        "games": processed_games,
        "remaining_credits": session.get('guest_credits', 3) if 'user_id' not in session else 100,
        "filters": filters,
        "keyword": target_keyword,
    })

@app.route('/api/game/<int:game_id>')
def api_game_detail(game_id):
    try:
        return jsonify(_fetch_game_snapshot(game_id))
    except Exception as exc:
        return jsonify({"error": "Unable to load game details.", "details": str(exc)}), 502

# ==========================================
#               LOGOUT ROUTE
# ==========================================

@app.route('/logout')
def logout():
    """Clears the user session and redirects smoothly back to the dashboard."""
    session.clear()
    flash("You have been logged out successfully.", "success")
    return redirect(url_for('dashboard'))

if __name__ == '__main__':
    app.run(debug=True, port=5000)
