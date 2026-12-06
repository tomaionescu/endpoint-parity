# Endpoint Parity report

Endpoint `http://127.0.0.1:8081/v1`, model `qwen3.5-4b`, 16 fixtures.

**2 fail**  **14 pass**

| Fixture | Result | Mode | Check | Detail |
|---|---|---|---|---|
| empty-assistant-turn | pass |  |  |  |
| history-argument-types | pass |  |  |  |
| history-text-and-call | pass |  |  |  |
| history-two-calls | pass |  |  |  |
| multi-turn | pass |  |  |  |
| special-token-text | pass |  |  |  |
| system-with-tools | pass |  |  |  |
| tool-description-multiline | pass |  |  |  |
| tool-many | pass |  |  |  |
| tool-no-parameters | pass |  |  |  |
| tool-result-multiline | pass |  |  |  |
| tool-schema-keywords | pass |  |  |  |
| tool-without-parameters-key | fail | render | parity.prompt | line 7: reference has '', server has ', "parameters": {}' |
| unicode-system | fail | render | parity.tokens | first difference at 17: reference has "'Ø¨Ø§' 'ĠðŁĻĤ' 'ĠÃ©' '<\|im_end\|>' 'Ċ' '<\|im_start\|>' 'user' 'Ċ' 'O' 'Ã¹'", server has "'Ø¨Ø§' 'ĠðŁĻĤ' 'Ġe' 'Ìģ' '<\|im_end\|>' 'Ċ' '<\|im_start\|>' 'user' 'Ċ' 'O'" |
| user-content-parts | pass |  |  |  |
| user-whitespace | pass |  |  |  |
