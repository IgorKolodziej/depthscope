# Liquidity forecasting pilot

The pilot used a 270-second capture from Coinbase and Kraken on 19 December 2026, starting at 21:10:25 UTC. It covered both sides of the BTC/USD and ETH/USD books. Forecasts were issued every five seconds for displayed depth 60 seconds ahead. Each model trained in receipt-time order as outcomes arrived. After a 150-second warmup, the comparison included 96 matched targets across 12 forecast times, with 24 targets per venue and asset.

| Inputs | Online linear MAE (USD) | Adaptive forest MAE (USD) | Adaptive forest RMSE (USD) |
|---|---:|---:|---:|
| Original features | 1,131,595 | 238,212 | 423,227 |
| Add depth changes | 1,133,088 | 236,799 | 419,122 |
| Add depth volatility, book activity and signed returns | 1,169,792 | 236,483 | 419,309 |
| Add UTC calendar features | 1,169,800 | 227,058 | 405,528 |
| Add second-venue inputs and midpoint divergence | 1,406,428 | 236,525 | 421,185 |

Persistence scored $260,249 MAE and $451,856 RMSE. EWMA had the lowest errors at $215,746 MAE and $377,284 RMSE. The strongest forest scored $227,058 MAE, 12.75% below persistence.

The forecasts overlap, and each online model had few resolved training examples. This brief capture covers one time of day and one day of the week, so the calendar result calls for evaluation over more sessions.

Replay the original capture if it is available locally.

```bash
python -m scripts.ablation build/pilot.jsonl.gz
```

For a fresh sample, build the native library with `make` and supply a new capture path.

```bash
python -m scripts.ablation build/pilot-new.jsonl.gz --capture 270
```
