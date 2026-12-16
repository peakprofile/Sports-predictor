# Sports Predictor

Pulls live ESPN/NHL data, calculates form + injuries, and publishes
predictions to a mobile-first dashboard on GitHub Pages.

## How it works

- `predict.py` — pulls live data, runs the model, writes `data/predictions.json`
- `.github/workflows/update.yml` — runs `predict.py` automatically every 2 hours
  and commits the updated `data/predictions.json`
- `index.html` — dashboard hosted on GitHub Pages, reads `data/predictions.json`

## Run locally

```bash
python predict.py
```
