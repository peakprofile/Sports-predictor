import json
import math
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import re
import urllib.request

os.makedirs("data", exist_ok=True)
LOCKED_PLAYS_PATH = "data/locked_plays.json"
HISTORY_PATH = "data/history.json"

LEAGUES = {
    "NBA": {
        "scoreboard": "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard",
        "injuries": "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries",
        "home_advantage": 0.035,
        "leaders": "https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba/seasons/{season}/types/2/leaders",
        "star_categories": {"pointsPerGame": 3.0, "PER": 3.0, "minutesPerGame": 1.8},
    },
    "NHL": {
        "scoreboard": "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/scoreboard",
        "injuries": "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/injuries",
        "home_advantage": 0.025,
        "leaders": "https://sports.core.api.espn.com/v2/sports/hockey/leagues/nhl/seasons/{season}/types/2/leaders",
        "star_categories": {"points": 3.0, "goals": 2.5, "wins": 2.5, "savePct": 2.0},
    },
}

INJURY_WEIGHTS = {
    "Out": 0.040,
    "Injured Reserve": 0.040,
    "Suspension": 0.035,
    "Doubtful": 0.028,
    "Questionable": 0.015,
    "Day-To-Day": 0.015,
}


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_record(record_str: str) -> float:
    try:
        parts = record_str.split("-")
        wins, losses = int(parts[0]), int(parts[1])
        total = wins + losses
        return wins / total if total > 0 else 0.500
    except Exception:
        return 0.500


def fmt_ml(val):
    if val is None or val == "":
        return "N/A"
    try:
        n = int(float(val))
        return f"+{n}" if n > 0 else str(n)
    except Exception:
        return str(val)


def extract_odds(comp: dict) -> dict:
    """Safely extracts Spread, Total (O/U), and Moneylines from ESPN scoreboard odds."""
    odds_list = comp.get("odds", [])
    if not odds_list:
        return {
            "provider": None,
            "spread": "N/A",
            "total": "N/A",
            "home_ml": "N/A",
            "away_ml": "N/A",
        }

    o = odds_list[0]
    home_ml = o.get("homeTeamOdds", {}).get("moneyLine")
    away_ml = o.get("awayTeamOdds", {}).get("moneyLine")
    if home_ml is None:
        home_ml = o.get("moneyline", {}).get("home", {}).get("close", {}).get("odds")
    if away_ml is None:
        away_ml = o.get("moneyline", {}).get("away", {}).get("close", {}).get("odds")
    spread_details = o.get("details")  # e.g., "BOS -6.5"
    over_under = o.get("overUnder")

    return {
        "provider": o.get("provider", {}).get("name", "Consensus"),
        "spread": spread_details if spread_details else "N/A",
        "total": f"O/U {over_under}" if over_under is not None else "N/A",
        "home_ml": fmt_ml(home_ml),
        "away_ml": fmt_ml(away_ml),
        "home_spread": o.get("spread"),
        "spread_odds": fmt_ml(o.get("pointSpread", {}).get("home", {}).get("close", {}).get("odds")),
        "total_odds": fmt_ml(o.get("total", {}).get("over", {}).get("close", {}).get("odds")),
        "home_spread_odds": fmt_ml(o.get("pointSpread", {}).get("home", {}).get("close", {}).get("odds")),
        "away_spread_odds": fmt_ml(o.get("pointSpread", {}).get("away", {}).get("close", {}).get("odds")),
        "over_odds": fmt_ml(o.get("total", {}).get("over", {}).get("close", {}).get("odds")),
        "under_odds": fmt_ml(o.get("total", {}).get("under", {}).get("close", {}).get("odds")),
    }


def american_to_implied_prob(ml_str: str):
    """Converts American moneyline string (e.g. '-150', '+130') to implied win probability (0–1)."""
    if not ml_str or ml_str == "N/A":
        return None
    try:
        ml = float(ml_str.replace("+", ""))
        if ml > 0:
            return 100.0 / (ml + 100.0)
        return abs(ml) / (abs(ml) + 100.0)
    except Exception:
        return None


