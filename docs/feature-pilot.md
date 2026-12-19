# Liquidity forecasting pilot

The pilot used a 270-second capture from Coinbase and Kraken on 19 December 2026, starting at 21:10:25 UTC. It covered both sides of the BTC/USD and ETH/USD books. Forecasts were issued every five seconds for displayed depth 60 seconds ahead. Each model trained in receipt-time order as outcomes arrived. After a 150-second warmup, the comparison included 96 matched targets across 12 forecast times, with 24 targets per venue and asset.

River's `LinearRegression` learns the difference between `log1p(future depth)` and `log1p(EWMA at issue)`. The EWMA gives each new one-second observation a weight of 0.2. The model starts at that forecast and learns a correction using Huber loss (epsilon 0.2) and L2 regularization (0.001). Each forecast saves the inputs scaled by River's `StandardScaler` at issue time. Once the target arrives, the model scores the saved forecast in dollars before learning from those inputs.

| Inputs | River linear MAE (USD) | Adaptive forest MAE (USD) | Adaptive forest RMSE (USD) |
|---|---:|---:|---:|
| Original features | 217,615 | 238,212 | 423,227 |
| Add depth changes | 220,960 | 236,799 | 419,122 |
| Add depth volatility, book activity and signed returns | 225,988 | 236,483 | 419,309 |
| Add UTC calendar features | 229,772 | 227,058 | 405,528 |
| Add second-venue inputs and midpoint divergence | 231,885 | 236,525 | 421,185 |

Persistence scored $260,249 MAE and $451,856 RMSE. EWMA had the lowest errors at $215,746 MAE and $377,284 RMSE. The linear model came closest with the original features. With all single-venue features, its MAE fell from $1,169,800 for the previous zero-initialized model to $229,772. The strongest forest scored $227,058 MAE, 12.75% below persistence.

The forecasts overlap, and each online model had few resolved training examples. This brief capture covers one time of day and one day of the week, so the calendar result calls for evaluation over more sessions.

Replay the original capture if it is available locally.

```bash
python -m scripts.ablation build/pilot.jsonl.gz
```

For a fresh sample, build the native library with `make` and supply a new capture path.

```bash
python -m scripts.ablation build/pilot-new.jsonl.gz --capture 270
```
