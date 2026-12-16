import json
import math
import os
from datetime import datetime, timezone
import urllib.request

os.makedirs("data", exist_ok=True)

ESPN_ENDPOINTS = {
    "NBA": "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard",
    "NHL": "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/scoreboard",
}

INJURY_WEIGHTS = {
    "Out": 0.045,
    "Injured Reserve": 0.045,
    "Day-To-Day": 0.015,
    "Questionable": 0.015,
    "Doubtful": 0.030,
}

HOME_ADVANTAGE = {
    "NBA": 0.035,
    "NHL": 0.025,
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


def get_injury_penalty(sport: str, team_id: str) -> tuple[float, list]:
    """Pulls live team injury report from ESPN and calculates a capped penalty."""
    league_path = "basketball/nba" if sport == "NBA" else "hockey/nhl"
    url = f"https://site.api.espn.com/apis/site/v2/sports/{league_path}/teams/{team_id}"
    try:
        data = fetch_json(url)
        injuries = data.get("team", {}).get("injuries", [])
        # Note: Some ESPN team endpoints return injuries in separate roster/injury calls;
        # we safely parse any returned list here and cap total penalty.
        penalty = 0.0
        flagged = []
        for inj in injuries[:5]:
            status = inj.get("status", "Day-To-Day")
            athlete = inj.get("athlete", {}).get("displayName", "Player")
            weight = INJURY_WEIGHTS.get(status, 0.01)
            penalty += weight
            flagged.append(f"{athlete} ({status})")
        return min(penalty, 0.14), flagged
    except Exception:
        return 0.0, []


def logistic_win_prob(home_rating: float, away_rating: float) -> float:
    diff = home_rating - away_rating
    return 1.0 / (1.0 + math.exp(-diff * 6.0))


def build_predictions() -> dict:
    output = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "games": [],
    }

    for sport, url in ESPN_ENDPOINTS.items():
        try:
            scoreboard = fetch_json(url)
        except Exception as e:
            print(f"Error fetching {sport}: {e}")
            continue

        for event in scoreboard.get("events", []):
            comp = event.get("competitions", [{}])[0]
            competitors = comp.get("competitors", [])
            if len(competitors) != 2:
                continue

            home = next((c for c in competitors if c.get("homeAway") == "home"), competitors[0])
            away = next((c for c in competitors if c.get("homeAway") == "away"), competitors[1])

            home_name = home["team"]["displayName"]
            away_name = away["team"]["displayName"]
            home_id = home["team"]["id"]
            away_id = away["team"]["id"]

            home_rec = home.get("records", [{}])[0].get("summary", "0-0") if home.get("records") else "0-0"
            away_rec = away.get("records", [{}])[0].get("summary", "0-0") if away.get("records") else "0-0"

            home_form = parse_record(home_rec)
            away_form = parse_record(away_rec)

            home_inj_pen, home_inj_list = get_injury_penalty(sport, home_id)
            away_inj_pen, away_inj_list = get_injury_penalty(sport, away_id)

            home_rating = home_form + HOME_ADVANTAGE[sport] - home_inj_pen
            away_rating = away_form - away_inj_pen

            home_prob = logistic_win_prob(home_rating, away_rating)
            away_prob = 1.0 - home_prob

            pick = home_name if home_prob >= away_prob else away_name
            confidence = round(max(home_prob, away_prob) * 100, 1)

            output["games"].append({
                "sport": sport,
                "date": event.get("date", ""),
                "status": comp.get("status", {}).get("type", {}).get("shortDetail", "Scheduled"),
                "home": {
                    "name": home_name,
                    "record": home_rec,
                    "win_prob": round(home_prob * 100, 1),
                    "injury_penalty": round(home_inj_pen * 100, 1),
                    "injuries": home_inj_list,
                },
                "away": {
                    "name": away_name,
                    "record": away_rec,
                    "win_prob": round(away_prob * 100, 1),
                    "injury_penalty": round(away_inj_pen * 100, 1),
                    "injuries": away_inj_list,
                },
                "pick": pick,
                "confidence": confidence,
            })

    with open("data/predictions.json", "w") as f:
        json.dump(output, f, indent=2)
    print(f"Saved {len(output['games'])} predictions.")


if __name__ == "__main__":
    build_predictions()