def calculate_edge(home_name: str, away_name: str, home_prob: float, away_prob: float, odds: dict) -> dict:
    """Compares model win probability to sportsbook implied probability and returns the best edge."""
    home_imp = american_to_implied_prob(odds.get("home_ml"))
    away_imp = american_to_implied_prob(odds.get("away_ml"))

    edges = []
    if home_imp is not None:
        edges.append((home_name, round((home_prob - home_imp) * 100, 1), round(home_imp * 100, 1)))
    if away_imp is not None:
        edges.append((away_name, round((away_prob - away_imp) * 100, 1), round(away_imp * 100, 1)))

    if not edges:
        return {"team": None, "edge_pct": None, "implied_pct": None, "is_value": False}

    best_team, best_edge, best_imp = max(edges, key=lambda x: x[1])
    return {
        "team": best_team,
        "edge_pct": best_edge,
        "implied_pct": best_imp,
        "is_value": best_edge >= 10.0,  # Flags games with >= 10% model edge as value plays
    }


LEAGUE_BASE_SCORING = {
    "NBA": {
        "avg_pts": 113.5,
        "form_scale": 16.0,
        "home_edge": 2.5,
        "inj_scale": 30.0,
        "spread_min_edge": 0.5,   # Min points of edge to flag a spread play
        "total_min_edge": 1.0,    # Min points of edge to flag an O/U play
    },
    "NHL": {
        "avg_pts": 3.05,
        "form_scale": 1.2,
        "home_edge": 0.25,
        "inj_scale": 2.8,
        "spread_min_edge": 0.15,  # Min goals of edge to flag a puckline play
        "total_min_edge": 0.25,   # Min goals of edge to flag an O/U play
    },
}


def parse_spread_number(spread_str: str, home_name: str, home_abbr: str = ""):
    """
    Parses strings like 'BOS -6.5', 'Boston Celtics -6.5', or 'TOR +3.5'
    into a spread relative to the HOME team (negative = home favored).
    """
    if not spread_str or spread_str == "N/A":
        return None
    m = re.search(r"([+-]?\d+(?:\.\d+)?)", spread_str)
    if not m:
        return None
    val = float(m.group(1))
    s_low = spread_str.lower()
    h_low = home_name.lower()
    abbr_low = (home_abbr or "").strip().lower()

    mentions_home = (
        (abbr_low and re.search(rf"\b{re.escape(abbr_low)}\b", s_low))
        or any(word in s_low for word in h_low.split() if len(word) > 2)
    )
    return val if mentions_home else -val


def parse_total_number(total_str: str):
    if not total_str or total_str == "N/A":
        return None
    m = re.search(r"(\d+(?:\.\d+)?)", total_str)
    return float(m.group(1)) if m else None


def project_spread_and_total(
    sport: str,
    home_name: str,
    away_name: str,
    home_form: float,
    away_form: float,
    home_inj_pen: float,
    away_inj_pen: float,
    odds: dict,
    home_abbr: str = "",
) -> dict:
    cfg = LEAGUE_BASE_SCORING[sport]

    home_exp = (
        cfg["avg_pts"]
        + (home_form - 0.5) * cfg["form_scale"]
        + cfg["home_edge"]
        - (home_inj_pen * cfg["inj_scale"])
    )
    away_exp = (
        cfg["avg_pts"]
        + (away_form - 0.5) * cfg["form_scale"]
        - (away_inj_pen * cfg["inj_scale"])
    )

    proj_margin = round(home_exp - away_exp, 1)
    proj_total = round(home_exp + away_exp, 1)

    # Prefer ESPN's numeric home line; NHL details strings are moneyline-style ('PHI -155')
    home_spread = odds.get("home_spread")
    if home_spread is None:
        home_spread = parse_spread_number(odds.get("spread"), home_name, home_abbr)
    spread_pick = "No Line"
    spread_edge = None
    if home_spread is not None:
        # Positive cover_diff means home beats the spread (e.g., proj_margin +6 > -4 line)
        cover_diff = round(proj_margin + home_spread, 1)
        spread_edge = cover_diff
        if cover_diff >= cfg["spread_min_edge"]:
            spread_pick = f"{home_name} {home_spread:+g}"
        elif cover_diff <= -cfg["spread_min_edge"]:
            spread_pick = f"{away_name} {-home_spread:+g}"
        else:
            spread_pick = f"Lean {home_name if cover_diff >= 0 else away_name}"

    total_line = parse_total_number(odds.get("total"))
    total_pick = "No Line"
    total_edge = None
    if total_line is not None:
        diff = round(proj_total - total_line, 1)
        total_edge = diff
        if diff >= cfg["total_min_edge"]:
            total_pick = f"OVER {total_line:g}"
        elif diff <= -cfg["total_min_edge"]:
            total_pick = f"UNDER {total_line:g}"
        else:
            total_pick = f"Lean {'OVER' if diff >= 0 else 'UNDER'} {total_line:g}"

    return {
        "proj_home": round(home_exp, 1),
        "proj_away": round(away_exp, 1),
        "proj_margin": proj_margin,
        "proj_total": proj_total,
        "spread_pick": spread_pick,
        "spread_edge": spread_edge,
        "total_pick": total_pick,
        "total_edge": total_edge,
    }


