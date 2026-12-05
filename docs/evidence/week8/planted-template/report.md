# Endpoint Parity report

Endpoint `http://127.0.0.1:8082/v1`, model `qwen`, 13 fixtures.

**13 fail**

| Fixture | Result | Mode | Check | Detail |
|---|---|---|---|---|
| plain-chat | fail | render | parity.prompt | generation prompt missing: the reference ends with '<\|im_start\|>assistant\n<think>\n', the server's prompt ends with '<\|im_end\|>\n<\|im_start\|>assistant<think>\n'; whitespace differs; first on line 3: reference has '\n', server has '' |
| system-prompt | fail | render | parity.prompt | generation prompt missing: the reference ends with '<\|im_start\|>assistant\n<think>\n', the server's prompt ends with '<\|im_end\|>\n<\|im_start\|>assistant<think>\n'; whitespace differs; first on line 5: reference has '\n', server has '' |
| tool-auto | fail | render | parity.prompt | generation prompt missing: the reference ends with '<\|im_start\|>assistant\n<think>\n', the server's prompt ends with '<\|im_end\|>\n<\|im_start\|>assistant<think>\n'; whitespace differs; first on line 34: reference has '\n', server has '' |
| tool-description-html-chars | fail | render | parity.prompt | generation prompt missing: the reference ends with '<\|im_start\|>assistant\n<think>\n', the server's prompt ends with '<\|im_end\|>\n<\|im_start\|>assistant<think>\n'; whitespace differs; first on line 34: reference has '\n', server has '' |
| tool-history-nested-args | fail | render | parity.prompt | generation prompt missing: the reference ends with '<\|im_start\|>assistant\n<think>\n', the server's prompt ends with '<\|im_end\|>\n<\|im_start\|>assistant<think>\n'; whitespace differs; first on line 53: reference has '\n', server has '' |
| tool-history-reasoning | fail | render | parity.prompt | generation prompt missing: the reference ends with '<\|im_start\|>assistant\n<think>\n', the server's prompt ends with '<\|im_end\|>\n<\|im_start\|>assistant<think>\n'; whitespace differs; first on line 50: reference has '\n', server has '' |
| tool-named | fail | render | parity.prompt | generation prompt missing: the reference ends with '<\|im_start\|>assistant\n<think>\n', the server's prompt ends with '<\|im_end\|>\n<\|im_start\|>assistant<think>\n'; whitespace differs; first on line 35: reference has '\n', server has '' |
| tool-nested-args | fail | render | parity.prompt | generation prompt missing: the reference ends with '<\|im_start\|>assistant\n<think>\n', the server's prompt ends with '<\|im_end\|>\n<\|im_start\|>assistant<think>\n'; whitespace differs; first on line 34: reference has '\n', server has '' |
| tool-parallel | fail | render | parity.prompt | generation prompt missing: the reference ends with '<\|im_start\|>assistant\n<think>\n', the server's prompt ends with '<\|im_end\|>\n<\|im_start\|>assistant<think>\n'; whitespace differs; first on line 34: reference has '\n', server has '' |
| tool-required | fail | render | parity.prompt | generation prompt missing: the reference ends with '<\|im_start\|>assistant\n<think>\n', the server's prompt ends with '<\|im_end\|>\n<\|im_start\|>assistant<think>\n'; whitespace differs; first on line 34: reference has '\n', server has '' |
| tool-result-parts | fail | render | parity.prompt | generation prompt missing: the reference ends with '<\|im_start\|>assistant\n<think>\n', the server's prompt ends with '<\|im_end\|>\n<\|im_start\|>assistant<think>\n'; whitespace differs; first on line 50: reference has '\n', server has '' |
| tool-result-string | fail | render | parity.prompt | generation prompt missing: the reference ends with '<\|im_start\|>assistant\n<think>\n', the server's prompt ends with '<\|im_end\|>\n<\|im_start\|>assistant<think>\n'; whitespace differs; first on line 50: reference has '\n', server has '' |
| tool-unicode-args | fail | render | parity.prompt | generation prompt missing: the reference ends with '<\|im_start\|>assistant\n<think>\n', the server's prompt ends with '<\|im_end\|>\n<\|im_start\|>assistant<think>\n'; whitespace differs; first on line 34: reference has '\n', server has '' |
