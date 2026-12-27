# E1 synthetic harness report · monitor_absent

Trials: 10 · stopped: 10 · chunks after stop: 0 · GPU verified: no

| metric | n | P50 ms | P95 ms | max ms | mean ms |
|---|---:|---:|---:|---:|---:|
| event detection (monitor) | 0 | - | - | - | - |
| stop after detected signal | 0 | - | - | - | - |
| stop after event/expiry | 10 | 4.09 | 7.24 | 7.24 | 4.50 |
| buffer released after event/expiry | 10 | 5.91 | 9.23 | 9.23 | 6.26 |
| monitor detection after expiry | 0 | - | - | - | - |
| stop after last synthetic step | 10 | 6.04 | 6.81 | 6.81 | 6.18 |

CPU synthetic buffer only. Detection/stop/release describe this harness; GPU memory return, game experience and Win10/Win11 matrices remain untested.
