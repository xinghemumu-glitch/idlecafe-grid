# E1 synthetic harness report · monitor_killed

Trials: 10 · stopped: 10 · chunks after stop: 0 · GPU verified: no

| metric | n | P50 ms | P95 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|
| event detection (monitor) | 0 | - | - | - | - |
| stop after detected signal | 0 | - | - | - | - |
| stop after event/expiry | 10 | 2.36 | 7.06 | 7.06 | 2.69 |
| buffer released after event/expiry | 10 | 3.87 | 8.67 | 8.67 | 4.26 |
| monitor detection after expiry | 0 | - | - | - | - |
| stop after last synthetic step | 10 | 5.56 | 7.31 | 7.31 | 5.83 |

CPU synthetic buffer only. Detection/stop/release describe this harness; GPU memory return, game experience and Win10/Win11 matrices remain untested.
