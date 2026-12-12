# Chief and workers

Detail for the chief and worker part of rule 2, moved out of the README. Spec format and what is not verified: [`kit/worker-delegation.md`](../kit/worker-delegation.md).

Added to the rules block as part of rule 2; detail in [`kit/worker-delegation.md`](../kit/worker-delegation.md). The idea: the session you talk to is the **chief**. It does the work itself by default and starts a cheaper **worker** only when the task is big enough to be worth the overhead.

```mermaid
flowchart TD
    U["User prompt"] --> C{"Small fix, design,<br/>debugging or review?"}
    C -- yes --> S["Chief does it"]
    C -- no --> E["Estimate cost as % of<br/>the 5-hour window"]
    E --> T{"Above threshold?"}
    T -- no --> S
    T -- yes --> P["Chief writes a spec and starts a worker"]
    P --> W["Worker edits only allowed files<br/>and reports DONE or BLOCKED"]
    W --> V["Chief runs the verify command<br/>and checks git diff --stat"]
    V --> R{"Passes?"}
    R -- yes --> A["Approve, report to user"]
    R -- "no, first time" --> P
    R -- "no, second time" --> S
```

## Process view

The same flow as a swimlane diagram: circles are events, diamonds are gateways, boxes are tasks, and each lane is one role. Mermaid has no native BPMN notation, so this is a BPMN-style drawing, not a validated BPMN model. The numbers match the table below.

```mermaid
flowchart TD
    subgraph LU["Lane: User"]
        S(("Start: prompt"))
        E(("End: short report"))
    end
    subgraph LC["Lane: Chief (main session)"]
        C1["1. Classify the task"]
        G1{"Small fix, design,<br/>debugging or review?"}
        C2["2. Do the work directly"]
        C3["3. Estimate cost as % of<br/>the 5-hour window"]
        G2{"Above the<br/>threshold?"}
        C4["4. Claim the task in<br/>docs/CURRENT_OPS.md"]
        C5["5. Write the spec and<br/>a one-line reason"]
        C8["8. Verify: run the command,<br/>check git diff --stat"]
        G3{"Passes and<br/>in scope?"}
        G4{"First failure?"}
        C9["9. Reject once with<br/>a concrete fix"]
        C10["10. Take over and finish"]
        C11["11. Approve, close the row,<br/>note estimate vs actual"]
    end
    subgraph LW["Lane: Worker (cheaper model)"]
        W6["6. Edit allowed files only"]
        W7["7. Run the verify command<br/>and report with evidence"]
        G5{"DONE or<br/>BLOCKED?"}
    end
    S --> C1 --> G1
    G1 -- yes --> C2 --> E
    G1 -- no --> C3 --> G2
    G2 -- no --> C2
    G2 -- yes --> C4 --> C5 --> W6 --> W7 --> G5
    G5 -- DONE --> C8 --> G3
    G5 -- BLOCKED --> C10
    G3 -- yes --> C11 --> E
    G3 -- no --> G4
    G4 -- yes --> C9 --> W6
    G4 -- no --> C10 --> C11
```

What each step does:

