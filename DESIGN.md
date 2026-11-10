# Design

The board borrows from grocery date and markdown stickers: age is printed big, and colour means freshness. Everything else stays quiet so the stickers are the only saturated thing on the page.

Source of truth for values is `web/static/styles.css` (`:root`). This file explains the rules behind them.

## Colour

| Role | Token | Value | Used for |
|---|---|---|---|
| Ground | `--ground` | `#eef1ec` | Page background, chip and tag fills |
| Surface | `--surface` | `#ffffff` | Feed lists, inputs, dialogs |
| Ink | `--ink` / `--ink-2` / `--ink-3` | `#13201a` / `#44544b` / `#5c6b62` | Text, primary buttons, pressed chips |
| Shell | `--shell` | `#0e3b2c` | Header bar, selected tab, focus ring, switch on |
| Fresh | `--fresh` | `#35d276` | Stickers under 1 hour |
| Early | `--early` | `#ffd938` | Stickers 1 to 3 hours |
| Today | `--today` | `#ff9f52` | Stickers 3 to 24 hours |
| Old | `--old` | `#dde2dc` | Stickers over a day, applied posts, count badges |

Rules:

- Sticker inks are reserved for age. Never use green, yellow or orange for buttons, links or decoration.
- Light only. People check this on phones in daylight between other things.
- Neutrals are tinted toward the shell green, never plain grey.

## Type

One family: Archivo (variable width and weight).

- UI and body at normal width; sticker numerals and count badges at condensed width (`font-stretch: 68%` to `88%`).
- Fixed rem scale: 0.75, 0.8125, 0.875, 0.9375, 1.0625 (row title), 1.125 (feed heading), 1.625 (page title).
- Tabular numerals everywhere.

## The age sticker

Two parts: a number on the band colour, and a unit strip (`MIN`, `HOURS`, `DAYS`) on ink. It is the largest element in a row and always sits at the left edge.

- It updates in place every minute; when a post crosses a band the feed regroups.
- Featured posts get an ink sticker reading `PIN / FEATURED`.
- Applied posts turn grey and drop their summary and tags.

## Layout

- Header bar, short intro, sticky tabs plus search, filter chips, then the feed. Nothing else goes above the feed.
- The feed is grouped by band (Featured, Fresh, Early, Today, Earlier). Each group is one bordered list with hairline dividers. No cards inside cards.
- Every row has the same anatomy: sticker, title, company and poster, facts line, summary, tags, actions, with the bookmark at top right.
- Under 600px: chip rows scroll sideways, actions run full width under the sticker, "Mark applied" becomes an icon button.

## Components

- Buttons: `.btn` (outlined), `.btn-primary` (ink), `.btn-ghost`. One primary per row: Open post.
- Chips are toggle buttons (`aria-pressed`); tabs use `aria-selected`.
- Icons are the inline SVG sprite in `index.html`, 1.75 stroke. No emoji as icons.
- Dialogs are native `<dialog>`; form errors show inline in `.form-status`, success shows a toast. No `alert()`.

## Motion

150 to 260ms, ease-out, state changes only. The one authored moment is a newly arrived post washing green as it lands. Reduced motion is respected.
