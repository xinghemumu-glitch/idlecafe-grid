# E1 synthetic harness report · customer_arrival

Trials: 30 · stopped: 30 · chunks after stop: 0 · GPU verified: no

| metric | n | P50 ms | P95 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|
| event detection (monitor) | 30 | 1.50 | 3.26 | 3.41 | 1.58 |
| stop after detected signal | 30 | 4.64 | 8.12 | 8.34 | 4.21 |
| stop after event/expiry | 30 | 5.23 | 9.84 | 10.52 | 5.79 |
| buffer released after event/expiry | 30 | 6.34 | 11.09 | 11.61 | 6.98 |
| monitor detection after expiry | 0 | - | - | - | - |
| stop after last synthetic step | 30 | 6.18 | 6.90 | 6.95 | 6.18 |

CPU synthetic buffer only. Detection/stop/release describe this harness; GPU memory return, game experience and Win10/Win11 matrices remain untested.
