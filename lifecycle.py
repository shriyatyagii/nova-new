# lifecycle.py
from __future__ import annotations
from datetime import date, timedelta
from statistics import median, pstdev
from typing import List, Tuple, Dict, Optional
import os
import csv
import json

# ---- constants / env ----
PERIOD_LEN = 5  # days 1–5 = menstrual
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o").strip()

headers = {
    "Authorization": f"Bearer {OPENAI_API_KEY}",
    "Content-Type": "application/json",
}

OPENAI_PROJECT = os.getenv("OPENAI_PROJECT", "").strip()
if OPENAI_PROJECT:
    headers["OpenAI-Project"] = OPENAI_PROJECT

# ---------------- Core cycle math ----------------
def parse_date(s: str) -> date:
    return date.fromisoformat(s.strip())

def parse_dates(raw: List[str]) -> List[date]:
    out = [parse_date(s) for s in raw if s and s.strip()]
    out.sort()
    return out

def load_period_starts(PERIOD_STARTS: List[str], CSV_PATH: str = "", debug: bool=False) -> List[date]:
    if PERIOD_STARTS:
        if debug: print("[DEBUG] Using hardcoded dates.")
        return parse_dates(PERIOD_STARTS)

    # try env var
    if CSV_PATH and os.path.exists(CSV_PATH):
        if debug: print(f"[DEBUG] Loading CSV from {CSV_PATH}")
        with open(CSV_PATH, newline="") as f:
            reader = csv.DictReader(f)
            rows = [r["start_date"] for r in reader if r.get("start_date")]
        return parse_dates(rows)

    # fallback to local default
    default_path = "./period_starts.csv"
    if os.path.exists(default_path):
        if debug: print(f"[DEBUG] Loading CSV from {default_path}")
        with open(default_path, newline="") as f:
            reader = csv.DictReader(f)
            rows = [r["start_date"] for r in reader if r.get("start_date")]
        return parse_dates(rows)

    raise SystemExit("No period starts provided. Put a CSV at ./period_starts.csv (header 'start_date'), "
                     "or set env PERIOD_STARTS_CSV, or hardcode PERIOD_STARTS in lifecycle_mvp.py.")


def cycle_lengths(starts: List[date], debug: bool=False) -> List[int]:
    diffs = []
    for a, b in zip(starts, starts[1:]):
        d = (b - a).days
        if 20 <= d <= 60:
            diffs.append(d)
        else:
            if debug: print(f"[DEBUG] Skipping interval {d}d (out of bounds 20..60).")
    return diffs

def median_cycle_len(diffs: List[int]) -> int:
    return int(median(diffs)) if diffs else 28

def sd_cycle(diffs: List[int]) -> int:
    return int(round(pstdev(diffs))) if len(diffs) >= 2 else 0

def predict_next_start(last_start: date, cycle_med: int, sd: int) -> tuple[date, date, date]:
    pred = last_start + timedelta(days=cycle_med)
    half = max(2, sd // 2) if sd else 2
    return pred, pred - timedelta(days=half), pred + timedelta(days=half)

def day_in_cycle(last_start: date, today: date) -> int:
    return (today - last_start).days + 1

def clamp(a: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, a))

def get_phase_boundaries(cycle_len: int, period_len: int = PERIOD_LEN) -> Dict[str, Tuple[int, int]]:
    if cycle_len < period_len + 5:
        cycle_len = max(cycle_len, period_len + 5)
    ov_start = clamp(cycle_len - 16, period_len + 2, cycle_len)
    ov_end   = clamp(cycle_len - 12, ov_start, cycle_len)
    fol_start = period_len + 1
    fol_end   = max(fol_start, ov_start - 1)
    lut_start = min(ov_end + 1, cycle_len)
    lut_end   = cycle_len
    return {
        "menstrual": (1, period_len),
        "follicular": (fol_start, fol_end),
        "ovulation_window": (ov_start, ov_end),
        "luteal": (lut_start, lut_end),
    }

def detect_phase(day_num: int, cycle_len: int, bounds: Dict[str, Tuple[int, int]]) -> str:
    if day_num < 1: return "menstrual"
    if day_num > cycle_len: return "luteal"
    for name, (lo, hi) in bounds.items():
        if lo <= day_num <= hi:
            return name
    return "luteal"

