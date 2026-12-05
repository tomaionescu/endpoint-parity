# Endpoint Parity report

Endpoint `http://127.0.0.1:8081/v1`, model `gpt-oss-20b`, 1 fixtures.

**1 skipped**

| Fixture | Result | Mode | Check | Detail |
|---|---|---|---|---|
| tool-call-last | skipped | render | parity.render_failed | llamacpp render route: HTTP 400: {"error":{"code":400,"message":"Cannot continue an assistant message that contains tool calls.","type":"invalid_request_error"}} |
