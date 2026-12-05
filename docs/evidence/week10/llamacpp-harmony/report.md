# Endpoint Parity report

Endpoint `http://127.0.0.1:8081/v1`, model `gpt-oss-20b`, 13 fixtures.

**7 fail**  **6 pass**

| Fixture | Result | Mode | Check | Detail |
|---|---|---|---|---|
| (all) | skipped | render | parity.date_adopted | the server's prompts carry 'Current date: 2026-12-05'; openai-harmony prints no date unless given one, so the reference was rendered with the same date and the date itself was not compared |
| plain-chat | pass |  |  |  |
| system-prompt | fail | render | parity.prompt | whitespace differs; first on line 9: reference has '', server has '\n\n' |
| tool-auto | pass |  |  |  |
| tool-description-html-chars | pass |  |  |  |
| tool-history-nested-args | fail | render | parity.prompt | <\|constrain\|> appears 1 times in the reference and 0 in the server's prompt; the content of message 3 (tool) is in the reference prompt but not, as written, in the server's; line 18: reference has '    unit?: "celsius" \| "fahrenheit",\n    wind?: boolean,\n   ...', server has 'unit?: \n                "celsius" \| "fahrenheit", wind?: \n  ...'; line 23: reference has '<\|constrain\|>', server has ''; line 23: reference has '{"temperature_c": 22, "wind_kmh": 9}', server has '"{\\"temperature_c\\": 22, \\"wind_kmh\\": 9}"' |
| tool-history-reasoning | fail | render | parity.prompt | <\|constrain\|> appears 1 times in the reference and 0 in the server's prompt; the content of message 3 (tool) is in the reference prompt but not, as written, in the server's; line 19: reference has '<\|constrain\|>', server has ''; line 19: reference has '{"temperature_c": 22}', server has '"{\\"temperature_c\\": 22}"' |
| tool-named | fail | nonstream | tool.wrong_name | expected a call to 'get_time', got ['get_weather'] |
| tool-named | fail | stream | tool.wrong_name | expected a call to 'get_time', got ['get_weather'] |
| tool-nested-args | fail | render | parity.prompt | line 18: reference has '    // YYYY-MM-DD\n    date: string,\n    // HH:MM\n    time: s...', server has 'date: \n                string, time: \n                string...' |
| tool-parallel | pass |  |  |  |
| tool-required | pass |  |  |  |
| tool-result-parts | fail | render | parity.prompt | <\|constrain\|> appears 1 times in the reference and 0 in the server's prompt; the content of message 3 (tool) is in the reference prompt but not, as written, in the server's; line 21: reference has '<\|constrain\|>', server has ''; line 21: reference has '{"temperature_c": 22, "sky": "clear"}', server has '"{\\"temperature_c\\": 22, \\"sky\\": \\"clear\\"}"' |
| tool-result-string | fail | render | parity.prompt | <\|constrain\|> appears 1 times in the reference and 0 in the server's prompt; the content of message 3 (tool) is in the reference prompt but not, as written, in the server's; line 21: reference has '<\|constrain\|>', server has ''; line 21: reference has '{"temperature_c": 22, "sky": "clear"}', server has '"{\\"temperature_c\\": 22, \\"sky\\": \\"clear\\"}"' |
| tool-unicode-args | pass |  |  |  |
