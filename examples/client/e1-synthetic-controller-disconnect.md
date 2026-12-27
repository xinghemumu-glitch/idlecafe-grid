# E1 synthetic harness report · controller_disconnect

Trials: 10 · stopped: 10 · chunks after stop: 0 · GPU verified: no

| metric | n | P50 ms | P95 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|
| event detection (monitor) | 0 | - | - | - | - |
| stop after detected signal | 0 | - | - | - | - |
| stop after event/expiry | 10 | 2.15 | 5.40 | 5.40 | 2.58 |
| buffer released after event/expiry | 10 | 3.34 | 6.67 | 6.67 | 3.92 |
| monitor detection after expiry | 10 | 1.69 | 4.04 | 4.04 | 1.93 |
| stop after last synthetic step | 10 | 6.02 | 6.36 | 6.36 | 5.85 |

CPU synthetic buffer only. Detection/stop/release describe this harness; GPU memory return, game experience and Win10/Win11 matrices remain untested.
