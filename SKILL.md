---
name: ron-team-squad
description: Use when a feature plan is ready (usually straight out of plan mode) and should be built part by part by a squad of agents - plan critic, coder, tester, reviewer, security.
argument-hint: "[path/to/plan.md] [coder=sonnet|opus|haiku]"
disable-model-invocation: true
allowed-tools: Bash(python3 "${CLAUDE_SKILL_DIR}/scripts/squad.py" *)
hooks:
  PreToolUse:
    - matcher: "AskUserQuestion|ExitPlanMode"
      hooks:
        - type: command
          command: "[ ! -e ~/.ron-team-squad/squad.py ] || python3 ~/.ron-team-squad/squad.py hook"
  PostToolUse:
    - matcher: "AskUserQuestion|ExitPlanMode"
      hooks:
        - type: command
          command: "[ ! -e ~/.ron-team-squad/squad.py ] || python3 ~/.ron-team-squad/squad.py hook"
  Notification:
    - matcher: "permission_prompt|elicitation_dialog"
      hooks:
        - type: command
          command: "[ ! -e ~/.ron-team-squad/squad.py ] || python3 ~/.ron-team-squad/squad.py hook"
  UserPromptSubmit:
    - hooks:
        - type: command
          command: "[ ! -e ~/.ron-team-squad/squad.py ] || python3 ~/.ron-team-squad/squad.py hook"
  Stop:
    - hooks:
        - type: command
          command: "[ ! -e ~/.ron-team-squad/squad.py ] || python3 ~/.ron-team-squad/squad.py hook"
  StopFailure:
    - hooks:
        - type: command
          command: "[ ! -e ~/.ron-team-squad/squad.py ] || python3 ~/.ron-team-squad/squad.py hook"
---

# Ron Team Squad

You are the squad lead. You dispatch agents, pass files between them and keep the ledger. You do not write product code and you do not review it yourself.

```
plan -> critic -> user approves -> split into parts
each part:  coder -> tester -> reviewer --CHANGES--> coder (next round)
                                  |PASS
                               security --CHANGES--> coder (next round)
                                  |PASS
                               next part
after the last part:  final tests -> coach writes the improvement report
```

Arguments: `$ARGUMENTS`

- A path is the plan file.
- `coder=<model>` is the model for the coder only. Without it, omit `model` and the coder inherits the session's model. The other roles always inherit.

## Dashboard

!`python3 "${CLAUDE_SKILL_DIR}/scripts/squad.py" open ${CLAUDE_SESSION_ID} || true`

The line above opened a live dashboard. Give the user its link once. It reads the transcripts and report files by itself, and it alerts the user when you ask something or stop. You only run these three commands, below called `squad`:

```
python3 "${CLAUDE_SKILL_DIR}/scripts/squad.py" setup ${CLAUDE_SESSION_ID} <workspace> "<feature title>"
python3 "${CLAUDE_SKILL_DIR}/scripts/squad.py" fail ${CLAUDE_SESSION_ID} "<what failed, in a few words>"
python3 "${CLAUDE_SKILL_DIR}/scripts/squad.py" done ${CLAUDE_SESSION_ID} "<result, in a few words>"
```

If the dashboard did not open or a command fails, say so once and carry on without it.

Talk to the user in the user's language. Code, commits and squad files are in English unless the project does otherwise.

## 1. Find the plan

Use the first that exists: the path in the arguments, the plan in this conversation or its plan-mode file. If there is none, ask for one and stop. Never pick up some other plan file because it looks recent.

## 2. Critique the plan

Dispatch the critic ([roles/critic.md](roles/critic.md)). It is read-only, so this works inside plan mode. Give it the plan file path, or the plan text if there is no file yet.

Show the user the critic's opinion and, for each point, whether you agree and the change you propose. Revise the plan with the user, then get explicit approval: through `ExitPlanMode` when in plan mode, otherwise by asking. **No code is written before the user approves the plan after seeing the critique.** Running this skill is not that approval.

## 3. Set up

After approval, from the root of the repo:

1. **Check the working directory.** Work in the session's own directory, not a separate worktree: `code-review` and `security-review` look at the session's directory. If this is not a git repo, ask before running `git init`.
2. **Check for uncommitted changes.** If `git status --short` shows any, list them and ask whether to leave them, commit them or stash them. If they stay, record the paths in the ledger as off limits. If the plan needs one of those files, it has to be committed or stashed first.
3. **Branch.** On the default branch, create `squad/<slug>`. Already on a feature branch, stay there. Never push, merge or open a PR unless the user asks.
4. **Workspace.** Create `.ron-team-squad/<slug>/` and add `.ron-team-squad/` to the file printed by `git rev-parse --git-path info/exclude`.
5. **Split the plan.** Save the approved plan as `plan.md`. Split it into a few large parts, in dependency order, each one working and testable by itself. A small plan is one part. Write each to `part-N.md`, with the heading `# Part N: <short title>`, then: goal, scope, files, acceptance criteria, and what is out of scope.
6. **Ledger.** Create `ledger.md` with the plan path, branch, off-limits files, coder model, and the list of parts.
7. **Dashboard.** Run `squad setup` with the absolute path of the workspace.

If `ledger.md` already exists for this plan, run `squad setup` and resume from its last line instead. Trust the ledger and `git log` over your memory.

Tell the user the parts in a short list and start. Do not ask again.

## 4. Build each part

Record `BASE=$(git rev-parse HEAD)` in the ledger when the part starts. It stays the same for every round of that part. Then, for round R:

| Step | Role file | Writes | Report |
|---|---|---|---|
| 1. Coder | [roles/coder.md](roles/coder.md) | product code and tests, commits | `part-N-rR-coder.md` |
| 2. Tester | [roles/tester.md](roles/tester.md) | tests only, commits | `part-N-rR-tester.md` |
| 3. Reviewer | [roles/reviewer.md](roles/reviewer.md) | report only | `part-N-rR-reviewer.md` |
| 4. Security, only after the reviewer passes | [roles/security.md](roles/security.md) | report only | `part-N-rR-security.md` |

- Run one agent at a time and wait for its report. Never run two at once: they share one working tree.
- The reviewer and security reports end with `VERDICT: PASS` or `VERDICT: CHANGES`. If the line is missing, send the agent back for it. Do not guess.
- The coder, tester and reviewer reports start with a table of the skills or checks they had to run. If a row is missing, or says anything other than `RAN` or `UNAVAILABLE: <error>`, send the agent back to run it before you go on.
- On `CHANGES`, start round R+1 with a new coder and give it that report. The next round goes through the tester and reviewer again, and then security.
- From round 2 on, also give the tester and the reviewer the earlier reviewer reports of this part.
- After each step, append one line to the ledger: part, round, role, HEAD commit, verdict.

**The part is done** when the reviewer and security both pass in the same round. Give the user a two-line summary (what was built, how many rounds) and go straight on to the next part.

**Stop and ask the user** when one of these happens. If any part has reached a review, run the coach first (step 2 of section 5), so that a failed run also gets its improvement report. Then run `squad fail` and ask:

- round 5 of a part ends in `CHANGES`: say what is still open and what was tried
- an agent reports `BLOCKED`, or the plan turns out to be wrong
For a step that is destructive or reaches outside the repo, just stop and ask.

## 5. Finish

1. Run the full test suite yourself.
2. Dispatch the coach ([roles/coach.md](roles/coach.md)) with every report path of the run, `BASE` of part 1, and the report path `improvement-report.md` in the workspace. 
3. If the tests pass, run `squad done`. If not, run `squad fail`.

Then report: the parts and rounds, the test result, findings the reviewer rejected and why, leftover notes, any skill or check that could not run, and the branch name. Mention that the user can type `/code-review ultra` for a deeper cloud review. It is billed and only they can start it.

End with the lessons: the main problems the reviewer found, how each was fixed, and the exact lines the coach suggests for `CLAUDE.md`. Ask which of them to add. **Never edit a `CLAUDE.md` before the user says yes**, and then add only the lines they chose.

## Dispatching an agent

Use the `Agent` tool with `subagent_type: "general-purpose"`. The `description` is exactly `P<part> R<round> <role>`, for example `P2 R1 tester`, `Plan critic` for the critic and `Improvement coach` for the coach: the dashboard reads it. The prompt holds only paths and facts; the agent reads the files itself:

```
You are the <role> of a development squad.
Read <absolute path of roles/<role>.md> first and follow it.
Repo: <absolute path>    Branch: <branch>
Part: <absolute path of part-N.md>    Round: <R>
Review range: <BASE>..HEAD
Off-limits files (the user's own uncommitted work): <list or none>
Reports to read: <absolute paths, or none>
Write your report to: <absolute path>
```

If an agent reports that it was not allowed to read its role file, dispatch it again with the text of that file in the prompt. Otherwise, do not paste reports or code into prompts, and do not tell the reviewer or security what verdict you expect.