def fetch_star_multipliers(cfg: dict) -> dict:
    """Maps athlete id -> injury weight multiplier from league leader boards.

    A top-5 scorer's absence counts up to 3x a role player's; top 25 counts
    at least 1.5x. Players on no leader board keep the base weight (1.0).
    """
    now = datetime.now(timezone.utc)
    season = now.year + 1 if now.month >= 7 else now.year
    multipliers = {}
    try:
        data = fetch_json(cfg["leaders"].format(season=season))
    except Exception as e:
        print(f"Error fetching leaders: {e}")
        return multipliers
    for category in data.get("categories", []):
        top_mult = cfg["star_categories"].get(category.get("name"))
        if not top_mult:
            continue
        for rank, leader in enumerate(category.get("leaders", []), start=1):
            ref = leader.get("athlete", {}).get("$ref", "")
            m = re.search(r"/athletes/(\d+)", ref)
            if not m:
                continue
            if rank <= 5:
                mult = top_mult
            elif rank <= 10:
                mult = max(1.5, top_mult - 0.5)
            else:
                mult = 1.5
            athlete_id = m.group(1)
            multipliers[athlete_id] = max(multipliers.get(athlete_id, 1.0), mult)
    print(f"Star multipliers loaded for {len(multipliers)} players")
    return multipliers


def athlete_id_from_injury(item: dict):
    for link in item.get("athlete", {}).get("links", []):
        m = re.search(r"/id/(\d+)/", link.get("href", ""))
        if m:
            return m.group(1)
    return None


def fetch_league_injuries(url: str, star_multipliers: dict = None) -> dict:
    star_multipliers = star_multipliers or {}
    injury_map = {}
    try:
        data = fetch_json(url)
    except Exception as e:
        print(f"Error fetching injuries from {url}: {e}")
        return injury_map

    for team_entry in data.get("injuries", []):
        team_name = norm_team(team_entry.get("displayName", ""))
        if not team_name:
            continue

        penalty = 0.0
        flagged = []

        for item in team_entry.get("injuries", []):
            status = item.get("status", "Day-To-Day")
            athlete = item.get("athlete", {}).get("displayName", "Unknown")
            pos = item.get("athlete", {}).get("position", {}).get("abbreviation", "")
            weight = INJURY_WEIGHTS.get(status, 0.01)
            weight *= star_multipliers.get(athlete_id_from_injury(item), 1.0)

            penalty += weight
            label = f"{athlete} ({pos}) — {status}" if pos else f"{athlete} — {status}"
            flagged.append(label)

        injury_map[team_name] = {
            "penalty": min(penalty, 0.22),
            "list": flagged,
        }

    return injury_map


def logistic_win_prob(home_rating: float, away_rating: float) -> float:
    diff = home_rating - away_rating
    return 1.0 / (1.0 + math.exp(-diff * 3.0))


def norm_team(name: str) -> str:
    return (
        name.lower()
        .replace("los angeles", "la")
        .replace("new york", "ny")
        .replace(".", "")
        .strip()
    )


ODDS_API_SPORTS = {"NBA": "basketball_nba", "NHL": "icehockey_nhl"}


