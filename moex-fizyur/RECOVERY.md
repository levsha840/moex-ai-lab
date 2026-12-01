# Recovery / runtime notes

## Si Crisis adaptation (2026-10-27)

- Module: `app/crisis.py` — free ISS openpositions (futures + options) + ROPD board
- API: `/api/crisis`, `/api/crisis/alerts`, `/futures`, `/options`, `/board`, `/siz6`
- UI: toolbar button **Кризис** (`/?view=crisis`, hotkey `C`)
- Thresholds: FIZ/OI warn 28% / crit 32%; spike +250k/5d; YUR net long; OI↓+price↑; rebound from Sep low 11.73%
- No SSO required for crisis audit

## Reconstructed (2026-12-01)

- Source transcripts: `bc-01a01995` (build) + `bc-01a004a1` (crisis/v1.1.x) via `editFileResult` diff replay
- Target: `/agent/moex-fizyur/`
- Version in `app/main.py` after replay: see FastAPI `version=` field

## Run

```bash
cd /agent/moex-fizyur
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8080
```

