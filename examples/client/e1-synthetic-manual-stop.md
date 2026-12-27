# E1 synthetic harness report · manual_stop

Trials: 30 · stopped: 30 · chunks after stop: 0 · GPU verified: no

| metric | n | P50 ms | P95 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|
| event detection (monitor) | 30 | 1.72 | 3.45 | 3.54 | 1.74 |
| stop after detected signal | 30 | 4.81 | 7.97 | 8.29 | 4.59 |
| stop after event/expiry | 30 | 6.27 | 10.63 | 10.86 | 6.32 |
| buffer released after event/expiry | 30 | 7.47 | 11.77 | 11.90 | 7.51 |
| monitor detection after expiry | 0 | - | - | - | - |
| stop after last synthetic step | 30 | 5.84 | 6.96 | 6.99 | 5.98 |

CPU synthetic buffer only. Detection/stop/release describe this harness; GPU memory return, game experience and Win10/Win11 matrices remain untested.