def fetch_the_odds_api(sport: str) -> dict:
    """Live odds from The Odds API, keyed 'norm(home)|norm(away)'.

    Needs ODDS_API_KEY in the environment (GitHub Actions secret).
    Returns {} when no key is set, so ESPN odds remain the fallback.
    """
    api_key = os.environ.get("ODDS_API_KEY")
    if not api_key:
        return {}
    url = (
        f"https://api.the-odds-api.com/v4/sports/{ODDS_API_SPORTS[sport]}/odds"
        f"?apiKey={api_key}&regions=us&markets=h2h,spreads,totals&oddsFormat=american"
    )
    try:
        events = fetch_json(url)
    except Exception as e:
        print(f"Error fetching Odds API {sport}: {e}")
        return {}

    odds_map = {}
    for event in events:
        home = event.get("home_team", "")
        away = event.get("away_team", "")
        if not home or not away:
            continue
        # Prefer a bookmaker offering all three markets
        book = None
        for candidate in event.get("bookmakers", []):
            markets = {m["key"] for m in candidate.get("markets", [])}
            if {"h2h", "spreads", "totals"} <= markets:
                book = candidate
                break
        if book is None and event.get("bookmakers"):
            book = event["bookmakers"][0]
        if book is None:
            continue

        home_ml = away_ml = None
        home_spread = None
        total = None
        spread_odds = total_odds = None
        home_spread_odds = away_spread_odds = over_odds = under_odds = None
        for market in book.get("markets", []):
            outcomes = {o["name"]: o for o in market.get("outcomes", [])}
            if market["key"] == "h2h":
                home_ml = outcomes.get(home, {}).get("price")
                away_ml = outcomes.get(away, {}).get("price")
            elif market["key"] == "spreads":
                home_spread = outcomes.get(home, {}).get("point")
                spread_odds = fmt_ml(outcomes.get(home, {}).get("price"))
                home_spread_odds = spread_odds
                away_spread_odds = fmt_ml(outcomes.get(away, {}).get("price"))
            elif market["key"] == "totals":
                over = outcomes.get("Over", {})
                if over.get("point") is not None:
                    total = f"O/U {over['point']:g}"
                total_odds = fmt_ml(over.get("price"))
                over_odds = total_odds
                under_odds = fmt_ml(outcomes.get("Under", {}).get("price"))

        spread_str = "N/A"
        if home_spread is not None:
            fav = home if home_spread < 0 else away
            spread_str = f"{fav} {min(home_spread, -home_spread):g}"

        odds_map[f"{norm_team(home)}|{norm_team(away)}"] = {
            "provider": book.get("title", "Odds API"),
            "spread": spread_str,
            "total": total or "N/A",
            "home_ml": fmt_ml(home_ml),
            "away_ml": fmt_ml(away_ml),
            "home_spread": home_spread,
            "spread_odds": spread_odds,
            "total_odds": total_odds,
            "home_spread_odds": home_spread_odds,
            "away_spread_odds": away_spread_odds,
            "over_odds": over_odds,
            "under_odds": under_odds,
        }
    print(f"{sport}: Odds API loaded {len(odds_map)} games")
    return odds_map


