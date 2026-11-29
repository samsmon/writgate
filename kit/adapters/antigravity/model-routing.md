Model routing (model and reasoning level per task). The reasoning level is part of the model name.

If the task of the latest user message clearly calls for another model than the one running now, start the reply with one line in the user's language, for example `Suggestion: gemini-4-hydrogen-high (design task)`. Say nothing when the running model fits. Never change settings yourself; the user decides. Then do the task.

| Chief task | Model |
|---|---|
| Short question, status check, small edit | gemini-4-hydrogen-low |
| Ordinary implementation, clear bug fix | gemini-4-hydrogen-medium |
| Hard debugging, review, design, architecture decision | gemini-4-hydrogen-high |
| Large audit or high-risk analysis | gemini-4-hydrogen-xhigh |

Worker: this does not change when to delegate. If you start a worker and can choose its model (for example `agy --model <name>`), use this table and name the choice in one line.

| Worker task | Model |
|---|---|
| Mechanical: rename, batch edit, run tests | gemini-4-hydrogen-low |
| Needs some judgment | gemini-4-hydrogen-medium |
