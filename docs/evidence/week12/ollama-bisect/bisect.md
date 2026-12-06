# Endpoint Parity bisection

Endpoint `http://127.0.0.1:11500/v1`, model `standin`. 87 releases from `v0.17.4` to `v0.40.21`; 14 were run, 0 could not be, 252 requests in 70.2 s.

| Change | Last release before | First release after | Checks |
|---|---|---|---|
| disappears | `v0.17.5` | `v0.17.6` | history-text-and-call render parity.prompt<br>history-two-calls render parity.prompt<br>system-with-tools render parity.prompt<br>tool-description-multiline render parity.prompt<br>tool-many render parity.prompt<br>tool-no-parameters render parity.prompt<br>tool-result-multiline render parity.prompt<br>user-whitespace render parity.prompt |
| disappears | `v0.40.16` | `v0.40.17` | tool-schema-keywords render parity.prompt |

Each row assumes its checks change once between the two ends. Both releases of a row were run, and ran the row's checks.

| Release | Result | Failing counted checks |
|---|---|---|
| `v0.17.4` | run | 12 |
| `v0.17.5` | run | 12 |
| `v0.17.6` | run | 4 |
| `v0.18.1` | run | 4 |
| `v0.20.2` | run | 4 |
| `v0.23.0` | run | 4 |
| `v0.32.4` | run | 4 |
| `v0.35.1` | run | 4 |
| `v0.40.10` | run | 4 |
| `v0.40.15` | run | 4 |
| `v0.40.16` | run | 4 |
| `v0.40.17` | run | 3 |
| `v0.40.18` | run | 3 |
| `v0.40.21` | run | 3 |
