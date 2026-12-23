"""Pure-Python CRR Binomial Tree & Black-Scholes digital option pricer for crypto binary markets."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Literal

DirectionKind = Literal["above", "below"]

ASSET_PATTERNS: list[tuple[str, str]] = [
    (r"\b(?:bitcoin|btc)\b", "BTC/USDT"),
    (r"\b(?:ethereum|ether|eth)\b", "ETH/USDT"),
    (r"\b(?:solana|sol)\b", "SOL/USDT"),
    (r"\b(?:dogecoin|doge)\b", "DOGE/USDT"),
    (r"\b(?:xrp|ripple)\b", "XRP/USDT"),
]

ABOVE_RE = re.compile(r"\b(?:above|over|exceed|exceeds|reach|reaches|hit|hits|at least|higher than)\b|>=|>", re.IGNORECASE)
BELOW_RE = re.compile(r"\b(?:below|under|less than|drop below|fall below|lower than)\b|<=|<", re.IGNORECASE)
PRICE_RE = re.compile(r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*([kKmM])?")


@dataclass(frozen=True)
class CryptoPriceQuestion:
    """Structured crypto threshold extracted from a prediction market question."""

    symbol: str
    direction: DirectionKind
    strike_price: float


@dataclass(frozen=True)
class BinaryPricingResult:
    """Dual-model (CRR Binomial Tree + Black-Scholes) fair probability and edge readout."""

    binomial_yes_prob: float
    bs_yes_prob: float
    fair_yes_prob: float
    market_yes_price: float
    edge_pct: float
    recommended_side: Literal["YES", "NO", "HOLD"]
    spot_price: float
    strike_price: float
    annual_vol: float
    hours_to_expiry: float


def parse_crypto_price_question(question: str) -> CryptoPriceQuestion | None:
    """Parse a crypto price threshold question (e.g. 'Will BTC be above $90,000?')."""
    text = question.strip()
    if not text:
        return None

    matched_symbol: str | None = None
    for pattern, sym in ASSET_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            matched_symbol = sym
            break
    if matched_symbol is None:
        return None

    has_above = bool(ABOVE_RE.search(text))
    has_below = bool(BELOW_RE.search(text))
    if not has_above and not has_below:
        return None
    direction: DirectionKind = "below" if (has_below and not has_above) else "above"

    price_match = PRICE_RE.search(text)
    if price_match is None:
        return None

    raw_num = price_match.group(1).replace(",", "")
    suffix = (price_match.group(2) or "").lower()
    try:
        strike = float(raw_num)
    except ValueError:
        return None
    if suffix == "k":
        strike *= 1_000.0
    elif suffix == "m":
        strike *= 1_000_000.0
    if strike <= 0:
        return None

    return CryptoPriceQuestion(
        symbol=matched_symbol,
        direction=direction,
        strike_price=round(strike, 6),
    )


def compute_annualized_vol_from_closes(closes_1h: list[float]) -> float:
    """Compute annualized realized volatility from 1-hour closing prices (clamped 0.25-2.50)."""
    if len(closes_1h) < 6:
        return 0.65
    log_returns: list[float] = []
    for i in range(1, len(closes_1h)):
        prev_c = closes_1h[i - 1]
        curr_c = closes_1h[i]
        if prev_c > 0 and curr_c > 0:
            log_returns.append(math.log(curr_c / prev_c))
    if len(log_returns) < 5:
        return 0.65
    mean_r = sum(log_returns) / len(log_returns)
    variance = sum((r - mean_r) ** 2 for r in log_returns) / max(1, len(log_returns) - 1)
    hourly_vol = math.sqrt(max(variance, 1e-10))
    annual_vol = hourly_vol * math.sqrt(365.0 * 24.0)
    return round(max(0.25, min(2.50, annual_vol)), 4)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def price_binary_binomial(
    spot_price: float,
    strike_price: float,
    hours_to_expiry: float,
    annual_vol: float,
    direction: DirectionKind,
    steps: int,
) -> float:
    """Price P(S_T >= K) or P(S_T <= K) using a risk-neutral CRR Binomial Tree in log-space."""
    if spot_price <= 0 or strike_price <= 0:
        raise ValueError("spot_price and strike_price must be positive")
    if hours_to_expiry <= 0:
        if direction == "above":
            return 0.99 if spot_price >= strike_price else 0.01
        return 0.99 if spot_price <= strike_price else 0.01

    n = max(10, steps)
    t_years = hours_to_expiry / (365.0 * 24.0)
    sigma = max(0.10, annual_vol)
    dt = t_years / n
    u = math.exp(sigma * math.sqrt(dt))
    d = 1.0 / u
    p = (1.0 - d) / (u - d)
    p = max(1e-6, min(1.0 - 1e-6, p))

    log_p = math.log(p)
    log_q = math.log(1.0 - p)
    log_fact_n = math.lgamma(n + 1)

    total_prob = 0.0
    for k in range(n + 1):
        terminal = spot_price * (u ** k) * (d ** (n - k))
        in_the_money = (terminal >= strike_price) if direction == "above" else (terminal <= strike_price)
        if not in_the_money:
            continue
        log_comb = log_fact_n - math.lgamma(k + 1) - math.lgamma(n - k + 1)
        total_prob += math.exp(log_comb + k * log_p + (n - k) * log_q)

    return round(max(0.01, min(0.99, total_prob)), 4)


def price_binary_black_scholes(
    spot_price: float,
    strike_price: float,
    hours_to_expiry: float,
    annual_vol: float,
    direction: DirectionKind,
) -> float:
    """Closed-form Black-Scholes digital option probability N(d2) with zero drift."""
    if spot_price <= 0 or strike_price <= 0:
        raise ValueError("spot_price and strike_price must be positive")
    if hours_to_expiry <= 0:
        if direction == "above":
            return 0.99 if spot_price >= strike_price else 0.01
        return 0.99 if spot_price <= strike_price else 0.01

    t_years = hours_to_expiry / (365.0 * 24.0)
    sigma = max(0.10, annual_vol)
    denom = sigma * math.sqrt(t_years)
    d2 = (math.log(spot_price / strike_price) - 0.5 * (sigma ** 2) * t_years) / denom
    prob_above = _norm_cdf(d2)
    prob = prob_above if direction == "above" else (1.0 - prob_above)
    return round(max(0.01, min(0.99, prob)), 4)


def price_binary_option(
    spot_price: float,
    strike_price: float,
    hours_to_expiry: float,
    annual_vol: float,
    direction: DirectionKind,
    market_yes_price: float,
    min_edge_pct: float,
    steps: int = 100,
) -> BinaryPricingResult:
    """Compute both CRR Binomial & Black-Scholes fair YES probability and edge vs market price."""
    binom_p = price_binary_binomial(
        spot_price=spot_price,
        strike_price=strike_price,
        hours_to_expiry=hours_to_expiry,
        annual_vol=annual_vol,
        direction=direction,
        steps=steps,
    )
    bs_p = price_binary_black_scholes(
        spot_price=spot_price,
        strike_price=strike_price,
        hours_to_expiry=hours_to_expiry,
        annual_vol=annual_vol,
        direction=direction,
    )
    fair_p = round((binom_p + bs_p) / 2.0, 4)
    edge_pct = round((fair_p - market_yes_price) * 100.0, 2)

    if edge_pct >= min_edge_pct:
        rec: Literal["YES", "NO", "HOLD"] = "YES"
    elif edge_pct <= -min_edge_pct:
        rec = "NO"
    else:
        rec = "HOLD"

    return BinaryPricingResult(
        binomial_yes_prob=binom_p,
        bs_yes_prob=bs_p,
        fair_yes_prob=fair_p,
        market_yes_price=market_yes_price,
        edge_pct=edge_pct,
        recommended_side=rec,
        spot_price=spot_price,
        strike_price=strike_price,
        annual_vol=annual_vol,
        hours_to_expiry=hours_to_expiry,
    )
