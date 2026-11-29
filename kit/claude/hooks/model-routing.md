Model routing (model and reasoning level per task).

Chief (this session): if the task below clearly calls for a different model or reasoning level than the one now running, start the reply with one line in the user's language, for example `Suggestion: Opus, reasoning high (design task)`. Say nothing when the current setting fits. If you do not know the current reasoning level, suggest only for clearly heavy or clearly light tasks. Never change settings yourself; the user decides. Then do the task.

| Chief task | Model | Reasoning |
|---|---|---|
| Short question, status check, small edit | Sonnet | low |
| Ordinary implementation, clear bug fix | Sonnet | medium |
| Hard debugging, review, design, architecture decision | Opus | high |
| Large audit or high-risk analysis | Opus | xhigh |

Worker: this does not change when to delegate. When you do start a worker, pass both `model` and `effort` from this table on the call (this rule is the explicit instruction to set effort) and name the choice in one line.

| Worker task | model | effort |
|---|---|---|
| Mechanical: rename, batch edit, run tests | Haiku (`haiku`) | low |
| Needs some judgment | Sonnet (`sonnet`) | medium |
