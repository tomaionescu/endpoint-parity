# Endpoint Parity report

Endpoint `http://127.0.0.1:8081/v1`, model `gpt-oss-20b`, 13 fixtures.

**1 fail**  **12 pass**

| Fixture | Result | Mode | Check | Detail |
|---|---|---|---|---|
| plain-chat | pass |  |  |  |
| system-prompt | pass |  |  |  |
| tool-auto | pass |  |  |  |
| tool-description-html-chars | pass |  |  |  |
| tool-history-nested-args | pass |  |  |  |
| tool-history-reasoning | pass |  |  |  |
| tool-named | pass |  |  |  |
| tool-nested-args | pass |  |  |  |
| tool-parallel | pass |  |  |  |
| tool-required | pass |  |  |  |
| tool-result-parts | fail | render | parity.prompt | line 21: reference has '[{"type": "text", "text": ', server has ''; line 21: reference has '}]', server has '' |
| tool-result-string | pass |  |  |  |
| tool-unicode-args | pass |  |  |  |
