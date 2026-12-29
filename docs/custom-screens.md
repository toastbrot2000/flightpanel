# Custom screens

Your own screens for a single panel, as files on your server: a made-up flight, or a picture that flies across the panel, on the days you choose. No code, no rebuild, nothing in the repository.

![A made-up flight to the moon](images/custom.png)

The Christmas sleigh is such a file too: [`santa.json`](../server/flightpanel/screens/santa.json) with [its](../server/flightpanel/screens/santa.png) [pictures](../server/flightpanel/screens/santa-2.png). The flight above is [`moon-flight.json`](examples/custom/moon-flight.json). Copy either as a starting point.

## Adding one

1. Put the file, and its PNG if it has one, into `data/custom/<panel>/`. `<panel>` is the id from `panels list`; the panel on the LAN port is `home`. Only this panel shows it.
2. Check it: `docker compose exec flightpanel python3 -m flightpanel.custom check`
3. Look at it, at any time of its day:
   ```bash
   docker compose exec flightpanel python3 -m flightpanel.custom preview /data/custom/home/moon-flight.json /tmp/a.png --at 15:00
   docker compose cp flightpanel:/tmp/a.png .
   ```

The running server picks up new, changed and deleted files within a minute. A file with a mistake is skipped and named in the log. To turn a custom screen off, delete or rename the file.

**It stays a surprise.** Until its day and hour, a custom screen appears nowhere on the web pages: not in the settings, the preview, `/idle` or `/frame.png?card=`. While it is showing, `/idle` and `/display.json` contain its file name, so pick one that doesn't give it away. `data/custom/` is ignored by Git.

**When it shows:** like other idle cards, after real flights and in turn with the clock and the rest ([screens.md](screens.md)). `QUIET_HOURS` and `IDLE_OFF` apply as usual.

## Format

A JSON file, named with lowercase letters, digits, `-` and `_`. Keys starting with `_` are notes.

| Key | Meaning |
|---|---|
| `days` | required: `"MM-DD"` for every year or `"YYYY-MM-DD"` for one, a single day or a list |
| `hours` | `"from-to"`, default the whole day. A range past midnight belongs to the day it starts on |
| `lands` | landing time `"HH:MM"` within `hours`; starts a countdown |
| `distance_km` | distance at the start of `hours`, shrinking to 0 at `lands` |
| `layout` | `"flight"` (default): picture on the left, three lines, like a real flight. `"flyby"`: the picture crosses the panel, with up to two lines below |
| `image` | PNG in the same folder, transparency allowed. `flight`: up to 32 × 32, without one a grey plane. `flyby`: required, up to 256 wide and 32 high, 23 with only `line3`, 11 with `line2` |
| `image2` | second picture of the same size, alternating with `image` every 2 seconds |
| `line1` | top line, required for `flight`. A leading `↓`, `↑` or `→` gets its usual colour |
| `line2`, `line2_right` | middle line, left and right |
| `line3` | bottom line; a list rotates like the info pages (`PAGE_SECONDS`) |
| `colors` | per line: `amber`, `green`, `blue`, `light`, `grey`, `red`, `gold`, `cyan`, `pink`, e.g. `{"line2": "gold"}` |
| `landed` | what changes after landing: any of `image`, `image2`, `colors` and the lines |
| `weight` | how often it comes up among the idle cards, default 3 (most have 1, Christmas 6) |
| `during_traffic` | `true`: also while the airport is busy, in turn with departures and arrivals |

With `lands`, the lines can use `{left}` (`7 min`, `2 h 05 min`) and `{time}` (landing time), and with `distance_km` also `{km}`. A line that is too long gets a smaller font, then it is cut; the preview shows it.
