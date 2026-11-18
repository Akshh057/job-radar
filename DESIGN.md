# Design

> **Homepage (2026-11-19): option C, "Clean gradient"** (owner picked it from four picture mockups in `design-options/`). `sonar/web/templates/landing.html` + `sonar/web/static/home.css`: white page, one soft conic gradient glow in violet and peach (`#7c4dff` + `#ff8a5c`), Manrope 800 headlines, black 10px-radius buttons, product UI on white cards with soft shadows, green "new" badges, violet eyebrows. The rest of this file describes the older board and is kept for reference.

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

A small block on the band colour holding a short age: `38m`, `2h`, `6d`. It is the first thing in every row and the only saturated colour on the page.

- It updates in place every minute; when a post crosses a band the feed regroups.
- Featured posts get an ink sticker reading `PIN`.
- Applied posts turn grey and show "Applied" in the facts column.

## Layout

- Header bar (brand, tagline, chime, alerts, post a job), then sticky tabs plus search. No intro block: the feed starts directly under the tabs.
- Two columns from 820px up: a 200px filter rail (city, stack, remote, Telegram links) and the feed. The rail is sticky.
- The feed is grouped by band (Featured, Fresh, Early, Today, Earlier). Each group is one bordered list with hairline dividers.
- A row is one line, about 56px: sticker, title over company, location, facts (salary, experience, founder post), Open post, bookmark. Aim for 12 or more posts per desktop screen. Do not add height to the collapsed row.
- Clicking a row opens its body in place (poster, source, summary, tags, Write pitch, Email, Mark applied). One row is open at a time.
- Under 1080px the facts column drops; under 820px the rail becomes sideways-scrolling chip rows above the feed; under 600px Open post becomes an icon button.

## Components

- Buttons: `.btn` (outlined), `.btn-primary` (ink), `.btn-ghost`. One primary per row: Open post.
- Chips are toggle buttons (`aria-pressed`); tabs use `aria-selected`.
- Icons are the inline SVG sprite in `index.html`, 1.75 stroke. No emoji as icons.
- Dialogs are native `<dialog>`; form errors show inline in `.form-status`, success shows a toast. No `alert()`.

## Motion

150 to 260ms, ease-out, state changes only. The one authored moment is a newly arrived post washing green as it lands. Reduced motion is respected.
