import json
import math
import os
from datetime import datetime, timezone
import re
import urllib.request

os.makedirs("data", exist_ok=True)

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
    "NBA": {"avg_pts": 113.0, "form_scale": 14.0, "home_edge": 2.5, "inj_scale": 28.0, "spread_thresh": 1.5, "total_thresh": 2.5},
    "NHL": {"avg_pts": 3.05,  "form_scale": 1.1,  "home_edge": 0.25, "inj_scale": 2.5,  "spread_thresh": 0.35, "total_thresh": 0.45},
}


def parse_spread_number(spread_str: str, home_name: str):
    """
    Parses a spread string like 'BOS -6.5' or 'Boston Celtics +3.5' into a home-team line.
    Returns float (negative if home is favored, positive if home is underdog) or None.
    """
    if not spread_str or spread_str == "N/A":
        return None
    m = re.search(r"([+-]?\d+(?:\.\d+)?)", spread_str)
    if not m:
        return None
    val = float(m.group(1))
    # If the spread string names the away team with a negative line, flip sign for home
    home_last = home_name.lower().split()[-1]
    if home_last not in spread_str.lower() and not any(part in spread_str.lower() for part in home_name.lower().split()[:1]):
        return -val
    return val


def parse_total_number(total_str: str):
    """Parses 'O/U 224.5' into 224.5, or None."""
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
) -> dict:
    cfg = LEAGUE_BASE_SCORING[sport]

    # Expected scoring per team based on league average, win% form, home edge, and injuries
    home_exp = cfg["avg_pts"] + (home_form - 0.5) * cfg["form_scale"] + cfg["home_edge"] - (home_inj_pen * cfg["inj_scale"])
    away_exp = cfg["avg_pts"] + (away_form - 0.5) * cfg["form_scale"] - (away_inj_pen * cfg["inj_scale"])

    proj_margin = round(home_exp - away_exp, 1)  # Positive = home projected to win by X
    proj_total = round(home_exp + away_exp, 1)

    # Spread pick (prefer ESPN's numeric home line; the details string uses abbreviations)
    home_spread = odds.get("home_spread")
    if home_spread is None:
        home_spread = parse_spread_number(odds.get("spread"), home_name)
    spread_pick = "Pass"
    spread_edge = None
    if home_spread is not None:
        # home covers if proj_margin + home_spread > 0
        cover_diff = proj_margin + home_spread
        spread_edge = round(cover_diff, 1)
        if cover_diff >= cfg["spread_thresh"]:
            spread_pick = f"{home_name} {home_spread:+g}"
        elif cover_diff <= -cfg["spread_thresh"]:
            spread_pick = f"{away_name} {-home_spread:+g}"

    # Total pick
    total_line = parse_total_number(odds.get("total"))
    total_pick = "Pass"
    total_edge = None
    if total_line is not None:
        diff = proj_total - total_line
        total_edge = round(diff, 1)
        if diff >= cfg["total_thresh"]:
            total_pick = f"OVER {total_line:g}"
        elif diff <= -cfg["total_thresh"]:
            total_pick = f"UNDER {total_line:g}"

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
        team_name = team_entry.get("displayName", "").strip().lower()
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


def build_predictions() -> dict:
    output = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "games": [],
    }

    for sport, cfg in LEAGUES.items():
        try:
            scoreboard = fetch_json(cfg["scoreboard"])
        except Exception as e:
            print(f"Error fetching {sport} scoreboard: {e}")
            continue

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

            home_rec = home.get("records", [{}])[0].get("summary", "0-0") if home.get("records") else "0-0"
            away_rec = away.get("records", [{}])[0].get("summary", "0-0") if away.get("records") else "0-0"

            home_form = parse_record(home_rec)
            away_form = parse_record(away_rec)

            home_inj = injuries_by_team.get(home_name.lower(), {"penalty": 0.0, "list": []})
            away_inj = injuries_by_team.get(away_name.lower(), {"penalty": 0.0, "list": []})

            home_rating = home_form + cfg["home_advantage"] - home_inj["penalty"]
            away_rating = away_form - away_inj["penalty"]

            home_prob = logistic_win_prob(home_rating, away_rating)
            away_prob = 1.0 - home_prob

            pick = home_name if home_prob >= away_prob else away_name
            confidence = round(max(home_prob, away_prob) * 100, 1)
            odds = extract_odds(comp)
            edge = calculate_edge(home_name, away_name, home_prob, away_prob, odds)
            proj = project_spread_and_total(
                sport, home_name, away_name, home_form, away_form,
                home_inj["penalty"], away_inj["penalty"], odds,
            )

            output["games"].append({
                "sport": sport,
                "date": event.get("date", ""),
                "status": comp.get("status", {}).get("type", {}).get("shortDetail", "Scheduled"),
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

    with open("data/predictions.json", "w") as f:
        json.dump(output, f, indent=2)
    print(f"Saved {len(output['games'])} predictions.")


if __name__ == "__main__":
    build_predictions()
