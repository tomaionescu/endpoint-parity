# Endpoint Parity bisection

Endpoint `http://127.0.0.1:8081/v1`, model `qwen3.5-4b`. 64 releases from `r000` to `r063`; 8 were run, 0 could not be, 190 requests in 9.9 s.

| Change | Last release before | First release after | Checks |
|---|---|---|---|
| appears | `r054` | `r055` | plain-chat render parity.prompt<br>system-prompt render parity.prompt<br>tool-auto render parity.prompt<br>tool-description-html-chars render parity.prompt<br>tool-history-nested-args render parity.prompt<br>tool-history-reasoning render parity.prompt<br>tool-named render parity.prompt<br>tool-nested-args render parity.prompt<br>tool-parallel render parity.prompt<br>tool-required render parity.prompt<br>tool-result-parts render parity.prompt<br>tool-result-string render parity.prompt<br>tool-unicode-args render parity.prompt |

Each row assumes its checks change once between the two ends. Both releases of a row were run, and ran the row's checks.

| Release | Result | Failing counted checks |
|---|---|---|
| `r000` | run | 0 |
| `r031` | run | 0 |
| `r047` | run | 0 |
| `r051` | run | 0 |
| `r053` | run | 0 |
| `r054` | run | 0 |
| `r055` | run | 13 |
| `r063` | run | 13 |
