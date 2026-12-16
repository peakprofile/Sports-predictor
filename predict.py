#!/usr/bin/env python3
"""
Sports Predictor

Pulls live ESPN/NHL data, calculates form + injuries, and writes
predictions to data/predictions.json for the dashboard (index.html).

TODO: Jon's predictor code goes here. This placeholder just writes a
valid, empty predictions file so the GitHub Actions workflow and the
dashboard work end to end before the real model lands.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

OUTPUT = Path(__file__).parent / "data" / "predictions.json"


def main() -> None:
    predictions = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "picks": [],
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(predictions, indent=2) + "\n")
    print(f"Wrote {OUTPUT} with {len(predictions['picks'])} picks.")


if __name__ == "__main__":
    main()
