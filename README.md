# Worktree Hooks

A [herdr](https://herdr.dev) plugin that runs your own commands when a herdr worktree is
created or removed. Copy `.env` files, install deps, bootstrap services, tear down
containers — whatever a fresh checkout needs before it is useful.

herdr's built-in worktree support (`herdr worktree create/open/remove`) has no hook system:
it creates the checkout and opens the workspace, and that is it. A new worktree therefore
starts without any untracked file you rely on — `.env`, local settings, an installed
virtualenv. This plugin fills that gap without replacing herdr's native worktree flow.

No runtime dependencies: Python 3.11+ standard library only, no build step.

## Install

```bash
herdr plugin install <owner>/herdr-worktree-hooks
```

Local development:

```bash
git clone <repo> && herdr plugin link "$PWD/herdr-worktree-hooks"
```

## Configure

```bash
config_dir=$(herdr plugin config-dir worktree-hooks)
mkdir -p "$config_dir"
${EDITOR:-vi} "$config_dir/config.toml"
```

```toml
[repo."my-service"]
created = [
  "cp {repo_root}/.env .env",
  "uv sync --locked --all-extras",
]
removed = [
  "docker rm -f devdb-{branch_slug} 2>/dev/null || true",
]
```

Lookup order per repo: `[repo."<absolute path>"]`, then `[repo."<repo name>"]`, then
`[default]`. The first match wins outright — sections do not merge. The config is read on
every hook, so edits take effect immediately; no reinstall or reload.

See [`config.example.toml`](config.example.toml) for the annotated version.

### Tokens

Each command string is expanded and then run through `bash -c`, so pipes, `&&`, and
quoting work as usual. The same values are exported as environment variables.

| Token | Env var | Value |
| --- | --- | --- |
| `{worktree_path}` | `$WT_WORKTREE_PATH` | the checkout that was created/removed |
| `{branch}` | `$WT_BRANCH` | `fix/VB-123-thing` |
| `{branch_slug}` | `$WT_BRANCH_SLUG` | `fix-VB-123-thing`, safe for container/volume names |
| `{repo_root}` | `$WT_REPO_ROOT` | the main checkout |
| `{repo_name}` | `$WT_REPO_NAME` | directory name of the main checkout |
| `{workspace_id}` | `$WT_WORKSPACE_ID` | herdr workspace of the worktree |

## Behaviour

**`created`** runs in a split pane inside the new worktree's workspace, with cwd set to the
checkout. You see each command echoed and its output live, which matters when a dependency
install takes a minute. The pane closes itself on success; on failure it stays open with the
error on screen until you press Enter. Focus never leaves the pane you were working in.

Set `silent = true` in a repo section to run `created` inline instead — better for hooks
that finish instantly, where a pane is just flicker. Output then goes to the plugin log.

**`removed`** always runs inline, because the checkout and its workspace are gone by the time
the event fires. cwd is the main repo, and `{worktree_path}` points at a directory that no
longer exists — use it for external cleanup keyed by branch, not for touching the checkout.

Both hooks are also invocable by hand: right-click a workspace and pick
**Worktree: run setup commands** (or `herdr plugin action invoke run-setup --plugin
worktree-hooks`) to re-run `created` against the current worktree after editing config.

Hooks fire on herdr's own worktree operations — the sidebar actions and `herdr worktree
create/remove`. A plain `git worktree add` in a shell emits no herdr event and runs nothing.

## Debugging

```bash
herdr plugin log list --plugin worktree-hooks --limit 5
```

Every hook invocation is recorded there with its exit code, stdout, and stderr.

herdr launches plugin commands with a minimal `PATH`. The plugin prepends `~/.local/bin`,
`/opt/homebrew/bin`, `/usr/local/bin`, `/usr/bin`, and `/bin` so tools like `uv` resolve; if
a command still is not found, use an absolute path.

## Requirements

- herdr >= 0.7.0
- Python 3.11+ (`tomllib`)
- bash
- Linux or macOS

## License

MIT