# ---------------- Guidance (fallback) ----------------
FALLBACK_GUIDANCE = {
    "menstrual": {
        "do": "prioritize recovery; block 7–8h sleep; use heat if cramps.",
        "move": "gentle walk 20–30 min or mobility/yoga; skip max intensity.",
        "eat": "iron + magnesium (lentils, spinach, nuts), hydrate; lower caffeine if cramps.",
        "golden_tip": "sip warm water or herbal tea through the day to ease cramps and bloating."
    },
    "follicular": {
        "do": "tackle deep work; higher energy—plan complex tasks.",
        "move": "strength/skill sessions; progressive overload.",
        "eat": "protein 1.6–2.0 g/kg; colorful carbs; b-vitamin foods.",
        "golden_tip": "start your day with a protein-rich breakfast to fuel energy."
    },
    "ovulation_window": {
        "do": "schedule social/creative work (presentations, collabs).",
        "move": "hiit or performance day; warm up thoroughly.",
        "eat": "light anti-inflammatory meals; hydrate; add omega-3s.",
        "golden_tip": "eat a spoon of flaxseeds or chia to support hormones."
    },
    "luteal": {
        "do": "protect sleep; add buffers; reduce context switching.",
        "move": "steady-state cardio, technique work, or deload strength.",
        "eat": "protein + fiber; steady carbs; watch salt/sugar to limit bloating.",
        "golden_tip": "cut packaged snacks today and choose fruit to curb cravings."
    },
}

# ---------------- Optional OpenAI guidance ----------------
def ai_guidance(phase: str, day_num: int, cycle_len: int, debug: bool=False) -> Optional[Dict[str, str]]:
    if not OPENAI_API_KEY:
        if debug: print("[DEBUG] OPENAI_API_KEY not set; skipping AI.")
        return None

    import urllib.request, urllib.error, ssl  # stdlib only

    system_base = (
        "You are a concise women’s health coach for Indian women.\n"
        "Return a compact JSON with keys: do, move, eat, golden_tip.\n"
        "One sentence each, actionable and safe. Under 70 words total. No preamble.\n"
        "Style guide: lowercase, direct, and practical — no extra words."
    )
    user = (
        f"Phase: {phase}. Day in cycle: {day_num} of ~{cycle_len}. "
        f"Assume period length = {PERIOD_LEN} days. "
        "Consider energy, recovery, mood, and common symptoms. "
        "Output JSON only."
    )

    def _payload(use_json_mode: bool):
        p = {
            "model": OPENAI_MODEL,
            "messages": [
                {"role": "system", "content": system_base if use_json_mode else (system_base + "\nRespond ONLY with valid JSON, no prose.")},
                {"role": "user", "content": user},
            ],
            "temperature": 0.4,
        }
        if use_json_mode:
            p["response_format"] = {"type": "json_object"}
        return p

    def _post(payload: dict) -> Optional[Dict[str, str]]:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            "https://api.openai.com/v1/chat/completions",
            data=data,
            headers={"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"},
            method="POST",
        )
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, context=ctx, timeout=45) as resp:
            raw = resp.read().decode("utf-8")
            if debug: print("[DEBUG] [AI] Raw:", raw[:400], "..." if len(raw) > 400 else "")
            obj = json.loads(raw)
            content = obj["choices"][0]["message"]["content"]
            parsed = json.loads(content)  # raise if not JSON
            if not all(k in parsed for k in ("do", "move", "eat", "golden_tip")):
                if debug: print("[DEBUG] AI missing keys; fallback.")
                return None
            return {k: parsed[k] for k in ("do", "move", "eat", "golden_tip")}

    try:
        return _post(_payload(True))
    except urllib.error.HTTPError as e:
        if debug: print("[DEBUG] AI HTTPError:", e.code)
        if e.code == 400:
            try:
                return _post(_payload(False))
            except Exception:
                return None
        return None
    except Exception:
        return None

def phase_from(cycle_len: int, last_start: date, today: date, period_len: int = PERIOD_LEN) -> Tuple[str, int, Dict[str, Tuple[int,int]]]:
    daynum = day_in_cycle(last_start, today)
    bounds = get_phase_boundaries(cycle_len, period_len)
    phase = detect_phase(daynum, cycle_len, bounds)
    return phase, daynum, bounds

def get_guidance_for_day(
    cycle_len: int,
    last_start: date,
    today: date,
    period_len: int = PERIOD_LEN,
    debug: bool=False
) -> Dict[str, str]:
    phase, daynum, _ = phase_from(cycle_len, last_start, today, period_len=period_len)
    ai = ai_guidance(phase, daynum, cycle_len, debug=debug)
    base = FALLBACK_GUIDANCE.get(phase, FALLBACK_GUIDANCE["luteal"])
    tips = {
        "do":   (ai or {}).get("do")   or base["do"],
        "move": (ai or {}).get("move") or base["move"],
        "eat":  (ai or {}).get("eat")  or base["eat"],
        "golden_tip": (ai or {}).get("golden_tip") or base["golden_tip"],
    }
    tips["_phase"] = phase
    tips["_day"] = str(daynum)
    return tips
