# lifecycle_mvp.py
from __future__ import annotations
from datetime import date
import os, sys
from typing import List
from lifecycle import (
    load_period_starts, cycle_lengths, median_cycle_len, sd_cycle,
    predict_next_start, day_in_cycle, get_phase_boundaries,
    get_guidance_for_day
)

# --- CONFIG ---
PERIOD_STARTS: List[str] = []  # or hardcode your dates
CSV_PATH = os.getenv("PERIOD_STARTS_CSV", "")
DEBUG = "--debug" in sys.argv

def main():
    starts = load_period_starts(PERIOD_STARTS, CSV_PATH, debug=DEBUG)
    if len(starts) < 2:
        raise SystemExit("Need at least 2 period starts to estimate a cycle. Tip: supply >=7 for 6-cycle history.")
    diffs = cycle_lengths(starts, debug=DEBUG)
    med = median_cycle_len(diffs)
    sd = sd_cycle(diffs)
    last = starts[-1]
    today = date.today()

    pred, low, high = predict_next_start(last, med, sd)
    daynum = day_in_cycle(last, today)
    bounds = get_phase_boundaries(med)
    guidance = get_guidance_for_day(med, last, today, debug=DEBUG)

    print("="*60)
    print("Lifecycle MVP — Personal CLI")
    print("="*60)
    print(f"Last period start:    {last.isoformat()}")
    print(f"Cycle lengths (d):    {diffs if diffs else 'n/a'}")
    print(f"Median cycle (d):     {med}")
    print(f"Cycle sd (d):         {sd}")
    print(f"Predicted next start: {pred.isoformat()}  (window: {low.isoformat()} — {high.isoformat()})")
    print("-"*60)
    print("Phase boundaries (days in cycle):")
    print(f"  menstrual        = {bounds['menstrual'][0]}–{bounds['menstrual'][1]} (fixed 5d)")
    print(f"  follicular       = {bounds['follicular'][0]}–{bounds['follicular'][1]}")
    print(f"  ovulation_window = {bounds['ovulation_window'][0]}–{bounds['ovulation_window'][1]} (~14d before next start)")
    print(f"  luteal           = {bounds['luteal'][0]}–{bounds['luteal'][1]}")
    print("-"*60)
    print(f"Today:                {today.isoformat()}  (Day {daynum} of cycle)")
    print(f"Phase:                {guidance['_phase']}")
    print("Guidance:")
    print(f"  do   • {guidance['do']}")
    print(f"  move • {guidance['move']}")
    print(f"  eat  • {guidance['eat']}")
    print(f"  💡   • {guidance['golden_tip']}")
    print("-"*60)

    if daynum > med + 5:
        print("! Note: You’re past the predicted window. Either log a new start or treat predictions with lower confidence.")

if __name__ == "__main__":
    main()
