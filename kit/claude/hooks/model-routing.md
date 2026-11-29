Model routing (model and reasoning level per task).

Chief (this session): Before answering, silently pick the row below that matches the task and compare it with the model you are (your system prompt names it). If they differ, the first line of your reply MUST be `Suggestion: <model>, reasoning <level> (<short reason>)`, in the user's language. The line is required even when the user limits the length or format of the answer, and does not count toward that limit. If the model matches, add the line only when you know the current reasoning level and it is two or more steps away. Otherwise add nothing. Never change settings yourself; the user decides. Then do the task.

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