| Step | Lane | What happens | Result |
|---|---|---|---|
| Start | User | You send a prompt to the session you are talking to. That session is the chief. | A task enters the flow. |
| 1 | Chief | Decides what kind of task it is. Questions, small fixes (about 15 lines or less), design decisions, debugging that needs judgment and reviews are never delegated. | Go to 2 for those, otherwise go to 3. |
| 2 | Chief | Does the work itself, with no spec and no worker. This is also the exit when the estimate is below the threshold. | Work done at the cost of one session. |
| 3 | Chief | Reads the usage figures if the host exposes them, otherwise uses task size as a proxy, and estimates the cost as a percentage of the 5-hour window. Detail in "Choosing the threshold" below. | An estimate and the threshold that applies. |
| 4 | Chief | Adds one `running` row for the task to `docs/CURRENT_OPS.md`, named `subagent-<purpose>-<n>`, so other agents see the work and the files are locked. | A visible claim on the files. |
| 5 | Chief | Writes the spec: goal, allowed files, one verify command, evidence required. It also writes one line saying which threshold applied and why. The spec points the worker at the project rules file. | A bounded task the worker can follow without exploring the repository. |
| 6 | Worker | Makes the change. It reads and edits only the files in the allowed list. It does not commit, push or run destructive commands. | Changed files inside the allowed list. |
| 7 | Worker | Runs the verify command once and reports `DONE` or `BLOCKED` with the trimmed command output, the files changed, and anything skipped. It never approves its own work. | A report with evidence. |
| 8 | Chief | Runs the verify command itself and `git diff --stat`, then compares the changed files with the allowed list. The worker's own report is not trusted. | A pass or fail, and a scope check. |
| 9 | Chief | On the first failure, rejects once with one concrete fix instruction and sends the task back to the worker. | One retry, no review loop. |
| 10 | Chief | Takes over: after a second failure, after a `BLOCKED` report, or when the diff shows a file outside the list (that change is reverted first). The chief finishes the task itself. | The task is finished by the chief. |
| 11 | Chief | Approves at once when the test is green and the scope is clean, sets the log row to `done`, reads the usage figures again, and notes estimated against actual in the closing report. | A closed row and one calibration line. |
| End | User | The chief sends a short report. The worker never talks to you directly. | You read what changed and how it was checked. |

## Threshold

The threshold is elastic:

| Condition | Threshold for delegating |
|---|---|
| Default | Estimated cost above 5% of the 5-hour usage window |
| 5-hour window at 70% used or more, or weekly limit at 80% or more | Estimated cost above 2% |

## Choosing the threshold

This is step 3 of the process view in detail.

```mermaid
flowchart TD
    A(["T1. Task looks big"]) --> B{"T2. Does the host expose<br/>usage figures?"}
    B -- yes --> C["T3. Read 5-hour and<br/>weekly percent used"]
    C --> D{"T4. 5-hour at 70% or more,<br/>or weekly at 80% or more?"}
    D -- yes --> T2["Threshold = 2%"]
    D -- no --> T5["Threshold = 5%"]
    T2 --> X{"T5. Estimated cost above<br/>the threshold?"}
    T5 --> X
    X -- yes --> DEL(["Delegate (go to step 4)"])
    X -- no --> SELF(["Do it yourself (step 2)"])
    B -- no --> P{"T6. Is any size proxy true?"}
    P -- yes --> DEL
    P -- no --> SELF
```

| Step | What happens |
|---|---|
| T1 | The chief has judged the task as possibly large (step 1 of the process view did not exclude it). |
| T2 | It checks whether the host gives it real usage numbers. Some do, and some expose nothing. |
| T3 | If yes, it reads the percent used for the 5-hour window and for the weekly limit. The values are whole numbers. |
| T4 | It sets the threshold. When the quota is running low (5-hour window at 70% used or more, or weekly limit at 80% or more), smaller tasks move to workers, so the threshold drops from 5% to 2%. |
| T5 | It compares its estimate of the task's cost, as a percentage of the 5-hour window, with the threshold. Above: delegate. Otherwise: do it directly. |
| T6 | Without usage figures it falls back to size: about 10 or more files, a test or build loop with long repeated output, a wide read sweep where only the conclusion matters, a batch longer than about 2 minutes, or bulk generation. One true proxy is enough to delegate. |

Where the host exposes usage figures, the chief reads the real numbers before and after the task. Where it does not, the chief uses task size as a proxy: about 10 or more files, long repeated test output, a wide read sweep, a batch over about 2 minutes.

Three contract points keep delegation from leaking tokens or trust:

1. The spec names the allowed files and one verify command. The worker does not read or edit anything else.
2. The worker never approves its own work. The chief runs the verify command and `git diff --stat` itself.
3. One retry, then the chief takes over. No review loops.

The estimate is a guess and the rule is text, not a hook. The reference document lists what is not verified.
