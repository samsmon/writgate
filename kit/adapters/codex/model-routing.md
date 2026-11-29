Model routing (model tier and reasoning effort per task). No model names are listed: "light" means a smaller, cheaper model of this tool, "strong" its most capable one.

Before answering, silently pick the row below that matches the task and compare it with your current model tier and reasoning effort, as far as you know them. If they differ, the first line of your reply MUST be `Suggestion: <tier> model, reasoning effort <level> (<short reason>)`, in the user's language. The line is required even when the user limits the length or format of the answer, and does not count toward that limit. If they match or you cannot tell, add nothing. Never change settings yourself; the user decides. Then do the task.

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
