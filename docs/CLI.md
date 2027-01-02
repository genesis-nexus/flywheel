# The flywheel command

`flywheel` is the one entry point for an extracted archive. It sets up the workspace, starts the
consoles, and says what is configured, so nobody has to remember a path to a Python script.

| Platform | Command |
| --- | --- |
| macOS or Linux | `./flywheel` |
| Windows | `.\flywheel.cmd` |

Run it from the folder you extracted; it works from any directory once it is on your `PATH`.
`run.sh` and `run.cmd` still work: they hand over to `flywheel start`.

The command finds the interpreter itself. It asks every `python3`, `python3.x` and `python` on
`PATH` for its version and runs the newest one that is 3.12 or newer, so a machine whose `python3`
is an old build, a stub, or missing entirely still works as long as a newer Python is installed
under its own name. When nothing suitable is found, the message lists every interpreter it saw and
the version each reported. Set `FLYWHEEL_PYTHON` to choose an interpreter yourself.

## Commands

| Command | What it does |
| --- | --- |
| `setup` | Clones or checks out the repository, writes the Hermes worker, connects the model, pulls the Hermes image, connects draft pull requests and a work source, then starts the console. |
| `start` | Starts the local and central consoles in this folder. |
| `status` | Prints the worker, publishing, work sources, consoles and run counts. Changes nothing. |
| `doctor` | Checks this machine and this install, and prints one fix for each problem. Exits non-zero when something blocks a run. |
| `pause` | Stops new runs starting. Running runs, intake polling and the console keep going. |
| `resume` | Allows new runs again. |
| `install` | Puts the `flywheel` command on `PATH`, pointing at this install. |
| `upgrade` | Downloads the newest published release, checks its published checksum, and moves this install onto it. |
| `version` | Prints the installed version and where it lives. |

`setup` and `start` hand every option to the script that owns the step: `scripts/setup.py` and
`scripts/dev.py`. That keeps one implementation of each step, so `flywheel setup --help` and
`flywheel start --help` print the options that script actually accepts.

`flywheel setup` with no options at all asks for what a first run needs, then hands the answers to
`scripts/setup.py` exactly as typed:

| Question | Passed as | When left empty |
| --- | --- | --- |
| `Repository (owner/repository)` | `--repo` | asked again |
| `GitHub token` | `GITHUB_TOKEN` in the environment of `scripts/setup.py` | nothing is set, so setup.py reads `GITHUB_TOKEN` or asks |
| `Model connection [chatgpt/copilot/endpoint]` | `--model` | `chatgpt` |
| `Container engine [docker/podman]` | `--engine` | `docker`; only asked when both are installed |

The token is read without echoing it, and it is handed to the script in the environment rather
than on its command line, where other users on the machine can read it from the process list.
Questions go to stdout and
answers are read from stdin, so they can be piped in. Any option at all skips the questions and
goes straight to the script, and a token typed there as `--github-token` is the caller's choice.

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

## install and upgrade

`install` writes one small launcher, by default `~/.local/bin/flywheel`, that runs the install it
sits in. The code, the native binary and the workspace stay where they are, so nothing is copied.

```sh
./flywheel install                    # ~/.local/bin/flywheel
./flywheel install --dir /usr/local/bin --force
```

`upgrade` fetches the newest published release for this platform, checks the download against the
release's `.sha256` file before unpacking anything, unpacks beside the current install, moves
`.flywheel/` across, and repoints the launcher. The old folder is left in place; remove it yourself
once the new one works.

```sh
flywheel upgrade --check     # say what is published, change nothing
flywheel upgrade             # install it
```

Both need the release assets to exist. If the newest release has no archive for your platform, the
command says so instead of installing something else.

## Installing with one line

`scripts/install.sh` does the same job for a machine that has no Flywheel yet: it resolves the
newest release, downloads the archive and its checksum, verifies it, unpacks it into
`~/.local/share/flywheel`, and then runs `flywheel install`.

```sh
curl -fsSL https://raw.githubusercontent.com/genesis-nexus/flywheel/main/scripts/install.sh | sh
curl -fsSL ... | sh -s -- --version v0.2.0 --dir ~/opt/flywheel --dry-run
```

While the repository is private, add a token that can read it:
`curl -fsSL -H "Authorization: token $GITHUB_TOKEN" ... | sh`.

It needs `curl` or `wget` and Python 3.12. Windows installs from the `.zip` archive and runs
`flywheel.cmd` from the folder it extracted into.

## Behind a proxy or a TLS-inspecting network

Some company networks terminate TLS and re-sign it with their own root certificate. Every
outbound request Flywheel makes then fails to verify, and the message names the certificate
rather than the network. Give Flywheel the root certificate once:

```sh
./flywheel setup --ca-bundle /path/to/corp-root.pem --repo owner/repository --github-token "$GITHUB_TOKEN"
```

The same certificate is then used by everything the command starts: GitHub calls and intake in
Python, the model bridge in Node, and the image registry client. `--ca-bundle` sets the four
variables those clients read (`SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`,
`NODE_EXTRA_CA_CERTS`), so a separate export is not needed for that run.

For later runs, keep it without the flag:

```sh
export FLYWHEEL_CA_BUNDLE=/path/to/corp-root.pem
flywheel start
```

`flywheel start --ca-bundle PATH` works too. Setting `SSL_CERT_FILE` on its own is enough for the
Python and Node parts, which is what an operator who already has it exported will find.

To build the bundle on macOS from the system keychains:

```sh
security find-certificate -a -p /Library/Keychains/System.keychain > ~/corp-roots.pem
```

If the certificate cannot be obtained, `--no-publish` completes the rest of setup without draft
pull requests, and publishing can be connected later in the console once the certificate is
installed.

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
