Model routing (model tier and reasoning effort per task). No model names are listed: "light" means a smaller, cheaper model of this tool, "strong" its most capable one.

If the task below clearly calls for another tier or reasoning effort than the current setting, start the reply with one line in the user's language, for example `Suggestion: strong model, reasoning effort high (design task)`. Say nothing when the current setting fits or when you cannot tell. Never change settings yourself; the user decides. Then do the task.

| Chief task | Model tier | Reasoning effort |
|---|---|---|
| Short question, status check, small edit | light | low |
| Ordinary implementation, clear bug fix | standard | medium |
| Hard debugging, review, design, architecture decision | strong | high |
| Large audit or high-risk analysis | strong | highest available |

Worker: this does not change when to delegate. If you start a subagent and can choose its model or effort, use this table and name the choice in one line.

| Worker task | Model tier | Reasoning effort |
|---|---|---|
| Mechanical: rename, batch edit, run tests | light | low |
| Needs some judgment | standard | medium |
