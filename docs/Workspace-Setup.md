# Set up Hermes and work intake

## Set up from one command

`python3 scripts/setup.py --repo owner/repository --github-token "$GITHUB_TOKEN"` does every step on this page: it pins the checkout commit, connects a ChatGPT plan or a model server, downloads the Hermes image, creates the model network, connects GitHub draft publishing, and enables a GitHub work source for issues labelled `flywheel-ready`. It prints the console links when the console is up. If a step cannot finish it stops with one sentence naming the fix, and running it again skips the steps that are done.

| Option | What it does |
| --- | --- |
| `--repo owner/repository` | Clones the repository into `~/flywheel-projects` and pins the clone. `--checkout PATH` uses a folder you already cloned instead. |
| `--check` | Lists the steps and the values it would use, and changes nothing. |
| `--model chatgpt --account NAME` | Connects a ChatGPT plan through a printed sign-in link. `NAME` is a short account label. |
| `--model copilot` | Connects a GitHub Copilot seat. If the token cannot sign in to Copilot, the script prints a GitHub device code and waits for the approval. |
| `--copilot-model NAME` | Pins the Copilot model, matched without regard to case. Omit it to use whatever Copilot picks with no model argument. |
| `--list-models` | Prints the models this Copilot account offers, as Copilot reports them, then stops. |
| `--model endpoint --endpoint-url URL --api-key KEY` | Uses an OpenAI-compatible model server you run yourself. |
| `--no-publish` | Configures the Hermes worker only, with no GitHub publishing or intake. |
| `--configure-only` | Writes the settings and stops instead of starting the console. |
| `--label NAME`, `--reviewer USER` | The issue label that starts a run, and the reviewer who decides it. Default `flywheel-ready` and `reviewer`. |

The sections below describe the same steps in the console, for a workspace you set up by hand or want to change later.

Start Flywheel with `./flywheel start` on macOS or Linux, or `.\flywheel.cmd start` on Windows (`run.sh` and `run.cmd` still work). Open the **Local developer** sign-in link printed by the launcher and choose **Setup**.

Choose **Hermes** to let Flywheel work on a local project. Choose **Work intake** to bring in issues from GitHub or stories from Jira. You can set up either one first. The screenshots use an example project named `acme/storefront`.

![Workspace setup with the Set up Hermes and Set up intake buttons](images/setup/01-setup.png)

## Set up Hermes

1. **Choose your project and model.** Open **Set up Hermes** and choose **Browse folders**. Select a local Git project that has at least one commit. Check the repository name beneath the folder. Flywheel selects your model connection when exactly one subscription is connected. Otherwise, pick one under **AI model** and follow the instructions shown. Choose **Custom model endpoint** if you use your own model server.

   ![Hermes settings with the storefront folder selected, its detected repository and commit, and a connected AI model](images/setup/02-hermes.png)

2. **Save and restart.** Start Docker or Podman, then choose **Save Hermes settings**. The first save can take a few minutes while Flywheel prepares the container. Wait for **Hermes settings saved**. After active runs finish, stop Flywheel and start it again with the same command and flags. If you also want draft pull requests, you can set up publishing before this restart.

   ![Hermes settings saved with the instruction to restart Flywheel](images/setup/03-hermes-saved.png)

## Bring in GitHub issues

