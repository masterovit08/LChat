<p align="center">
  <img src="lantern/art/io.github.masterovit08.Lantern.svg" width="104" alt="">
</p>

# Lantern

**Lantern is a native GNOME assistant for [Ollama](https://ollama.com/).** Chat with a local or remote model, attach files and explore a project with an agent. Review proposed edits, approve commands and follow their output in the built-in terminal. Lantern uses GTK 4 and libadwaita. Ollama runs separately.

| Start a chat | Read Markdown and highlighted code |
| --- | --- |
| [![Welcome screen with four starter prompts](docs/welcome.png)](docs/welcome.png) | [![A Python example in a streamed reply](docs/markdown.png)](docs/markdown.png) |
| **Choose agent tools** | **Follow a command in the terminal** |
| [![Workspace, tool permissions and approval settings](docs/tools.png)](docs/tools.png) | [![Agent reply beside the command and its output](docs/agent-terminal.png)](docs/agent-terminal.png) |

The screenshots show sample conversations in English.

## Switch the interface to English

Lantern starts in Russian. Press `Ctrl+,` to open [Settings](docs/palette.png). In the **first row**, select **English**, then click the colored button at the top right to apply the change.

You can switch between English and Russian at any time under **Settings → Appearance → Interface language**. The change takes effect immediately when you click **Apply** and is saved for future sessions. It leaves your messages, drafts, attachments and system prompt unchanged.

## Build and run

Upgrading from a build with an older application ID? See [Privacy and storage](#privacy-and-storage) before the first launch to keep your chats and settings.

### GNOME Builder

1. Open the project folder containing `meson.build` in GNOME Builder.
2. Select the Flatpak configuration `io.github.masterovit08.Lantern.json`. Install GNOME SDK 51 if prompted.
3. Click **Run** or press `Ctrl+F5`. The first build downloads the Markdown and syntax highlighting dependencies. Once built, Lantern can talk to a local Ollama model offline.

### Flatpak from the command line

With `flatpak-builder`, GNOME Platform 51 and GNOME SDK 51 installed, run these commands from the project root:

```sh
flatpak-builder --user --install --force-clean .flatpak io.github.masterovit08.Lantern.json
flatpak run io.github.masterovit08.Lantern
```

## Connect to Ollama

Start Ollama and make sure at least one model is available. Lantern checks the last server you used, starting with `http://127.0.0.1:11434`. It requests `/api/tags` and selects the first local model if you haven't chosen one yet. Use the model menu above the chat to switch models or refresh the list.

To connect to another server:

1. Click **Ollama** at the bottom of the sidebar or press `Ctrl+L`.
2. Enter an address such as `http://192.168.1.10:11434` or `https://example.org/ollama`.
3. Click **Test connection**, then choose a model to save the address.

Lantern supports HTTP, HTTPS and reverse proxy paths. It does not support passwords or API keys. Install and remove models on the Ollama server.

**Check the Cloud label.** Even when the server address is local, a cloud model may send your messages, attachments and tool results outside your network.

## Chat and settings

- **Replies:** Watch text stream in, stop generation, or switch chats while a reply is in progress. Edit your last message or regenerate the reply to replace the previous version.
- **Markdown:** Read headings, lists, tasks, quotes, links and tables. Fenced code blocks with a language tag get syntax highlighting, including single-line examples. Inline code stays monochrome. Copy a code block or the entire Markdown reply. Lantern displays HTML as text and does not fetch remote images.
- **Attachments:** Add up to four files per message. Each file can be UTF-8 text up to 256 KiB or a PNG, JPEG or WebP image up to 8 MiB. Images require a vision model.
- **History:** Search by title or right-click a chat to rename, export or delete it without switching conversations. Markdown exports include attachment names and omit file contents.
- **Appearance:** Choose a light, dark or system theme and one of nine accent colors, or use the system accent. Preview colors live, then click **Apply** to save. Closing Settings discards unapplied changes.
- **Interface scale:** In [Settings → Appearance](docs/palette.png), preview sizes from 90% to 150% and click **Apply** to save. Lantern starts at 110% of your desktop text scale. Choose 100% to match the desktop. Messages and the composer widen together as you expand the window, and taller windows show more lines of your draft before it scrolls.
- **Generation:** Temperature, context size and the system prompt apply to future requests across all chats.

### Thinking and reasoning

Click **Thinking** beside **Agent** in the message composer to enable or disable reasoning in ordinary chats and agent sessions. In narrow windows, look for the light bulb. No workspace or tool access is required. Lantern uses Ollama's default until you change the switch, then remembers your choice for each model on each server. Some models can only reduce reasoning to their lowest level.

Under [Settings → Reasoning](docs/palette.png), choose whether to show reasoning in chats and whether blocks start **Expanded** (the default) or **Collapsed**. Reasoning supports the same Markdown and highlighted code blocks as replies. Hiding reasoning leaves generation unchanged. The text stays in local history, so you can show it again later.

### Context usage

The [context meter](docs/context.png) below the composer controls shows the latest token counts reported by Ollama for the current chat, model and workspace. Hover over it to see the input and output separately. Each agent round replaces the previous reading. Typing a draft leaves the reading unchanged.

Lantern adds `prompt_eval_count` and `eval_count` from the same request. The bar uses the loaded model's `context_length` from `/api/ps` or the explicit context size sent with the request. If the limit is unknown, only the token count appears. The meter stays hidden until Ollama reports both counts.

## Agent mode

1. Choose a model that supports tools. The **Agent** button beside the paperclip becomes available when Ollama reports the `tools` capability through `/api/tags` or `/api/show`.
2. Open **Agent → Choose folder…** and select a workspace. You can reopen the [tools menu](docs/tools.png) and adjust permissions while Lantern checks access. Sending becomes available when the check finishes. Listing, reading, creating and editing are enabled by default. File deletion and Bash commands require separate opt-in.
3. Try a request such as “Read `notes.txt` and save a short summary in `summary.md`.”
4. Review the [proposed action](docs/agent.png) and click **Allow** or **Deny**. The model receives the result and may request another action. Press `Esc` to stop the request. Completed changes remain on disk.

### Following an agent session

The [session](docs/agent-session.png) shows short updates, collapsible reasoning, tool actions and questions in the order they happen. Tool names and results use the same text size as chat messages. The model decides when to share a plan, report a finding or ask a question. Models that send tool calls without accompanying text can use `report_progress` for a short update.

When the agent calls `ask_user`, it pauses. Choose a suggested answer, type your own in the question card and press `Enter`, or click **Skip**. The agent resumes in the same session. Answering a question never grants permission to run a command or change a file. Questions still wait for you when approvals are set to **Never**.

New sessions keep their order when you reopen the chat. Questions and replies are included in conversation history and Markdown exports. Older chats retain their grouped action logs.

If the model sends invalid arguments to an enabled tool, Lantern skips that call and tells the model how to correct it. The chat log shows the tool name and reason, such as `run_command — Error: tab_id must be a positive integer without quotes.` The error entry omits argument values. A corrected call goes through the usual checks and approvals. Lantern stops after three consecutive responses containing only invalid calls. Valid actions have no fixed count limit.

### All storage

Choose **Agent → All storage** and confirm the model and server shown in the warning. Enabled file tools can then access files across the computer with your user permissions. **This can expose personal files to the model.** Switching from a folder keeps your tool selection and resets approvals to **Every action**. Choose a folder again to limit file tools, or click **Disable agent**.

In this mode, file tools accept absolute paths and `~/` for your home directory. Relative paths and Bash commands start at `/`. Approval cards show the full path. All storage has its own conversation context and agent terminal tabs, separate from individual folders.

The Flatpak build uses its existing host process permission to run a fixed helper with `/usr/bin/python3` (Python 3.9 or later on the host). The helper opens the host filesystem root for one operation. It receives no model input. File tools work independently of the Bash toggle.

### Approvals

Open **Agent → Ask for approval** after choosing a workspace. The policy applies to the current workspace and model. Each new workspace starts with **Every action**. Creating an empty agent tab never needs approval. It returns only the tab number.

| Policy | When Lantern asks for approval |
| --- | --- |
| Every action | Before each file or terminal operation except creating an empty tab. This is the default. |
| File writes and deletions | Before creating, editing or deleting a file, sending `Ctrl+C` or running an unrecognized Bash command. Listing folders or agent tabs, reading files or agent output, and simple commands such as `ls`, `cat` and `pwd` run automatically. Compound commands and redirections require approval. |
| Bash commands only | Before running Bash, listing tabs, reading output or sending `Ctrl+C`. Enabled file tools run automatically. |
| Never | Enabled tools run immediately and send their results to the model. |

Changing the policy does not enable any tools. **Bash commands can perform file operations even when the corresponding file tools are disabled.**

### File access and edits

In folder mode, the approval card shows the workspace name and relative path, such as `Fieldnotes/summary.md`. Flatpak grants access to the original files through the document portal. Changes affect those files directly.

- Directory listings include hidden names such as `.venv/`, `.git/` and `.gitignore`. They return up to 200 names and flag incomplete results. The agent is instructed to check for existing project environments before creating one.
- Hidden files follow the same tool permissions and approval policy as other files. **Reading `.env` can send secrets to the model.** Keep **Every action** enabled to review each read. Listing a directory shares names only.
- File tools work with UTF-8 text files up to 64 KiB. They reject `..` path components and symbolic links in both modes. Folder mode also rejects absolute paths.
- **Create files** never overwrites an existing file. **Delete files** permanently removes one file per call.
- A single `edit_file` call can propose [several edits to one file](docs/edits.png). The preview marks removals with `−` and additions with `+`. For repeated text, the agent can select a particular occurrence or replace every match. Lantern checks each edit against the original text. If a match is missing, ambiguous or overlaps another edit, the file stays unchanged and the agent receives the failing edit number.

The model receives file contents on reads, names on directory listings, and operation results on writes. Lantern does not automatically replay raw tool results in later requests. Saved chats include operation names, file paths (absolute in **All storage**), tab numbers, statuses and model replies, which may quote file data.

### Workspace context

In agent mode, Lantern sends the current folder name and only the messages and attachments associated with that workspace in the current chat. Switch from folder A to folder B and the agent no longer receives A's history. Switch back to A to resume that conversation. All messages remain visible, with workspace names shown on agent requests.

Messages without a workspace are excluded from agent requests. **With agent mode off, ordinary chat uses the full conversation history.** Changing the folder in the terminal header affects manual commands only. Use **Agent** to change the agent's workspace or disable agent mode.

Switching models or opening another chat resets workspace access for new requests. If a background chat needs approval, return to that chat to review it. Select the workspace again after restarting Lantern.

## Terminal

**Permissions.** Both native and Flatpak builds run shell commands on your computer with your user permissions. Commands can access files outside the workspace, delete data and use the network. The Flatpak package grants Lantern access to `org.freedesktop.Flatpak` to launch host processes through `flatpak-spawn --host`. This is a powerful permission. Agent commands still require **Agent → Bash commands**, and **Every action** is the default approval policy.

Lantern resolves a folder selected through the document portal to its original host path before starting the shell. This lets scripts such as `.venv/bin/pip` find the absolute interpreter path recorded when the environment was created. Hover over the folder name to check the path. Each command starts with a minimal environment, so use `.venv/bin/python -m pip --version` to check a project's Python.

Manual and agent commands can run `rustc`, `cargo` and other tools installed in `~/.cargo/bin` without sourcing shell profiles. Lantern respects absolute `CARGO_HOME` and `RUSTUP_HOME` paths supplied to the app. In **File writes and deletions** mode, automatically approved read-only commands still search only `/usr/bin` and `/bin`.

### Manual tabs

Click the terminal icon beside **Thinking** or press `` Ctrl+` `` to open the [terminal panel](docs/terminal.png). It appears on the right, or over the chat in narrow windows. Drag the left edge to resize it. Lantern remembers the width. Double-click the edge to restore automatic sizing.

Click **+** for another tab in the current folder. Right-click **+** to choose a shell for just that tab. Lantern lists Bash, Zsh, fish, sh and dash when installed in their standard system locations. Change **Settings → Terminal → Default shell** to use a different shell for new manual tabs. Existing tabs keep their shell, and agent tabs always use Bash.

Click the folder name to choose a different directory. Each tab keeps its own output, draft and command history.

If there isn't room for both sidebars, chat history slides out of the way until you close the terminal. History you hid with `F9` stays hidden.

The `$` prompt appears when the tab is ready for a command. It disappears while a command runs and returns when the process exits or stops. You can use another idle tab in the meantime.

Click inside a tab, type a command and press `Enter`. Use `↑` and `↓` to browse history. Manual commands work without a model. Lantern never forwards manual input or output through its terminal tools, even if you type in an idle agent tab.

### Agent tabs

Try “Watch the logs for changes. In another tab, count the lines in each log. Then return to the watcher and press Ctrl+C.” Review the [command, host path and tab number](docs/command.png) and click **Run** if prompted. The [terminal opens automatically](docs/agent-terminal.png) when a command starts. If the panel is already visible, you stay on the tab you're viewing. You can switch tabs even while approval is pending without redirecting the command.

- The agent gets a `tab_id` by calling `terminal_tab` with `action: "new"` to create an empty tab or `action: "list"` to find an available one.
- Every `run_command` must specify a `tab_id`. A missing, closed or busy target prevents execution. After one second the model gets the output so far and `running: true` if the command is still running. The agent can use a different ID for concurrent work.
- `read` retrieves the latest agent command's output and status for a specific `tab_id`, optionally waiting up to 30 seconds. Access is scoped to the same chat, server, model and workspace. Closing the tab removes that access.
- `send_keys` with `tab_id` and `keys: "Ctrl+C"` sends `SIGINT` to the agent command's process group. The process can clean up or ignore the interrupt. The result reports whether it is still running. This shortcut cannot target manual commands.

Hiding the panel keeps processes running. Use **Stop** in the tab to end one process. Closing a busy tab asks for confirmation. Stopping generation cancels processes started by that request. Quitting Lantern stops all its running commands.

Each command starts a fresh, noninteractive shell without user startup files. Use `cd src && ls` to change folders within a command. Interactive input and full-screen programs are unsupported. Each run is limited to 8 KiB of command text and 64 KiB of combined output. Manual commands have a 120-second timeout. Agent commands have no fixed time limit. Stopping a process leaves completed changes in place.

## Privacy and storage

Lantern keeps separate histories for each server address. The selected server receives the system prompt, conversation and attachments in the current context. Use servers you trust and HTTPS for remote connections.

Chats and settings are stored locally in SQLite without additional encryption:

- **Flatpak:** `~/.var/app/io.github.masterovit08.Lantern/data/io.github.masterovit08.Lantern/lantern.db`
- **Native:** `$XDG_DATA_HOME/io.github.masterovit08.Lantern/lantern.db`, usually `~/.local/share/io.github.masterovit08.Lantern/lantern.db`

Changing the application ID gives Lantern a separate data directory. To bring over chats and settings from an earlier build, close both apps and copy the previous database to the corresponding path above, naming the copy `lantern.db`. Keep the original as a backup. If the destination already contains a database, do not overwrite it. The two copies will have independent histories.

## Keyboard shortcuts

| Action | Shortcut |
| --- | --- |
| Send / insert a new line | `Enter` / `Shift+Enter` |
| Stop generation or cancel an edit | `Esc` |
| New chat / search chats | `Ctrl+N` / `Ctrl+F` |
| Choose a server / open Settings | `Ctrl+L` / `Ctrl+,` |
| Toggle chat history | `F9` |
| Toggle the terminal | `` Ctrl+` `` |

## Native development

Install Python 3, PyGObject, GTK 4 and libadwaita through your distribution. Lantern has been tested with GTK 4.24 and libadwaita 1.10.

```sh
python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m lantern.app
```

Tests use a local HTTP server bound to the loopback interface and do not require Ollama. The second command also runs the GTK tests, which use a temporary database and require a graphical session.

```sh
.venv/bin/python -m unittest discover -s tests
LANTERN_TEST_UI=1 .venv/bin/python -m unittest discover -s tests
```
