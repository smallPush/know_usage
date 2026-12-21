# Token Pulse

Local, visual, dependency-free dashboard for monitoring **Codex**, **Agy / Antigravity**, **Claude Code**, and **OpenCode** token usage.
It also shows your **GitHub Copilot** account quota.

## Requirements

- Python 3.10 or later. There are no dependencies to install.
- Local session logs or databases for the tools you use (`~/.codex/sessions`, `~/.gemini` / `~/.agy`, `~/.claude`, `~/.local/share/opencode`).
- To retrieve the current Agy quota, an installed and authenticated `agy` command.
- To retrieve the current GitHub Copilot quota, an installed and authenticated `copilot` command.

```bash
./token_usage.py
./token_usage.py --days 7
./token_usage.py --all
./token_usage.py --json > usage.json
./token_usage.py projects
./token_usage.py projects --json
```

## Web Dashboard

Launch the visual dashboard and open it at `http://127.0.0.1:8765`:

```bash
./web_dashboard.py
```

The dashboard recreates the dark Token Pulse interface with daily usage, tool and model breakdowns, available quotas, and cache efficiency. Use **Refresh** to rescan local history and retrieve the latest quotas without reloading the page. Changing the visible period also refreshes the data.

```bash
./web_dashboard.py --no-open          # Do not open the browser automatically
./web_dashboard.py --host 0.0.0.0     # Make it available on the local network
./web_dashboard.py --port 9000        # Use a different port
```

The server binds to `127.0.0.1` by default. Only expose it on a trusted network because the dashboard contains local usage metadata.

It displays the available quota and its next reset, as well as input, output, cache, and reasoning totals; comparison with the previous period; daily trends; peak usage; sessions; models; and usage by tool. Colors are enabled when running in a terminal.

## OpenCode Command

This repository includes OpenCode project-level commands under `.opencode/commands/`, which OpenCode discovers automatically when launched from this repository.

Quit and restart OpenCode after cloning the repository or adding a command, then run:

```text
/usage
/projects
```

- `/usage` runs `./token_usage.py --days 1 --no-color` and displays the current usage report and available quotas in the conversation.
- `/projects` runs `./token_usage.py projects --no-color` and displays all local projects visible across Codex, Agy, Claude, and OpenCode.

OpenCode does not currently support adding custom persistent blocks to its sidebar.

To add a command to another project, copy `.opencode/commands/usage.md` (and/or `projects.md`) into that project's `.opencode/commands/` directory and adjust the script path in the command if `token_usage.py` is stored elsewhere.

## Data Sources

- **Codex:** reads `~/.codex/sessions/**/*.jsonl`. It calculates increments from cumulative counters to avoid counting tokens twice and retrieves the current quota through the local Codex app server, falling back to the latest recorded snapshot if that request fails. Quota percentages and bars show usage; the available percentage is secondary.
- **Agy:** retrieves its weekly and five-hour quotas with `agy -p /usage`, and searches for `UsageMetadata` in its JSON, JSONL, and log files under `~/.gemini/antigravity-cli` and Antigravity. Add an export with `--agy-path PATH`.
- **Claude:** reads session transcripts under `~/.claude` and `~/.config/claude` (such as `~/.claude/projects/**/*.jsonl`), normalizing uncached input, cache creation, cache read, and output tokens and deduplicating streaming message updates. Add additional paths with `--claude-path PATH`.
- **OpenCode:** reads message usage from the local SQLite database (`~/.local/share/opencode/opencode.db`) as well as flat-file message logs (`~/.local/share/opencode/storage/message/**/*.json`). Add additional paths with `--opencode-path PATH`.
- **GitHub Copilot:** retrieves your account quota through the Copilot CLI. Usage-based plans show AI credits. Legacy plans show their request allowance. Credits spent per token depend on the model.

Agy/Antigravity does not always store historical counters in a readable local format. In that case, the dashboard reports them as "not exposed"; it does not estimate tokens from character counts because that would be inaccurate.

History is processed locally, and the script does not read message contents. Live quota checks use the installed clients and may contact their services. Use `--no-live-quota` to skip these checks.

## Credentials

This repository does not use a `.env` file, API keys, or project-specific secrets. Credentials are managed by the official clients:

```bash
# Sign in with the client you use before running the dashboard.
codex login
agy login
copilot login
```

Do not commit session directories, tokens, or exports containing sensitive data. To inspect local history without invoking Agy:

```bash
./token_usage.py --no-live-quota
```

The remote is already configured over SSH as `git@github.com:smallPush/know_usage.git`. Configure an SSH key in GitHub once:

```bash
ssh-keygen -t ed25519 -C "your-email@example.com"
ssh-add ~/.ssh/id_ed25519
```

Add the contents of `~/.ssh/id_ed25519.pub` in GitHub under **Settings > SSH and GPG keys > New SSH key**. Verify access and publish the changes:

```bash
ssh -T git@github.com
git status
git add README.md token_usage.py test_token_usage.py
git commit -m "Add Codex and Agy quotas"
git push origin main
```

If the current branch is not `main`, replace the last command with `git push origin "$(git branch --show-current)"`.

## Options

```text
--days N              Visible period (30 days by default)
--all                 All available history
--json                Structured export
--no-color            Output without ANSI colors
--codex-path DIR      Alternative Codex sessions directory
--agy-path PATH       Additional Agy file or directory (repeatable)
--claude-path PATH    Additional Claude file or directory (repeatable)
--opencode-path PATH  Additional OpenCode database or JSON path (repeatable)
--no-live-quota       Skip live quota checks and use available local snapshots
```

### Commands

```text
projects              List all projects/workspaces visible across local AI tools
  --source SOURCE     Filter by source: codex, agy, claude, opencode (repeatable)
  --json              Structured JSON export
  --no-color          Output without ANSI colors
  --codex-path DIR    Alternative Codex sessions directory
  --agy-path PATH     Additional Agy DB/JSON/JSONL path (repeatable)
  --claude-path PATH  Additional Claude JSON/JSONL path (repeatable)
  --opencode-path PATH Additional OpenCode database or JSON path (repeatable)
```

## License

Token Pulse is open source software licensed under the [MIT License](LICENSE).