def build_best_plays(games: list, max_plays: int = 8) -> list:
    """
    Extracts every qualifying ML, Spread, and Total play across all games,
    normalizes their strength score, and returns only the top plays sorted best-first.
    """
    candidates = []

    for g in games:
        sport = g["sport"]
        matchup = f"{g['away']['name']} @ {g['home']['name']}"
        status = g.get("status", "Scheduled")
        # Only pre-game plays qualify: never lock in-play or final games
        # (their live prices would corrupt the official record).
        state = g.get("state")
        if state:
            if state != "pre":
                continue
        elif "Final" in status or re.search(
            r"-\s*(1st|2nd|3rd|4th|OT)\b|Halftime|End of", status
        ):
            continue
        odds = g.get("odds", {})
        edge = g.get("edge", {})
        proj = g.get("projections", {})

        # 1. Moneyline (already has ml_price)
        if edge.get("team") and edge.get("edge_pct") is not None and edge["edge_pct"] >= 3.0:
            is_home = edge["team"] == g["home"]["name"]
            ml_price = odds.get("home_ml") if is_home else odds.get("away_ml")
            if ml_price and ml_price != "N/A":
                candidates.append({
                    "sport": sport,
                    "matchup": matchup,
                    "status": status,
                    "market": "ML",
                    "pick": f"{edge['team']} ({ml_price})",
                    "edge_label": f"+{edge['edge_pct']}% edge",
                    "reason": f"Model {round(edge['implied_pct'] + edge['edge_pct'], 1)}% vs implied {edge['implied_pct']}%",
                    "score": round(edge["edge_pct"] * 1.2, 2),
                    "is_top": edge["edge_pct"] >= 6.0,
                })

        # 2. Spread play (only if a real line exists)
        sp_pick = proj.get("spread_pick", "")
        sp_edge = proj.get("spread_edge")
        if sp_pick and sp_pick not in ("Pass", "No Line") and not sp_pick.startswith("Lean") and sp_edge is not None:
            abs_edge = abs(sp_edge)
            norm_score = abs_edge * (2.5 if sport == "NBA" else 10.0)
            unit = "pts" if sport == "NBA" else "goals"
            sp_is_home = sp_pick.startswith(g["home"]["name"])
            sp_juice = odds.get("home_spread_odds" if sp_is_home else "away_spread_odds")
            if not sp_juice or sp_juice == "N/A":
                sp_juice = odds.get("spread_odds", "-110")  # default standard juice if API omits it
            candidates.append({
                "sport": sport,
                "matchup": matchup,
                "status": status,
                "market": "SPREAD",
                "pick": f"{sp_pick} ({sp_juice})",
                "edge_label": f"+{abs_edge} {unit} vs line",
                "reason": f"Line: {odds.get('spread', 'N/A')} · Proj margin {proj.get('proj_margin'):+g}",
                "score": round(norm_score, 2),
                "is_top": norm_score >= 5.0,
            })

        # 3. Total play (only if a real O/U line exists)
        tot_pick = proj.get("total_pick", "")
        tot_edge = proj.get("total_edge")
        if tot_pick and tot_pick not in ("Pass", "No Line") and not tot_pick.startswith("Lean") and tot_edge is not None:
            abs_edge = abs(tot_edge)
            norm_score = abs_edge * (1.8 if sport == "NBA" else 8.0)
            unit = "pts" if sport == "NBA" else "goals"
            tot_juice = odds.get("over_odds" if tot_pick.startswith("OVER") else "under_odds")
            if not tot_juice or tot_juice == "N/A":
                tot_juice = odds.get("total_odds", "-110")
            candidates.append({
                "sport": sport,
                "matchup": matchup,
                "status": status,
                "market": "TOTAL",
                "pick": f"{tot_pick} ({tot_juice})",
                "edge_label": f"+{abs_edge} {unit} vs O/U",
                "reason": f"Line: {odds.get('total', 'N/A')} · Proj total {proj.get('proj_total')}",
                "score": round(norm_score, 2),
                "is_top": norm_score >= 5.0,
            })

    # Sort strongest edge first, then keep at most ONE play per game:
    # ML + spread on the same team is the same bet twice, so a single
    # result must never cost (or win) two slots on the card. The next
    # strongest play from another game fills the freed slot instead.
    candidates.sort(key=lambda x: x["score"], reverse=True)
    selected = []
    seen_games = set()
    for play in candidates:
        game_key = (play["sport"], play["matchup"])
        if game_key in seen_games:
            continue
        seen_games.add(game_key)
        selected.append(play)
        if len(selected) >= max_plays:
            break
    return selected


def calc_profit_units(odds_str: str, result: str) -> float:
    """Calculates 1-unit flat-bet profit/loss from American odds string."""
    if result == "PUSH":
        return 0.0
    if result == "LOSS":
        return -1.0
    try:
        ml = float(str(odds_str).replace("+", ""))
        if ml > 0:
            return round(ml / 100.0, 2)
        return round(100.0 / abs(ml), 2)
    except Exception:
        return 0.91  # Default to -110 payout if missing


