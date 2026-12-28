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
  <a href="docs/welcome.png"><img src="docs/welcome.png" width="49%" alt="Lantern welcome screen with four starter prompts"></a>
  <a href="docs/agent-terminal.png"><img src="docs/agent-terminal.png" width="49%" alt="An agent comparing observation logs in two terminal tabs"></a>
</p>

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
| [Chat](docs/markdown.png) | Attach text files, share images with a vision model, copy code and export chats as Markdown. |
| [Thinking](docs/context.png) | Toggle reasoning per model and see the token counts Ollama reports. |
| [Terminal](docs/terminal.png) | Press `` Ctrl+` `` to open the panel. Drag its edge to resize it or right-click **+** to pick a shell. |
| [Appearance](docs/palette.png) | Choose a theme, accent color and interface scale from 90% to 150%. |

## Try agent mode

Choose a model that supports tools, then open **[Agent → Choose folder…](docs/tools.png)** and select a folder containing `notes.txt`. Try:

> Read `notes.txt` and save a summary in `summary.md` using three bullet points. Ask me before including any names.

Review the [proposed file](docs/agent.png) and choose **Allow** or **Deny**. The agent can [ask questions](docs/agent-session.png) as it works. Press `Esc` to stop. Completed edits stay on disk.

> [!IMPORTANT]
> Lantern asks for approval by default. **Bash commands** and **Delete files** start disabled. Bash runs with your user permissions, even in Flatpak, and can access files outside the selected folder. The model can receive file contents and command output. [Review permissions](docs/guide.md#approvals).

[Keyboard shortcuts](docs/guide.md#keyboard-shortcuts) · [Privacy and migrating chats](docs/guide.md#privacy-and-storage) · [Connection settings](docs/guide.md#connect-to-ollama)
