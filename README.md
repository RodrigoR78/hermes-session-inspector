# Session Inspector for Hermes

One docked pane with everything about the chat in front of you, for Hermes Desktop and the Webapp.

![The Session Inspector pane in a dark and a light theme, with sample data](docs/pane.png)

| Card | Shows |
| --- | --- |
| **Environment** | host, folder, agent, model |
| **Context** | how full the window is, by category, with **reasoning, tool results and tool calls shown apart**; a marker where auto-compact starts, the tokens left until then, and a Compact button |
| **Session stats** | turns, steps, output speed, average time to first token, model time, tool time |
| **Token usage** | cache hit rate, uncached input, cache read, cache write, output |

Cards collapse and remember it. Colours come from your Hermes theme.

## Install

```bash
hermes plugins install RodrigoR78/hermes-session-inspector --enable
hermes gateway restart
```

Then turn on **Session Inspector** under **Capabilities → Plugins**. The pane docks on the right; drag it where you like.

It needs Hermes 1.1.0 or newer. There is no build step and there are no dependencies.

Tested on Hermes 1.1.0 in the Webapp on Ubuntu. In Hermes Desktop on Windows 11, with a local Hermes 1.1.0, its counters matched Hermes' own records. Not yet tested on macOS, or with Desktop connected to a remote Hermes. Reports are welcome.

To remove it: `hermes plugins remove session-inspector`, then delete `plugin-data/session-inspector` in your Hermes home.

## How the numbers are made

- **Total context** is Hermes' own figure. A `~` means Hermes is estimating it.
- **Categories are estimates**, scaled to add up to that total. Hermes reports the conversation as one figure; the plugin splits it by counting the characters of each kind in the latest model request. After a compaction it shows one "Conversation" row until the next request.
- **Auto-compact** repeats Hermes' own arithmetic on your `compression` settings, including the rule that windows under 512k compact at 75% or later. Model-specific adjustments inside Hermes can move the real point.
- **Output speed** leaves out the wait for the first token.
- **Tool time** is wall-clock: tools running side by side count once.
- **Background work** Hermes does under the same chat, such as reviews and side questions, is left out.
- **Token totals** use Hermes' stored usage, so they cover chats from before the install. Timing starts with the plugin, and the card says how many steps it covers.

## Privacy

- It sees each model request and tool result in memory, only to count characters. **It never stores text**; a test checks that.
- It writes one SQLite file, `plugin-data/session-inspector/stats.db` in your Hermes home: session and turn ids, counts, durations. It keeps the latest 1,000 sessions, and deleting a chat deletes its row.
- It reads the `compression` section of your Hermes settings through the app's settings call.
- No network calls, telemetry, credentials or shell commands.
- It only observes. The one thing it can change is the chat you press **Compact** on, after a confirmation.

## Help

Found a wrong number or a broken card? [Open an issue](https://github.com/RodrigoR78/hermes-session-inspector/issues) with your Hermes version, Desktop or Webapp, and what the pane shows. Please check screenshots for private details first.

## Similar plugins

Several good plugins cover parts of this. If you want just one part, try them:
[Context Insight](https://github.com/beeeeeeef/hermes-context-insight),
[Context Bar](https://github.com/tone-leh/hermes-context-bar),
[Perf HUD](https://github.com/g3org3yo/hermes-perf-hud),
[hermes-context](https://github.com/Theblackcat98/hermes-context).
The single-pane layout is inspired by the session panel in DeepSeek Harness. No code is shared with any of them.

This plugin was written with [Claude Code](https://claude.com/claude-code) and tested by its maintainer on a real Hermes setup.

## Development

```bash
node --test tests/plugin.test.mjs           # pane arithmetic
python -m unittest discover -s tests        # hooks, storage, route (needs Hermes' Python environment)
hermes plugins validate . --require-sdk     # the catalog's own check
./deploy.sh                                 # copy into ~/.hermes/plugins
```

## License

[MIT](LICENSE)