def grade_play(play: dict, final_scores: dict) -> str | None:
    """
    final_scores maps 'YYYY-MM-DD|normalized matchup' -> (away_name, home_name,
    away_score, home_score). The date is part of the key so a pending play can
    never grade against a previous day's final between the same teams (e.g. a
    home-and-home series on consecutive nights).
    Returns 'WIN', 'LOSS', 'PUSH', or None if the game isn't final yet.
    """
    matchup_key = f"{play.get('date', '')}|{play.get('matchup', '').lower()}"
    if matchup_key not in final_scores:
        return None

    away_name, home_name, away_score, home_score = final_scores[matchup_key]
    market = play.get("market")
    pick_text = play.get("pick", "")

    if market == "ML":
        picked_home = home_name.lower() in pick_text.lower()
        picked_away = away_name.lower() in pick_text.lower()
        if not picked_home and not picked_away:
            return None
        if home_score == away_score:
            return "PUSH"
        won = (picked_home and home_score > away_score) or (picked_away and away_score > home_score)
        return "WIN" if won else "LOSS"

    if market == "SPREAD":
        m = re.search(r"([+-]\d+(?:\.\d+)?)", pick_text.split("(")[0])
        if not m:
            return None
        spread = float(m.group(1))
        picked_home = home_name.lower() in pick_text.lower()
        diff = (home_score - away_score) + spread if picked_home else (away_score - home_score) + spread
        if diff > 0:
            return "WIN"
        elif diff < 0:
            return "LOSS"
        return "PUSH"

    if market == "TOTAL":
        m = re.search(r"(OVER|UNDER)\s+(\d+(?:\.\d+)?)", pick_text, re.IGNORECASE)
        if not m:
            return None
        side = m.group(1).upper()
        line = float(m.group(2))
        total_pts = home_score + away_score
        if total_pts == line:
            return "PUSH"
        if side == "OVER":
            return "WIN" if total_pts > line else "LOSS"
        return "WIN" if total_pts < line else "LOSS"

    return None


def update_history_and_pnl(today_str: str, locked_plays: list, final_scores: dict) -> dict:
    """Loads history.json, records today's locked plays, grades finals, and computes P&L."""
    history = []
    if os.path.exists(HISTORY_PATH):
        try:
            with open(HISTORY_PATH, "r") as f:
                history = json.load(f)
        except Exception:
            history = []

    existing_ids = {h["id"] for h in history}

    # 1. Add today's locked plays if not already in the ledger
    for p in locked_plays:
        play_id = f"{today_str}|{p['sport']}|{p['market']}|{p['matchup']}"
        if play_id not in existing_ids:
            m = re.search(r"\(([-+]\d+)\)", p.get("pick", ""))
            odds_str = m.group(1) if m else "-110"
            history.append({
                "id": play_id,
                "date": today_str,
                "sport": p["sport"],
                "market": p["market"],
                "matchup": p["matchup"],
                "pick": p["pick"],
                "odds": odds_str,
                "status": "PENDING",
                "profit_units": 0.0,
            })

    # 2. Grade any pending plays that now have a final score
    for entry in history:
        if entry["status"] == "PENDING":
            result = grade_play(entry, final_scores)
            if result:
                entry["status"] = result
                entry["profit_units"] = calc_profit_units(entry["odds"], result)

    with open(HISTORY_PATH, "w") as f:
        json.dump(history, f, indent=2)

    # 3. Compute summary stats
    graded = [h for h in history if h["status"] in ("WIN", "LOSS", "PUSH")]
    wins = sum(1 for h in graded if h["status"] == "WIN")
    losses = sum(1 for h in graded if h["status"] == "LOSS")
    pushes = sum(1 for h in graded if h["status"] == "PUSH")
    units = round(sum(h["profit_units"] for h in graded), 2)
    risked = wins + losses
    win_pct = round((wins / risked) * 100, 1) if risked > 0 else 0.0
    roi_pct = round((units / len(graded)) * 100, 1) if graded else 0.0

    return {
        "wins": wins,
        "losses": losses,
        "pushes": pushes,
        "pending": sum(1 for h in history if h["status"] == "PENDING"),
        "win_pct": win_pct,
        "units": units,
        "roi_pct": roi_pct,
        "recent": list(reversed(history[-40:])),  # Latest 40 plays newest-first
    }


