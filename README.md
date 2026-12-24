# squadloop

**Hand Claude Code a plan. A squad of agents builds it, tests it, reviews it and secures it, and you watch it happen on a live dashboard.**

One agent that writes code and also judges it tends to like its own work. squadloop splits the job: one agent writes, another tries to break it, a third decides whether it is good enough, and a fourth looks for security holes. Work goes back to the coder until there are no real findings left.

![The squadloop dashboard during a run](docs/dashboard.png)

## How it works

You write a plan in plan mode, then type `/ron-team-squad`.

```mermaid
flowchart LR
    P[Your plan] --> C[Plan critic]
    C --> A{You approve}
    A -- change it --> P
    A -- yes --> S[Split into parts]
    S --> D
    subgraph loop [For each part]
        D[Coder] --> T[Tester] --> R{Reviewer}
        R -- changes --> D
        R -- pass --> X{Security}
        X -- changes --> D
    end
    X -- pass --> N[Next part] --> L[Improvement report]
```

| Role | What it does | What it may change |
|---|---|---|
| **Critic** | Checks your plan against the real code before anything is built | nothing |
| **Coder** | Writes small, clean code, tests first | code and tests |
| **Tester** | Runs and extends the tests, does hands-on QA like a real user, tries to break it, and runs two code reviews | tests |
| **Reviewer** | Rules on every finding: confirmed, or rejected with a reason | nothing, except deleting a test for a rejected finding |
| **Security** | Looks for attacks that could really happen | nothing |
| **Coach** | Turns the problems of this run into lessons for the next one | nothing |

Nothing is built until you have read the critic's opinion and approved the plan. After that the squad moves from part to part by itself.

## It learns from every run

When a run ends, also when it fails, the coach writes an improvement report: what the reviewer found, how each problem was fixed, why it happened, and how to stop it from coming back. That can be a test, a linter rule, or a line for your `CLAUDE.md`. The lines come ready to paste, and nothing is added to `CLAUDE.md` until you say yes.

## The dashboard

It opens in your browser as soon as the squad starts.

- **Overview:** the loop of every part, what runs now, what comes next, cost by role and recent activity
- **Team:** a pixel office with every Claude Code job on your computer
- **Processes:** every agent with its model, time, tokens, cost and full report
- **Waiting:** what is in line, and what has to happen before it starts
- **Money:** cost by role, part and model
- **Improvements:** the improvement report

### Watch the team work

![The Team tab: every job is a room, every agent a character at a desk](docs/team.png)

Every Claude Code session with a message in the last hour gets a room, not only squad runs. A squad run leaves the office when it finishes. Each agent sits at a desk, and its screen lights up while it works. You see what each one is doing, who sent work back, and which job is waiting for you. Click the name of a squad run to open it.

The office is the engine of [pixel-agents](https://github.com/pixel-agents-hq/pixel-agents), used under its MIT license. It costs no tokens. (The picture shows sample jobs.)

### Alerts

You get a pop-up with its own sound when:

| | When |
|---|---|
| **The squad needs you** | a plan to approve, a question, or a permission request |
| **The squad failed** | 5 rounds without a pass, a blocked agent, an API error, or 15 minutes of silence |
| **The squad is finished** | every part passed and the full test suite is green |

Click the pop-up and Claude opens on the session that is waiting (in the Claude desktop app). The question itself is on the dashboard too, with an **Answer in Claude** button.

The dashboard reads the logs that Claude Code already keeps on your computer. It adds almost no tokens, it can only be opened from your own computer, and it sends nothing anywhere.

> Costs are estimates from public API list prices. With a Claude subscription, they are not what you are billed.

## Install

You need [Claude Code](https://code.claude.com), Git and Python 3.9 or newer. There is nothing else to install.

```bash
git clone https://github.com/RonGershtein/squadloop ~/.claude/skills/ron-team-squad
```

Keep the folder name `ron-team-squad`, because it is also the command. Then start a new Claude Code session.

## Use

```
/ron-team-squad                              the plan from this conversation
/ron-team-squad docs/plan.md                 a plan from a file
/ron-team-squad docs/plan.md coder=sonnet    a cheaper model for the coder
```

Start it yourself with `/ron-team-squad`, or ask Claude for the squad in plain words. Claude can also start it when a plan is ready, but nothing is built until you approve the plan. To make it start only when you type the command, add `disable-model-invocation: true` to the top block of `SKILL.md`.

### What it does to your repo

- It works on a branch, `squad/<feature>`, in the folder you are in, and commits there.
- It never pushes, merges or opens a pull request unless you ask.
- If you have uncommitted changes, it asks what to do with them and keeps its hands off those files.
- Its reports go to `.ron-team-squad/`, which stays out of Git. An interrupted run picks up where it stopped.

### What it costs

Each round starts at least three agents, so it uses far more tokens than a normal session. Building one or two small functions in test runs on Sonnet 5.5 came to roughly $2 to $6 at API prices. Most of the tokens in such a run are the same text re-read from the cache at a fraction of the price, so the dashboard counts them apart from new tokens. Use it for features, not for one-line fixes.

## Works better with

The squad uses these skills when they are installed. Without them it follows its own instructions.

| Skill | Used by |
|---|---|
| [superpowers](https://github.com/obra/superpowers) | coder, reviewer |
| `ponytail`, `clean-code-skill` | coder |
| GSD (`gsd-code-reviewer` agent) | tester |

`code-review` and `security-review` come with Claude Code. `security-review` compares your branch with its remote, so in a repo without one the security agent reads the changes itself.

## Platforms

| | Pop-up | Button that opens the waiting session |
|---|---|---|
| **Windows with WSL** | Windows notification | yes |
| **macOS** | dialog (a banner when the squad is finished) | yes |
| **Linux** | desktop notification, needs `notify-send` | with `notify-send` 0.8 or newer |

Every change is tested on Linux, macOS and Windows by [GitHub Actions](.github/workflows/test.yml): the server, the hook, the sounds and the alert scripts. The pop-ups themselves have been seen on Windows only, so please open an issue if one misbehaves on your system. On Windows without WSL, the `python3` command has to exist.

## Make it yours

```
SKILL.md                 the loop and its rules
roles/                   one short file per agent
scripts/squad.py         dashboard server, cost and alerts
scripts/dashboard.html   the dashboard page
scripts/office.js        the pixel office, built from office/
```

Model prices are a small table at the top of `scripts/squad.py`. Run the tests with:

```bash
python3 scripts/test_squad.py
python3 scripts/test_live.py
```

## License

[MIT](LICENSE). The pixel office and its artwork come from other projects: see [THIRD_PARTY.md](THIRD_PARTY.md).
