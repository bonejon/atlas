# Atlas design system: Planted tank

Atlas is a calm companion you glance at from across the room, like a planted tank in the corner.
It is an app (Impeccable's *Operate* mode): standard layout and controls, with the world supplying
only type, colour, density and one signature move. It follows the Mac's light/dark setting.

All values live in the `:root` block at the top of `gui.html`. Never hard-code a colour or size in a
component; add a token instead.

## Colour

| Token | Dark | Light | Job |
|---|---|---|---|
| `--ground` | `#0a1310` green-black water | `#eaf2ec` pale sea-glass | page background |
| `--deep` | `#07100c` | `#ffffff` | inputs, wells, tool output |
| `--panel` | `#101c17` | `#f6faf6` | drawers, side panel, notices |
| `--panel-2` | `#16251f` | `#ffffff` | cards and buttons (raised) |
| `--text` | `#e2ede6` | `#12261c` | body text |
| `--muted` | `#97ab9f` | `#4e6457` | secondary text, labels |
| `--accent` | `#6fd39a` leaf | `#177244` | actions, selection, listening, work in progress |
| `--accent-ink` | `#04170c` | `#ffffff` | text on accent fills |
| `--ok` | = accent | = accent | done |
| `--lamp` | `#f0b65e` | `#8f5200` | **only** "needs you": paused, held, warnings |
| `--danger` | `#ff8f80` coral | `#b2372b` | errors, failed, cancelled |
| `--info` | `#7cc9c4` teal | `#1d6d68` | thinking |
| `--a1`…`--a7` | leaf, moss, teal, coral, gold, slate, rust | darker versions | one hue per agent (team stops, task dots) |

Lines and tints are mixes of `--text` (borders 9–22%) or of the state colour, via
`color-mix(in srgb, var(--x) N%, transparent)`. Every text pairing is ≥ 4.5:1 in both themes
(lowest: 5.2:1); agent dots are ≥ 4.9:1 against cards.

## Type

One family: SF Pro Rounded (`ui-rounded`), falling back to the system sans. Monospace only for
real data: tool output, file paths, URLs, model IDs and API keys. No spaced capitals, no eyebrow
labels. Numbers are tabular.

Scale (`--t-*`): 12 · 13 · 14 · 15 (body) · 17 (replies) · 20 · 24 (state word). Nothing below 12px.

## Shape, depth, motion

- Corners: `--r` 12px (cards, buttons, inputs), `--r-sm` 9px, pills fully round.
- Depth comes from water layers (ground → panel → panel-2 → deep), not glows or glass.
- Motion: 180ms with an ease-out curve for state changes; `prefers-reduced-motion` stills everything,
  including the ripple.

## Signature move: the ripple

The status strip at the top of the conversation holds a canvas ripple: rings of light that breathe
when idle, open outward when listening, follow the voice level when speaking, and drift off-centre
when thinking. Colour comes from the state token (accent / info / muted / danger). It replaces the
old glowing orb and its orbiting agent satellites.

## Layout

- **Header:** mark, name, model chip; Agents, History, Settings (icon-only under 640px, 44px targets).
- **Wide windows (a frame):** header and the dock (controls + message box) run the full width with one
  24px edge on each side. Between them, the ripple strip and messages fill the left column and **Recent**
  is a right-hand column (220–280px, 48px gutter) whose top sits level with the ripple: a small caps
  "RECENT" label with New conversation opposite, a hairline, then five rows with the title left and the
  time right (current one tinted), then "All conversations". Messages are capped at ~70 characters a line.
  If the background-work panel leaves the conversation under ~800px, the Recent list is hidden (History
  has it) and New conversation stays at the top right. Narrow screens and phones: one centred column.
- **Background work**, 320px on the right, only when there is recent work: one card per job; a
  team run lists its stops in agent colours. Under 960px it folds into a one-line bar.
- **Drawers** (Agents, History) slide from the right; **Settings** is a dialog with tabs.

## App icon

`atlas_icon.png` (1024px, Apple icon grid): the ripple in green-black water with a few plant blades
along the bottom; `atlas_mark.svg` is the small version. `make_app.py` turns the PNG into the app's
`.icns`.

## Components

- **Delete (red bin):** coral `--danger` bin icon on each History row (always shown) and each Recent row
  (shown on hover/focus in place of the time; always on touch screens). First click turns it into a filled
  red "Delete" pill, second click deletes; it settles back after 4s or when focus leaves. No pop-up dialogs.

- Buttons: one family (`.btn`, `.btn.primary`, `.btn.quiet`, `.btn.on` for toggles with `aria-pressed`).
- Agent notices in the conversation: one line per team run, updated in place.
- Tool cards: plain-English label ("Checked the date and time"), result in mono, expandable.
- Pills: running/queued = accent, done = ok, paused = lamp, failed/cancelled = danger.

## Accessibility floor

Visible `:focus-visible` ring (2px accent) on everything; closed drawers are not focusable; the
conversation is an `aria-live` log and the state word a live status; icon-only buttons are named;
44px minimum targets on touch screens; no meaning by colour alone (pills carry words).
