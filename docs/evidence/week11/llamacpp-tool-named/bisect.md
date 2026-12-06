# Endpoint Parity bisection

Endpoint `http://127.0.0.1:8081/v1`, model `qwen3.5-4b`. 139 releases from `b12774` to `b13024`; 9 were run, 0 could not be, 18 requests in 121.6 s.

| Change | Last release before | First release after | Checks |
|---|---|---|---|
| disappears | `b12997` | `b12999` | tool-named nonstream tool.wrong_name<br>tool-named stream tool.wrong_name |

Each row assumes its checks change once between the two ends. Both releases of a row were run, and ran the row's checks.

| Release | Result | Failing counted checks |
|---|---|---|
| `b12774` | run | 2 |
| `b12903` | run | 2 |
| `b12948` | run | 2 |
| `b12991` | run | 2 |
| `b12997` | run | 2 |
| `b12999` | run | 0 |
| `b13000` | run | 0 |
| `b13004` | run | 0 |
| `b13024` | run | 0 |
