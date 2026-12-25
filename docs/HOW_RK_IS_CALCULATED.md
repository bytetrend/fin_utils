# Understanding and Calculating $r_k$ in Stock Trading Backtests

## Overview

In quantitative stock trading backtests, **$r_k$** represents the **normalized return of a trade at $k$ bars after entry**, measured in multiples of **ATR (Average True Range)** (also commonly referred to as **R-multiples**).

* **$k$ (Time Index):** Represents the number of price bars (e.g., days, hours, or minutes) that have elapsed since the entry signal triggered. For example, $r_{10}$ is the trade's normalized return at bar 10, and $r_{20}$ is the normalized return at bar 20.
* **ATR Units:** Standardizes raw price changes by dividing by the asset's volatility at entry, putting all stocks on an equal statistical footing.

---

## How $r_k$ is Calculated

Because stop-losses and profit targets in the strategy are defined in ATR units (e.g., a `−1.5 ATR` stop-loss and `+2 ATR` profit target), $r_k$ normalizes price movement relative to the asset's ATR at the time of entry ($	ext{ATR}_0$):

### Long Positions
$$r_k = rac{	ext{Price}_k - 	ext{Price}_0}{	ext{ATR}_0}$$

### Short Positions
$$r_k = rac{	ext{Price}_0 - 	ext{Price}_k}{	ext{ATR}_0}$$

*(Flipping the numerator for short positions ensures that favorable price moves always result in positive $r_k$ values.)*

**Where:**
* $	ext{Price}_0$ = Entry price at bar $0$
* $	ext{Price}_k$ = Price at bar $k$ (typically the closing price, or intraday high/low depending on excursion metric definitions)
* $	ext{ATR}_0$ = Average True Range calculated at the time of entry

---

## Why Quantitative Strategies Use $r_k$

| Benefit | How $r_k$ Helps |
| :--- | :--- |
| **Volatility Normalization** | A $2 move on a low-volatility utility stock is significant, while a $2 move on a volatile tech stock is routine noise. Expressing moves in ATR units puts every stock on an equal playing field. |
| **Direct Risk Comparison** | With a fixed stop-loss at **−1.5 ATR**, reaching an $r_k$ of **+3.0** immediately indicates a 2:1 reward-to-risk ratio (+3.0 ATR gain vs. 1.5 ATR initial risk). |
| **Cross-Sectional Averaging** | Because every signal is measured in the same standardized unit, $r_{10}$ and $r_{20}$ values can be averaged across different stocks on a given day to subtract broad market drift (`adj10` and `adj20`). |

---

## Reference Backtest Metrics Table

| Column | Definition | What It Tells You |
| :--- | :--- | :--- |
| **`mfe20`** | Best $r_k$ over the 20 bars | Maximum Favorable Excursion: how far the trade went in your favor. |
| **`mae20`** | Worst $r_k$ over the 20 bars | Maximum Adverse Excursion: how far the trade went against you. |
| **`oracle`** | Best $r_k$ reached before any close at or below `−1.5 ATR` | The theoretical ceiling for exits—the most a perfect exit could have made before hitting the `1.5-ATR` stop. |
| **`stopped`** | Did any close hit `−1.5 ATR` within 20 bars? | Stop-out rate across signals. |
| **`sim`** | Fixed exit on closes: `+2 ATR` target, `−1.5 ATR` stop, otherwise bar-20 close | A simple, realistic baseline result to benchmark exit strategies against. |
| **`adj10`, `adj20`** | $r_{10}$ / $r_{20}$ minus that day's average move of all signals | Market-adjusted return that removes broad directional drift on that day. |

---

## How $r_k$ Connects to Each Metric

1. **Maximum Favorable Excursion (`mfe20`):** Evaluates the sequence $r_1, r_2, \dots, r_{20}$ and records the maximum value.
2. **Maximum Adverse Excursion (`mae20`):** Evaluates the sequence $r_1, r_2, \dots, r_{20}$ and records the minimum (most negative) value.
3. **Theoretical Exit Ceiling (`oracle`):** Scans $r_1$ through $r_{20}$ sequentially and captures the peak $r_k$ value achieved *prior* to the first bar where $r_k \le -1.5$.
4. **Market-Neutral Performance (`adj10`, `adj20`):** Subtracts the cross-sectional mean of $r_{10}$ or $r_{20}$ across all active signals on that date to isolate stock-specific alpha from overall market movement.
