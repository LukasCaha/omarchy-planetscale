# PlanetScale

PlanetScale status for the [Omarchy](https://omarchy.org) bar. Click the logo, or a metric pinned beside it, to open the panel.

![PlanetScale panel](preview.png)

The panel shows database state, an inline branch switcher, interactive charts (latency `p50`/`p95`/`p99`, queries per second, and CPU/memory) with hover timestamps, a 3-column metrics grid, open deploy requests, and the top error query. Ranges cover `15m`, `1h`, `6h`, `1d`, and `7d` (the maximum supported by PlanetScale's metrics API), excluding the still-open bucket so averages stay steady.

- **Bar**: Left-click toggles the panel, right-click opens the database in your browser, middle-click refreshes.
- **Panel**: Click any metric card to pin it beside the logo (up to two pins; a third replaces the oldest). Click a branch pill to switch branches, click an open deploy row to open it in your browser, or click the top error query card to copy its SQL to the clipboard.
- **Keyboard**: `←`/`→` switches chart tabs, `[`/`]` cycles time ranges, `r` refreshes, `o` opens the dashboard, and `Esc` closes the panel.

Pinned metrics (`barMetrics`), selected range (`metricPeriod`), and active branch (`branch`) are saved to your plugin entry in `~/.config/omarchy/shell.json`. Background polling pauses automatically while the session is locked.

## Install

```bash
omarchy plugin add https://github.com/LukasCaha/omarchy-planetscale --enable
```

The plugin id is `lukascaha.planetscale`. It starts on the right side of the bar. Move it with:

```bash
omarchy bar move lukascaha.planetscale --section right
```

## Configure

Set your database on that entry in `~/.config/omarchy/shell.json`:

```json
{
  "id": "lukascaha.planetscale",
  "organization": "your-org",
  "database": "your-database",
  "branch": "main",
  "refreshIntervalSec": 60,
  "barMetrics": ["p99", "qps"],
  "metricPeriod": "1h"
}
```

`organization` and `database` are the slugs from the PlanetScale URL. `branch` defaults to `main`.

## Service token

Create a PlanetScale service token with `read_database`, `read_branch`, and `read_deploy_request`.

Save it as one line, `TOKEN_ID:TOKEN`, in `~/.config/planetscale/bar-token` with mode `0600`. If the file is missing or rejected by PlanetScale, the panel prompts you to paste the token and writes it atomically with mode `0600` (and mode `0700` on `~/.config/planetscale`). On startup, the plugin also restricts `~/.config/planetscale` to `0700` (without following symlinks) and checks for any leftover `~/.config/planetscale/bar-token.tmp` from an interrupted save in an older version—restricting it to `0600` and prompting you to rotate any token that may have been exposed. The token is never stored in this repository. `PS_PLUGIN_TOKEN_FILE` overrides the path.

## Dependencies

Uses only tools already shipped with Omarchy (no extra packages or install hooks):

- `python3` (standard library only) for PlanetScale API requests in `fetch.py`
- `xdg-open` to open the database or a deploy request in your browser
- `wl-copy` to copy the top error query SQL to the clipboard when clicked

## Remove

```bash
omarchy plugin remove lukascaha.planetscale
```

Removing the plugin leaves `~/.config/planetscale/bar-token` in place. Delete that file yourself if you want the token gone.

## Development

```bash
python3 -m unittest discover -p "test_*.py"
omarchy plugin validate .
```

## License

[MIT](LICENSE)
