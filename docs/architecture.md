# How Munshi works

These diagrams describe the code. The report needs D1, D2 and D3 drawn by hand, so use them as a reference and draw your own.

## D1. The implemented system

```mermaid
flowchart TB
  person["Person at the desk"] --> app["Web app, replay.py or agent.py"]
  app --> inbox[("Inbox")]
  inbox --> sup["Supervisor"]
  sup -->|"one process per item"| worker["Worker"]
  worker --> strat{"Kind of work"}
  strat --> clerk["Clerk: small batches of tool calls"]
  strat --> research["Enquiry: two readers and a check"]
  strat --> review["Review of new records"]
  clerk & research & review -->|"text only"| model["Model"]
  clerk & research & review --> tools["Toolbox"]
  tools --> desk["Desk: permissions"]
  desk --> file[("Case file, SQLite")]
  tools --> library[("230 judgments, read only")]
  clerk --> check["Answer check"]
  check --> file
  desk --> proposal["Proposal"]
  proposal -->|"exact approval by a person"| effect["Effect and receipt in one transaction"]
  effect --> file
```

**Trust boundaries**

| Boundary | Rule | Code |
|---|---|---|
| Person to data | Permission comes only from the trusted actor record. A blocked read and a missing record give the same answer. | `desk.py` |
| Document to agent | Document text is evidence. Instructions inside it carry no authority. | `desk.py`, prompts |
| Model to answer | Quotes, versions and offsets come from code. Problems found by the check go back to the model, at most twice. Anything still open is shown with the answer. | `clerk.py` |
| Proposal to effect | An approval matches one action, one payload and one set of source versions. A change makes it stale. | `desk.py` |
| Agent to scoring | Answer files cannot be opened by an agent process. | `guard.py` |
| Team to client | A reply to an outside person is compared with everything that person may not see before it is released. | `service.py` |

**Interruption.** The event cursor, inbox and effects live in SQLite, outside the worker. An effect and its receipt are saved in one transaction. After a timeout or a restart, the new worker looks for the receipt before doing anything. If the supervisor dies, its worker stops too.

## Choices made and rejected

| Task | Built | Used by the app | Why, and what the runs showed |
|---|---|---|---|
| 1. Organising work | `solo`, `relay`, `fanout`, `adaptive` | `adaptive` | Later steps can depend on what earlier ones found. It passed 4 of 4 requests. The fixed plans passed 2 of 4 when the answers were read |
| 2. Context | `recent`, `full`, `rolling`, `ledger` | `ledger` | It carries sources, permissions, correction and deletion. It was the worst on answers at first (10 of 16) and only ties the simpler methods after fixes |
| 3. Investigation | `single`, `rounds`, `chairs` | `chairs` | It searches for the opposite view separately. It stated more claims and none was unsupported, but it did **not** find more of the reference findings |
| 4. Initiative | `reactive`, `proactive`, `adaptive` | `adaptive` | Checks in code decide whether a new record deserves a model call. It used slightly fewer calls than `proactive` (82 against 87 in the story) but raised fewer changes early (6 against 9 of 9) |
| 5. Evaluation | `outcome`, `trace`, `judge`, `layered` | none, used in experiments only | Rules caught 5 of 5 planted faults for free. The judge added one more failure. `layered` had the most right verdicts, 13 of 18, but still accepted 5 of 11 failed runs |

These come from small samples. See [findings.md](findings.md).

## D2. A different architecture, not built

A blackboard with specialist agents: a records agent, a research agent, a calendar agent and a critic. Each watches a shared board and posts when it can help. No supervisor decides the order.

| | Implemented | Blackboard |
|---|---|---|
| Who decides the next step | One worker, one item at a time | Whichever agent responds |
| Unexpected work | Handled by replanning in small batches | More natural: a specialist simply reacts |
| Cost | Bounded per item | Harder to bound, since agents react to each other |
| Approvals and permissions | One gate | Every agent needs the gate, or a shared one |
| Explaining a result | Read one trace | Reconstruct from many posts |
| Best fit | One file with strict approvals | Many files with work arriving in parallel |

It was not chosen because the hard parts of this assignment are exact approvals, single effects and recovery, and each is easier to prove with one writer.

## D3. How memory lives

```mermaid
flowchart LR
  doc["Record v1"] --> extract["Model lists facts"]
  extract --> verify{"Is the value in that passage?"}
  verify -->|no| refuse["Refused"]
  verify -->|yes| active["Active fact: value, holder, limit, source, version, passage"]
  doc2["Record v2 replaces v1"] --> compare{"Did this passage change?"}
  active --> compare
  compare -->|no| carry["Carried to v2"]
  compare -->|yes| old["Superseded, kept in history"]
  active --> fix["Person corrects"] --> old
  active --> del["Person deletes"] --> tomb["Tombstone: not learned again from that source"]
  active & carry --> pick["Chosen for the question, within the reader's permission"]
  pick --> context["Context for the model"]
  old --> stale["Saved work that relied on it is marked out of date"]
```

- **Authority.** A court record outranks an email. A weaker source cannot replace a stronger one.
- **Permission.** A fact is at least as restricted as its source. A person's correction, and the reason for it, stay inside the team.
- **Restart.** Memory is in the workspace file, so a new process continues with nothing passed to it but the path.
- **Lessons** are separate from facts. One is kept only after a run hit a real problem, and only if it contains no case details.