def collect_final_scores(events: list, final_scores: dict, date_str: str) -> None:
    """Record final scores from ESPN events into final_scores (for grading).

    Keys are 'date|matchup' using the Toronto scoreboard date the events were
    fetched for, matching the date stamped on locked plays.
    """
    for event in events:
        comp = event.get("competitions", [{}])[0]
        competitors = comp.get("competitors", [])
        if len(competitors) != 2:
            continue
        home = next((c for c in competitors if c.get("homeAway") == "home"), competitors[0])
        away = next((c for c in competitors if c.get("homeAway") == "away"), competitors[1])
        state = comp.get("status", {}).get("type", {}).get("state", "")
        if state != "post":
            continue
        try:
            home_name = home["team"]["displayName"]
            away_name = away["team"]["displayName"]
            h_score = float(home.get("score", 0))
            a_score = float(away.get("score", 0))
            m_key = f"{date_str}|{away_name} @ {home_name}".lower()
            final_scores[m_key] = (away_name, home_name, a_score, h_score)
        except Exception:
            pass


def build_predictions() -> dict:
    output = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "games": [],
    }

    final_scores = {}

    # Odds API credits are only spent on the run that locks the official
    # card (first run in the 9am-1pm Toronto lock window with no lock yet
    # for today). Every other run uses ESPN odds for display and grading,
    # so a free 500-credit pool lasts the month instead of about a week.
    # The window closes at 1pm so a late first run can never lock a card
    # of games that are already in play.
    now_toronto = datetime.now(ZoneInfo("America/Toronto"))
    today_str = now_toronto.strftime("%Y-%m-%d")
    lock_time_reached = 9 <= now_toronto.hour < 13
    already_locked = False
    if os.path.exists(LOCKED_PLAYS_PATH):
        try:
            with open(LOCKED_PLAYS_PATH, "r") as f:
                saved = json.load(f)
            already_locked = saved.get("date") == today_str and bool(saved.get("plays"))
        except Exception:
            already_locked = False
    use_odds_api = lock_time_reached and not already_locked

    # ESPN's undated scoreboard defaults to the previous night's slate in
    # the morning, which left All Games showing last night's finals and
    # starved the 9am lock of pre-game games. Pin the fetch to today's
    # Toronto date; also pull yesterday's slate so last night's locked
    # plays still grade from final scores.
    yesterday_str = (now_toronto - timedelta(days=1)).strftime("%Y-%m-%d")

    for sport, cfg in LEAGUES.items():
        try:
            scoreboard = fetch_json(
                f"{cfg['scoreboard']}?dates={today_str.replace('-', '')}"
            )
        except Exception as e:
            print(f"Error fetching {sport} scoreboard: {e}")
            continue

        try:
            yesterday_board = fetch_json(
                f"{cfg['scoreboard']}?dates={yesterday_str.replace('-', '')}"
            )
            collect_final_scores(yesterday_board.get("events", []), final_scores, yesterday_str)
        except Exception as e:
            print(f"Error fetching {sport} yesterday scoreboard (grading only): {e}")

        live_odds = fetch_the_odds_api(sport) if use_odds_api else {}
        star_multipliers = fetch_star_multipliers(cfg)
        injuries_by_team = fetch_league_injuries(cfg["injuries"], star_multipliers)
        print(f"{sport}: loaded injuries for {len(injuries_by_team)} teams")

        for event in scoreboard.get("events", []):
            comp = event.get("competitions", [{}])[0]
            competitors = comp.get("competitors", [])
            if len(competitors) != 2:
                continue

            home = next((c for c in competitors if c.get("homeAway") == "home"), competitors[0])
            away = next((c for c in competitors if c.get("homeAway") == "away"), competitors[1])

            home_name = home["team"]["displayName"]
            away_name = away["team"]["displayName"]

            state = comp.get("status", {}).get("type", {}).get("state", "")
            if state == "post":
                try:
                    h_score = float(home.get("score", 0))
                    a_score = float(away.get("score", 0))
                    m_key = f"{today_str}|{away_name} @ {home_name}".lower()
                    final_scores[m_key] = (away_name, home_name, a_score, h_score)
                except Exception:
                    pass

            home_rec = home.get("records", [{}])[0].get("summary", "0-0") if home.get("records") else "0-0"
            away_rec = away.get("records", [{}])[0].get("summary", "0-0") if away.get("records") else "0-0"

            home_form = parse_record(home_rec)
            away_form = parse_record(away_rec)

            home_inj = injuries_by_team.get(norm_team(home_name), {"penalty": 0.0, "list": []})
            away_inj = injuries_by_team.get(norm_team(away_name), {"penalty": 0.0, "list": []})

            home_rating = home_form + cfg["home_advantage"] - home_inj["penalty"]
            away_rating = away_form - away_inj["penalty"]

            home_prob = logistic_win_prob(home_rating, away_rating)
            away_prob = 1.0 - home_prob

            pick = home_name if home_prob >= away_prob else away_name
            confidence = round(max(home_prob, away_prob) * 100, 1)
            odds_key = f"{norm_team(home_name)}|{norm_team(away_name)}"
            odds = live_odds.get(odds_key) or extract_odds(comp)
            edge = calculate_edge(home_name, away_name, home_prob, away_prob, odds)
            home_abbr = home["team"].get("abbreviation", "")
            proj = project_spread_and_total(
                sport, home_name, away_name, home_form, away_form,
                home_inj["penalty"], away_inj["penalty"], odds,
                home_abbr=home_abbr,
            )

            output["games"].append({
                "sport": sport,
                "date": event.get("date", ""),
                "status": comp.get("status", {}).get("type", {}).get("shortDetail", "Scheduled"),
                "state": state,
                "odds": odds,
                "edge": edge,
                "projections": proj,
                "home": {
                    "name": home_name,
                    "record": home_rec,
                    "win_prob": round(home_prob * 100, 1),
                    "injury_penalty": round(home_inj["penalty"] * 100, 1),
                    "injuries": home_inj["list"],
                },
                "away": {
                    "name": away_name,
                    "record": away_rec,
                    "win_prob": round(away_prob * 100, 1),
                    "injury_penalty": round(away_inj["penalty"] * 100, 1),
                    "injuries": away_inj["list"],
                },
                "pick": pick,
                "confidence": confidence,
            })

    locked_data = None

    if os.path.exists(LOCKED_PLAYS_PATH):
        try:
            with open(LOCKED_PLAYS_PATH, "r") as f:
                saved = json.load(f)
            if saved.get("date") == today_str and saved.get("plays"):
                locked_data = saved
        except Exception:
            locked_data = None

    if locked_data:
        # Keep today's locked picks unchanged on refresh
        output["best_plays"] = locked_data["plays"]
        output["best_plays_locked_at"] = locked_data.get("locked_at")
    else:
        # Generate today's best plays; lock them only inside the 9am-1pm Toronto
        # lock window. Runs outside it show fresh plays for display only,
        # without locking or recording them.
        fresh_plays = build_best_plays(output["games"], max_plays=8)
        locked_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        output["best_plays"] = fresh_plays
        output["best_plays_locked_at"] = locked_at if lock_time_reached else None
        if fresh_plays and lock_time_reached:
            with open(LOCKED_PLAYS_PATH, "w") as f:
                json.dump(
                    {"date": today_str, "locked_at": locked_at, "plays": fresh_plays},
                    f,
                    indent=2,
                )

    if not os.path.exists(LOCKED_PLAYS_PATH):
        # Ensure the file exists so the workflow git add never fails on a no-plays day
        with open(LOCKED_PLAYS_PATH, "w") as f:
            json.dump({"date": today_str, "locked_at": None, "plays": []}, f, indent=2)

    # Only locked plays enter the history ledger; display-only plays outside
    # the lock window do not.
    recorded_plays = output["best_plays"] if (locked_data or lock_time_reached) else []
    output["pnl"] = update_history_and_pnl(today_str, recorded_plays, final_scores)

    with open("data/predictions.json", "w") as f:
        json.dump(output, f, indent=2)
    print(f"Saved {len(output['games'])} predictions.")


if __name__ == "__main__":
    build_predictions()
