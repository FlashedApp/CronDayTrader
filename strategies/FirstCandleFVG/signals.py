"""Pure First Candle FVG setup detection; no broker or network dependencies."""

def bullish_fvg(first, third):
    """A three-candle bullish imbalance exists when candle 1 high < candle 3 low."""
    return float(first["high"]) < float(third["low"])


def bearish_fvg(first, third):
    """A three-candle bearish imbalance exists when candle 1 low > candle 3 high."""
    return float(first["low"]) > float(third["high"])


def _bullish_engulfing(previous, current):
    return (float(previous["close"]) < float(previous["open"])
            and float(current["close"]) > float(current["open"])
            and float(current["open"]) <= float(previous["close"])
            and float(current["close"]) >= float(previous["open"]))


def _bearish_engulfing(previous, current):
    return (float(previous["close"]) > float(previous["open"])
            and float(current["close"]) < float(current["open"])
            and float(current["open"]) >= float(previous["close"])
            and float(current["close"]) <= float(previous["open"]))


def find_first_candle_setup(bars, opening_high, opening_low, tick_size=0.01, reward_risk=3.0):
    """Return (side, entry, stop, target, note) for the first valid setup.

    Break confirmation requires a one-minute FVG whose third candle closes
    beyond the 9:30-9:35 opening range. Price must subsequently trade into
    that gap, followed by an engulfing candle. No setup is carried overnight.
    """
    rows = [dict(open=float(r.open), high=float(r.high), low=float(r.low), close=float(r.close))
            for r in bars.itertuples()]
    if len(rows) < 5:
        return None

    gaps = []
    for i in range(2, len(rows)):
        a, b, c = rows[i - 2], rows[i - 1], rows[i]
        if bullish_fvg(a, c) and c["close"] > opening_high:
            gaps.append(("buy", a["high"], c["low"], i))
        if bearish_fvg(a, c) and c["close"] < opening_low:
            gaps.append(("sell", c["high"], a["low"], i))

    for side, gap_low, gap_high, formed_at in gaps:
        # Retest must happen after the confirming FVG candle.
        for retest_at in range(formed_at + 1, len(rows) - 1):
            retest = rows[retest_at]
            overlaps = retest["low"] <= gap_high and retest["high"] >= gap_low
            if not overlaps:
                continue
            confirm = rows[retest_at + 1]
            engulfed = (_bullish_engulfing(retest, confirm) if side == "buy"
                        else _bearish_engulfing(retest, confirm))
            if not engulfed:
                continue
            entry = confirm["close"]
            stop = (confirm["low"] - tick_size if side == "buy"
                    else confirm["high"] + tick_size)
            risk = entry - stop if side == "buy" else stop - entry
            if risk <= 0:
                continue
            target = entry + reward_risk * risk if side == "buy" else entry - reward_risk * risk
            return side, entry, stop, target, f"{side} FVG retest + engulfing; 3R"
    return None
