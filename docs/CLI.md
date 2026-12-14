# The flywheel command

`flywheel` is the one entry point for an extracted archive. It sets up the workspace, starts the
consoles, and says what is configured, so nobody has to remember a path to a Python script.

| Platform | Command |
| --- | --- |
| macOS or Linux | `./flywheel` |
| Windows | `.\flywheel.cmd` |

Run it from the folder you extracted; it works from any directory once it is on your `PATH`.
`run.sh` and `run.cmd` still start the consoles directly.

## Commands

| Command | What it does |
| --- | --- |
| `setup` | Clones or checks out the repository, writes the Hermes worker, connects the model, pulls the Hermes image, connects draft pull requests and a work source, then starts the console. |
| `start` | Starts the local and central consoles in this folder. |
| `status` | Prints the worker, publishing, work sources, consoles and run counts. Changes nothing. |
| `doctor` | Checks this machine and this install, and prints one fix for each problem. Exits non-zero when something blocks a run. |
| `pause` | Stops new runs starting. Running runs, intake polling and the console keep going. |
| `resume` | Allows new runs again. |
| `version` | Prints the installed version and where it lives. |

`setup` and `start` hand every option to the script that owns the step: `scripts/setup.py` and
`scripts/dev.py`. That keeps one implementation of each step, so `flywheel setup --help` and
`flywheel start --help` print the options that script actually accepts.

```sh
./flywheel setup --repo owner/repository --github-token "$GITHUB_TOKEN"
./flywheel setup --checkout ~/code/widgets --model endpoint --endpoint-url http://127.0.0.1:11434/v1
./flywheel status
./flywheel doctor
./flywheel start
```

## status

`status` reads the workspace and the two console ports. It never changes anything, and it never
prints a token unless you ask for links:

```
flywheel 0.2.0 at /home/you/flywheel-0.2.0-linux-x64

Worker
  repository     genesis-nexus/flywheel
  revision       247b5057aa11
  model          chatgpt plan, model gpt-5.2
  engine         docker, image ghcr.io/genesis-nexus/flywheel-hermes:0.2.0

Publishing
  draft PRs      1 connection(s), base branch release/2

Consoles
  local          running at http://127.0.0.1:7401/
  central        running at http://127.0.0.1:7400/
```

`--links` adds the sign-in links the launcher prints at startup, with their tokens. `--json`
prints the same facts for a script.

## doctor

`doctor` is the first command to run when a setup stopped halfway. Each line is a check, and every
failed check carries the sentence that fixes it.

```
  ok    Python 3.12.3
  ok    docker is running
  fail  port 7401 is taken by something else
        fix: Stop what holds it, or start Flywheel on another port: flywheel start --local-port 7411
```

It exits `1` when something blocks a run, and `0` when the only remaining items are steps you have
not done yet, such as connecting a work source.

## pause and resume

`pause` writes `.flywheel/PAUSE`, the same switch the console and `FLYWHEEL_PAUSE=1` use. New runs
stop starting; running runs finish and intake keeps recording items. `resume` removes the file.
Sources paused individually in the console still need **Resume** there.

## Where things live

| What | Where |
| --- | --- |
| The install | the folder you extracted, or the folder you cloned |
| Workspace settings, worker and run history | `.flywheel/` inside that folder |
| Draft pull request connections | `~/.flywheel/publishers/` |
| Plan connections and account pool | `~/.flywheel-subscriptions/` |

Moving the install folder moves the workspace with it. Upgrading replaces the code, so keep the
`.flywheel/` folder when you move to a new archive.

## What the command deliberately does not do

- **It does not install or update itself.** It runs the archive it sits in, so the code and the
  native binary always belong to the same version.
- **It does not run in the background.** `start` keeps the terminal, like `run.sh`, and Ctrl+C
  stops the consoles.
- **It does not read tokens.** `status --links` builds the same links the launcher prints; nothing
  else prints a credential.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | The command finished, or `doctor` found nothing blocking. |
| 1 | The command stopped: `doctor` found a blocking problem, or a step named the fix. |
| 130 | Interrupted with Ctrl+C. |
