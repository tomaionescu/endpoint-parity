# Endpoint Parity bisection

Endpoint `http://127.0.0.1:11500/v1`, model `standin`. 87 releases from `v0.17.4` to `v0.40.21`; 11 were run, 0 could not be, 165 requests in 14.7 s.

| Change | Last release before | First release after | Checks |
|---|---|---|---|
| disappears | `v0.17.5` | `v0.17.6` | tool-auto render parity.prompt<br>tool-history-reasoning render parity.prompt<br>tool-named render parity.prompt<br>tool-parallel render parity.prompt<br>tool-required render parity.prompt<br>tool-result-parts render parity.prompt<br>tool-result-string render parity.prompt<br>tool-unicode-args render parity.prompt |
| disappears | `v0.19.0` | `v0.20.0` | tool-nested-args render parity.prompt |

Each row assumes its checks change once between the two ends. Both releases of a row were run, and ran the row's checks.

| Release | Result | Failing counted checks |
|---|---|---|
| `v0.17.4` | run | 11 |
| `v0.17.5` | run | 11 |
| `v0.17.6` | run | 3 |
| `v0.18.1` | run | 3 |
| `v0.18.3` | run | 3 |
| `v0.19.0` | run | 3 |
| `v0.20.0` | run | 2 |
| `v0.20.2` | run | 2 |
| `v0.23.0` | run | 2 |
| `v0.32.4` | run | 2 |
| `v0.40.21` | run | 2 |
