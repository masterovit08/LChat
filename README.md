<h1 align="center">
  <img src="lantern/art/io.github.masterovit08.Lantern.svg" width="88" alt=""><br>
  Lantern
</h1>

<p align="center">
  A native <strong>GNOME</strong> client for <a href="https://ollama.com/">Ollama</a>.<br>
  Chat with a model, review its edits and follow commands in a live terminal.
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#try-agent-mode">Agent mode</a> ·
  <a href="docs/guide.md">User guide</a> ·
  <a href="docs/guide.md#native-development">Development</a> ·
  <a href="LICENSE">GPLv3</a>
</p>

<p align="center">
  <a href="docs/screenshots/welcome.png"><img src="docs/screenshots/welcome.png" width="49%" alt="Lantern in dark mode with recent chats and four starter prompts"></a>
  <a href="docs/screenshots/agent-terminal.png"><img src="docs/screenshots/agent-terminal.png" width="49%" alt="An expanded action shows the Zsh command beside its live terminal output"></a>
</p>

<details>
<summary><strong>More screenshots</strong> · Chat, agent tools and settings</summary>

| Markdown and code | Thinking and context | Appearance |
|:---:|:---:|:---:|
| [![Python reply with syntax highlighting](docs/screenshots/markdown.png)](docs/screenshots/markdown.png) | [![Expanded reasoning and context meter](docs/screenshots/thinking.png)](docs/screenshots/thinking.png) | [![Theme, accent color and scale](docs/screenshots/settings.png)](docs/screenshots/settings.png) |
| **Workspace tools** | **Agent question** | **File creation** |
| [![Agent permissions for a folder](docs/screenshots/tools.png)](docs/screenshots/tools.png) | [![The agent asks whether to include names](docs/screenshots/agent-question.png)](docs/screenshots/agent-question.png) | [![Review a proposed Markdown file](docs/screenshots/file-approval.png)](docs/screenshots/file-approval.png) |
| **Edit preview** | **Command approval** | **Shell selection** |
| [![Two edits to the field guide](docs/screenshots/edit-preview.png)](docs/screenshots/edit-preview.png) | [![Review a Bash command before it runs](docs/screenshots/bash-approval.png)](docs/screenshots/bash-approval.png) | [![Choose a shell for a new tab](docs/screenshots/shells.png)](docs/screenshots/shells.png) |

Captured in Lantern with a sample workspace and simulated Ollama responses. Click any screenshot to view it at full size.

</details>

## Quick start

1. **Start [Ollama](https://ollama.com/download)** with at least one model. For example, run `ollama pull qwen3:8b` on the server. You can also use an existing remote server.
2. **Open this project in GNOME Builder.** Select [the Flatpak manifest](io.github.masterovit08.Lantern.json), install GNOME SDK 51 if prompted and press `Ctrl+F5`.
3. **Choose a model** above the chat. Lantern connects to `http://127.0.0.1:11434` by default. Press `Ctrl+L` to change servers.

**Switch to English:** Lantern starts in Russian. Press `Ctrl+,` to open Settings. Choose **English** in the first row and click **Применить** (Apply).

<details>
<summary><strong>Build and run from the command line</strong></summary>

With `flatpak-builder`, GNOME Platform 51 and GNOME SDK 51 installed, run from the project root:

```sh
flatpak-builder --user --install --force-clean .flatpak io.github.masterovit08.Lantern.json
flatpak run io.github.masterovit08.Lantern
```

The first build downloads dependencies. Once built, Lantern can work offline with a local model.

</details>

## Everyday use

| Feature | What you can do |
|---|---|
| [Chat](docs/screenshots/markdown.png) | Drop or paste files and images with previews, share images with a vision model, copy code and export chats as Markdown. |
| [Thinking](docs/screenshots/thinking.png) | Toggle reasoning per model and see the token counts Ollama reports. |
| [Agent actions](docs/screenshots/agent-terminal.png) | Expand an action in chat to see one detail, such as the exact command, file size or number of replacements. |
| [Terminal](docs/screenshots/shells.png) | Press `` Ctrl+` `` to open the panel. Manual and agent tabs load your shell configuration. Right-click **+** to choose a shell for a new tab. |
| [Appearance](docs/screenshots/settings.png) | Choose a theme, accent color and interface scale from 90% to 150%. |

## Try agent mode

Choose a model that supports tools, then open **[Agent → Choose folder…](docs/screenshots/tools.png)** and select a folder containing `notes.txt`. Try:

> Read `notes.txt` and save a summary in `summary.md` using three bullet points. Ask me before including any names.

Review the [proposed file](docs/screenshots/file-approval.png) and choose **Allow** or **Deny**. The agent can [ask questions](docs/screenshots/agent-question.png) as it works. Press `Esc` to stop. Completed edits stay on disk.

> [!IMPORTANT]
> Lantern asks for approval by default. **Terminal commands** and **Delete files** start disabled. The model can receive file contents. Commands run with your user permissions, even in Flatpak, and can access files outside the selected folder.
>
> The agent can read its own command output without further approval. Lantern saves command text in local chat history, even if you deny the command. [Review permissions](docs/guide.md#approvals).

[Keyboard shortcuts](docs/guide.md#keyboard-shortcuts) · [Privacy and migrating chats](docs/guide.md#privacy-and-storage) · [Connection settings](docs/guide.md#connect-to-ollama)