1. Open **Setup → Set up intake**. On first use, Flywheel opens **Add connection**. If you already have connections, select **Add connection** to add another account. Choose **GitHub** and use **one** of the following methods.

   **Personal access token.** Paste a token with access to the repositories you want to watch. For issues, grant read access to **Metadata** and **Issues**. Choose **Save connection**. [Create a GitHub token](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens#creating-a-fine-grained-personal-access-token)

   ![GitHub connection with Personal access token selected and the token masked](images/setup/04-github-token.png)

   **GitHub App.** Install your App on the repositories you want to use. Under **Connect with**, select **GitHub App**, enter its numeric **App ID**, and choose its downloaded private key file. Grant the App read access to **Issues** for issue intake. Choose **Save connection**. [Generate the App’s private key](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/managing-private-keys-for-github-apps#generating-private-keys)

   ![GitHub App connection with the App ID and private key file selected](images/setup/05-github-app.png)

2. **Pick a repository and preview the work.** Flywheel loads the repositories available to the token or installed App. Choose **GitHub issues** and select a **Repository to watch**. If there is only one repository, Flywheel selects it for you. The same repository becomes the destination for the workflow. Leave **Issue label** blank for all open issues, or enter a label such as `ready`. Choose **Preview** to see how many existing issues match, then **Enable source**.

   ![GitHub issues source with a repository selected from the list, a ready label, and one matching issue in the preview](images/setup/06-github-source.png)

   The default **Delivery review** workflow prepares a proposal. To turn a labeled issue into a reviewed code change, set up Hermes and draft pull request publishing, then select **GitHub issue to draft PR**. That choice uses the worker’s repository and starts matching work automatically. Flywheel selects **My local runner** for your personal model subscription. You can check it under **Advanced settings → Where work runs**.

## Bring in Jira stories

1. **Connect your Jira site.** Open **Setup → Set up intake**. Choose **Add connection** if you already have an account connected. Select **Jira Cloud** and enter the site URL, Atlassian account email, project key and API token. In a ticket named `WEB-12`, the project key is `WEB`. You can enter several keys separated by commas. If you use a scoped API token, also enter your **Cloud ID**. Choose **Save connection**. [Create an Atlassian token](https://support.atlassian.com/atlassian-account/docs/manage-api-tokens-for-your-atlassian-account/) · [Find your Cloud ID](https://support.atlassian.com/jira/kb/retrieve-my-atlassian-sites-cloud-id/)

   ![Jira Cloud connection showing the site, account email, WEB project key and API token field](images/setup/07-jira.png)

2. **Choose when a story is ready.** Select **Jira stories** and enter the status name exactly as it appears in Jira, such as `Ready for development`. Choose the **Repository destination** from your connected GitHub repositories or enter it yourself. Flywheel already filters for stories in the connected projects. Choose **Preview**, inspect the matches, then choose **Enable source**.

   ![Jira source with Ready for development, a repository destination and a successful preview](images/setup/08-jira-source.png)

## Check your intake

Under **Work intake → Sources → Connected sources**, look for **Enabled** beside your repository. **Pull now** checks immediately. By default, Flywheel checks every 15 minutes. The first check records existing matches. You can review those individually for backfill. With the standard GitHub issues and Jira stories settings, later matches go to the **Intake inbox** for review.

![Enabled GitHub issues source with its workflow, reviewer, next check and Pull now button](images/setup/09-enabled.png)

- **Use another reviewer.** Edit the provider connection, open **Name and reviewer access**, select the person, and save. When setting up the source, choose them under **Advanced settings → Reviewer**.
- **Refresh the GitHub list.** After changing access in GitHub, open **Sources → Provider connections → Edit** and save the connection again. Leave the token or key blank to keep the saved credential. An older connection with a manual repository list keeps that restriction until you select **Use all repositories this credential can access**.
- **Change the schedule or destination.** Open **Advanced settings** while configuring a source. For GitHub issues you can override the destination there. For Jira you can also edit the search filter. The preview shows the work and audience before you enable the source.

## Let reviewers publish draft pull requests

After saving Hermes, choose **Set up draft pull requests**. You can also reopen it from **Setup → Set up Hermes**. Select a saved GitHub connection that includes the project, or choose **Connect a GitHub account**. For publishing, grant read and write access to **Contents** and **Pull requests** on that repository. Choose **Verify and save**, then restart Flywheel. The assigned reviewer can publish an approved change from a new coding run.

![GitHub publishing using a saved connection for the storefront repository and the Verify and save button](images/setup/10-publishing.png)

Flywheel saves the verified publishing credential separately. If you replace your intake token or App key, select the updated connection and verify publishing again.

## Follow your first run

1. Open **Runs** and select the workflow name. For work started through GitHub or Jira, you can also open its card on the **Work intake** board.
2. Read **Agent activity** from top to bottom. Each group identifies the workflow step, agent and attempt. If the workflow uses several agent steps, use **Show activity for** to follow one of them.
3. Look at the tool name, call number and result together. In the example below, the first `read_file` call failed, the second succeeded, and Hermes started `patch`. Both file reads belong to the same workflow attempt.

![Example Hermes run showing a failed read_file call, a successful second read_file call and the start of patch](images/agent-activity.png)

Scroll up to read at your own pace. **Load earlier activity** reveals older tool events in a long run. **Jump to latest** resumes following new entries. You can reopen the run after it finishes to review the same log.
