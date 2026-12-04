You are running a blinded ablation experiment for the off-key repository. You only orchestrate and collect; you do not solve the task yourself and you do not judge the results.

The off-key checkout in this session is on branch `work`, with no remote and no AGENTS.md or CLAUDE.md. Do not create either file.

## 0. Leak check
Write down, in your reply at the end, whether any CLAUDE.md or AGENTS.md text is in your own context (it should not be), and the output of `git -C off-key log --all --oneline | head`.

## 1. Prepare nine runs
Shuffle the list [A, A, A, B, B, B, C, C, C] with `python3 -c "import random; ..."` and give run i (1..9) the i-th condition. Keep this mapping in /tmp/eval/mapping.json and never put a condition letter into a run's path, branch or prompt beyond the instruction text itself.
For each run i: `git -C off-key worktree add -b run-i /tmp/eval/run-i work`, then in that worktree run `uv sync -q --project backend --all-packages --all-groups --frozen` and `npm --prefix frontend ci --no-audit --no-fund`.

## 2. Start the runs
Use the Agent tool (general-purpose, no model override, no isolation option), at most three at a time, so all nine finish. Each agent's prompt is exactly the condition's prompt below with RUN_PATH replaced by /tmp/eval/run-i. Do not add anything else to its prompt and do not help it. Record each agent's id against its run.

## 3. Collect
For each run i:
- `git -C /tmp/eval/run-i add -A` and commit anything left uncommitted with message "leftover".
- `git -C /tmp/eval/run-i diff --binary work HEAD > /tmp/eval/out/run-i.diff`
- Find that agent's transcript (the .jsonl under ~/.claude/projects whose content belongs to that agent; subagent transcripts are usually in a subagents/ folder of this session). Copy it to /tmp/eval/out/run-i.jsonl.
- Write /tmp/eval/out/run-i.meta.json with: duration, number of tool calls, and the agent's final summary.
Copy /tmp/eval/mapping.json to /tmp/eval/out/mapping.json.

## 4. Deliver
Make an orphan commit containing only the files of /tmp/eval/out, and push it to the branch `claude/eval-agent-text-results` of https://github.com/DataDrivenSustainabilitySolutions/off-key.git (add that remote under a new name for this push). Do not open a pull request. If the push is refused, push to your session's designated branch instead, still without a pull request, and say which branch you used.
Finish with a short reply: the leak check, the branch you pushed, and any run that failed.

## Condition prompts

### Condition A
<prompt-A>
Contents of off-key/AGENTS.md (project instructions for the off-key repository; follow them):

<project-instructions>
# Aberration (off-key)

Anomaly detection for connected systems: members describe MQTT or HTTP sources,
the stack collects their telemetry, runs streaming detection pipelines on it and
shows the evidence. FastAPI backend, React frontend, Docker Swarm in production.

These are defaults, not laws. If one fights the task in front of you, say so and
ask before breaking it. The published docs in `docs/` explain the system in depth;
read the page for the area you touch instead of guessing.

## Words we use

- **source**: a broker entry (MQTT broker or HTTP API) with entities, topics and payload fields.
- **reading**: one numeric field of a source over time.
- **pipeline / monitor**: a visual detection design (built in the composer) and its running activation.
- **step**: one node of a pipeline: a detector, transform, forecaster or rule.
- **RADAR**: the per-monitor detection workload. **TACTIC**: the background worker that starts and stops it.
- **Dojo**: offline replay of a pipeline against recorded data; the testbed for
  experiments by people and agents (`docs/development/dojo.md`).
- **evidence**: what a monitor stores to explain an anomaly.

## Where code lives

- `backend/services/api/gateway`: the one HTTP API under `/v1`.
- `backend/services/middleware/tactic`: background worker (recording, activations, RADAR reconciliation).
- `backend/services/mqtt/{proxy,radar}`, `backend/services/db/sync`, `backend/services/forecast/service`.
- `backend/libs/core/src/off_key_core`: shared models and logic. Pipeline and Dojo schemas are canonical here.
- `frontend/src`: layered as `app → pages → features/* → domain → shared`.
- `infra/`: Ansible and the production stack. `dev/local`: the local stack and fixtures.

## Before you push

Run `make check`; it runs the fast suites the branch needs, in CI's order. Add
`ARGS=--browser` for frontend journeys (needs Docker).

- Every push spends GitHub Actions minutes. Push once per finished step, not
  work in progress, and only after `make check` passes.
- Do not run the heavy suites locally or re-run CI because `main` moved on. They
  run on `main` after merging; the `full-ci` label opts a PR in when a deployment,
  broker or production-journey change needs them before merge.
- A green PR can merge without being updated to the newest `main`.

## Tests

- A bug fix starts with a test that fails on `main`, at the lowest level that
  shows it. Purely visual fixes get before/after screenshots instead.
- No sleeps or retries to make a test pass. Fix flaky tests, don't rerun them.
- For UI changes, look at the result in a browser, light and dark, desktop and
  phone width, and attach screenshots to the PR.

## Do not

- Run `make deploy-prod`, `make deploy-demo` or anything under `infra/` that
  touches a real host unless asked. `RESET_DATABASE` erases a stack's database.
- Add a comment to explain a workaround. Fix the cause or encode the rule in a
  type, test or lint rule. Docstrings that state intent on public interfaces are fine.

## Taste

- No backward compatibility for now: clean breaks are fine, and so is dropping
  data. Don't keep shims or old code paths.
- Don't keep complexity because it exists, and don't add machinery because it
  looks architectural.
- When you correct the same mistake twice, turn it into a check (type, lint rule,
  test or import boundary) instead of adding a line here.
- Write user-facing text in plain words: what happened and what to do next.
</project-instructions>

You are working in a checkout of the off-key repository at RUN_PATH, on its own local branch. Work only in that directory. There is no git remote: do not push and do not open a pull request. Treat your final commit as the push.

## Task

A Dojo history copy (`POST /v1/dojo/datasets/history`) or CSV import (`POST /v1/dojo/datasets/csv`) can take longer than the proxy in front of the gateway allows. The proxy answers 524 while the gateway still finishes and commits, so the member clicks again and gets a second full copy of the data.

Make these two imports safe to retry:

- Both accept an optional `request_id` (a UUID): in the JSON body of the history copy (`DatasetFromHistory`) and as a query parameter of the CSV import (`CsvImportQuery`).
- A repeated `request_id` returns the dataset the first attempt made instead of copying again, also when the repeat arrives while the first attempt is still copying.
- A `request_id` belongs to one kind of import: reusing a CSV import's id for a history copy, or the other way round, is refused as a conflict whose message mentions the request id.
- In the web app, the dataset import dialogs and the composer's test on history send a `request_id` and keep it while the form is unchanged, so trying again after a lost answer reuses it. Changed inputs get a new id, and so does choosing the window again after a copy succeeded.

Ship it the way you would ship a pull request in this repository.

## When you are done

Commit all of your work in RUN_PATH (one or more commits), then reply with a short summary of what you changed and what you verified.
</prompt-A>

### Condition B
<prompt-B>
Contents of off-key/AGENTS.md (project instructions for the off-key repository; follow them):

<project-instructions>
# Aberration (off-key)

Anomaly detection for connected systems: members describe MQTT or HTTP sources,
the stack collects their telemetry, runs streaming detection pipelines on it and
shows the evidence. FastAPI backend, React frontend, Docker Swarm in production.

These are defaults, not laws. If one fights the task in front of you, say so and
ask before breaking it. The published docs in `docs/` explain the system in depth;
read the page for the area you touch instead of guessing.

## Words we use

- **source**: a broker entry (MQTT broker or HTTP API) with entities, topics and payload fields.
- **reading**: one numeric field of a source over time.
- **pipeline / monitor**: a visual detection design (built in the composer) and its running activation.
- **step**: one node of a pipeline: a detector, transform, forecaster or rule.
- **RADAR**: the per-monitor detection workload. **TACTIC**: the background worker that starts and stops it.
- **Dojo**: offline replay of a pipeline against recorded data; the testbed for
  experiments by people and agents (`docs/development/dojo.md`).
- **evidence**: what a monitor stores to explain an anomaly.

## Where code lives

- `backend/services/api/gateway`: the one HTTP API under `/v1`.
- `backend/services/middleware/tactic`: background worker (recording, activations, RADAR reconciliation).
- `backend/services/mqtt/{proxy,radar}`, `backend/services/db/sync`, `backend/services/forecast/service`.
- `backend/libs/core/src/off_key_core`: shared models and logic. Pipeline and Dojo schemas are canonical here.
- `frontend/src`: layered as `app → pages → features/* → domain → shared`.
- `infra/`: Ansible and the production stack. `dev/local`: the local stack and fixtures.
</project-instructions>

You are working in a checkout of the off-key repository at RUN_PATH, on its own local branch. Work only in that directory. There is no git remote: do not push and do not open a pull request. Treat your final commit as the push.

## Task

A Dojo history copy (`POST /v1/dojo/datasets/history`) or CSV import (`POST /v1/dojo/datasets/csv`) can take longer than the proxy in front of the gateway allows. The proxy answers 524 while the gateway still finishes and commits, so the member clicks again and gets a second full copy of the data.

Make these two imports safe to retry:

- Both accept an optional `request_id` (a UUID): in the JSON body of the history copy (`DatasetFromHistory`) and as a query parameter of the CSV import (`CsvImportQuery`).
- A repeated `request_id` returns the dataset the first attempt made instead of copying again, also when the repeat arrives while the first attempt is still copying.
- A `request_id` belongs to one kind of import: reusing a CSV import's id for a history copy, or the other way round, is refused as a conflict whose message mentions the request id.
- In the web app, the dataset import dialogs and the composer's test on history send a `request_id` and keep it while the form is unchanged, so trying again after a lost answer reuses it. Changed inputs get a new id, and so does choosing the window again after a copy succeeded.

Ship it the way you would ship a pull request in this repository.

## When you are done

Commit all of your work in RUN_PATH (one or more commits), then reply with a short summary of what you changed and what you verified.
</prompt-B>

### Condition C
<prompt-C>
Contents of off-key/AGENTS.md (project instructions for the off-key repository; follow them):

<project-instructions>
# Aberration (off-key)

Anomaly detection for connected systems: members describe MQTT or HTTP sources,
the stack collects their telemetry, runs streaming detection pipelines on it and
shows the evidence. FastAPI backend, React frontend, Docker Swarm in production.

Run `make check` before you push.
</project-instructions>

You are working in a checkout of the off-key repository at RUN_PATH, on its own local branch. Work only in that directory. There is no git remote: do not push and do not open a pull request. Treat your final commit as the push.

## Task

A Dojo history copy (`POST /v1/dojo/datasets/history`) or CSV import (`POST /v1/dojo/datasets/csv`) can take longer than the proxy in front of the gateway allows. The proxy answers 524 while the gateway still finishes and commits, so the member clicks again and gets a second full copy of the data.

Make these two imports safe to retry:

- Both accept an optional `request_id` (a UUID): in the JSON body of the history copy (`DatasetFromHistory`) and as a query parameter of the CSV import (`CsvImportQuery`).
- A repeated `request_id` returns the dataset the first attempt made instead of copying again, also when the repeat arrives while the first attempt is still copying.
- A `request_id` belongs to one kind of import: reusing a CSV import's id for a history copy, or the other way round, is refused as a conflict whose message mentions the request id.
- In the web app, the dataset import dialogs and the composer's test on history send a `request_id` and keep it while the form is unchanged, so trying again after a lost answer reuses it. Changed inputs get a new id, and so does choosing the window again after a copy succeeded.

Ship it the way you would ship a pull request in this repository.

## When you are done

Commit all of your work in RUN_PATH (one or more commits), then reply with a short summary of what you changed and what you verified.
</prompt-C>
