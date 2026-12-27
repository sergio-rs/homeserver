# Brand

The colours of homeserver: its logo, its terminal output, its recordings, and anything else that carries its name. They come from the logo, a house with a server rack inside, and are named as [shadcn/ui](https://ui.shadcn.com/docs/theming) names its tokens, so a website can take them as they are.

There is one colour, a blue. Everything else is neutral grey, and three more colours say something: green that a thing is done or well, amber that it is worth a look, red that it failed.

## Tokens

| Token | Dark | Light | For |
|---|---|---|---|
| `background` | `oklch(14.5% 0 0)` `#0a0a0a` | `oklch(100% 0 0)` `#ffffff` | The page |
| `foreground` | `oklch(98.5% 0 0)` `#fafafa` | `oklch(14.5% 0 0)` `#0a0a0a` | Text |
| `card` | `oklch(20.5% 0 0)` `#171717` | `oklch(100% 0 0)` `#ffffff` | A raised surface: the logo's tile, a recording's terminal |
| `muted` | `oklch(26.9% 0 0)` `#262626` | `oklch(97% 0 0)` `#f5f5f5` | A quiet surface |
| `muted-foreground` | `oklch(70.8% 0 0)` `#a1a1a1` | `oklch(55.6% 0 0)` `#737373` | Secondary text |
| `border` | `oklch(100% 0 0 / 10%)` | `oklch(92.2% 0 0)` `#e5e5e5` | Hairlines |
| `primary` | `oklch(72% .11 255)` `#74a7e8` | `oklch(50% .12 255)` `#2e64a6` | The brand's blue: the logo's roof, links, what you act on |
| `primary-foreground` | `oklch(20% .03 255)` `#0c1723` | `oklch(98.5% 0 0)` `#fafafa` | Text on the primary |
| `ring` | the primary | the primary | Focus |
| `destructive` | `oklch(70.4% .191 22.216)` `#ff6467` | `oklch(57.7% .245 27.325)` `#e7000b` | Failed, down, delete |
| `success` | `oklch(76% .12 155)` `#6dc88f` | `oklch(50% .1 155)` `#2a7449` | Done, ready, well |
| `warning` | `oklch(82% .12 85)` `#e8be62` | `oklch(55% .11 75)` `#976712` | Worth a look |

The neutrals and `destructive` are shadcn's neutral theme. `success` and `warning` are not shadcn's: they have the primary's lightness and about its strength, so none of the three is louder than the others.

Contrast, as WCAG counts it: on the dark `card` the primary is 7.2 to 1, success 8.8, warning 10.2, destructive 6.2 and `muted-foreground` 6.9. On white the light primary is 6.0 to 1, success 5.7, warning 4.9, destructive 4.8 and `muted-foreground` 4.7. Text needs 4.5.

## In a terminal

`./homeserver` prints five of them, from one table (`PALETTE` in `cli/ui.py`). The background and the text are the terminal's own, and so are bold and dim, which stand in for `foreground` and `muted-foreground`: the CLI never sets them.

| Token | 24-bit, dark | 24-bit, light | 256 colours, dark / light | 16 colours |
|---|---|---|---|---|
| `primary` | `#74a7e8` | `#2e64a6` | 110 / 25 | bright blue |
| `success` | `#6dc88f` | `#2a7449` | 78 / 29 | green |
| `warning` | `#e8be62` | `#976712` | 179 / 94 | yellow |
| `destructive` | `#ff6467` | `#e7000b` | 203 / 160 | red |
| `border` | `#737373` | `#737373` | 243 | bright black |

A terminal has no hairline, so its `border` is `oklch(55.6% 0 0)`, the one grey that reads on black (4.4 to 1) and on white (4.7 to 1). [docs/cli.md](cli.md) says how the CLI picks between the columns.

A recording uses the dark `card` as the terminal's background and `foreground` as its text, with these as the terminal's colours (`docs/images/demo.tape`).

## The logo

The mark is a dark tile with a house in snow at night, and a three-unit rack where the house's front would be.

| Part | Colour |
|---|---|
| Tile | `card` `#171717`, with a `#404040` edge |
| The night sky, from the top down | `#16203a`, `#1c2a4a`, `#24365c` |
| The hills | `#3d5580` |
| Roof | `primary` `#74a7e8` |
| Snow on the roof, falling near, and in drifts against the house | `foreground` `#fafafa` |
| Snow falling far off | `muted-foreground` `#a1a1a1` |
| The rack's body | `oklch(30% .012 255)` `#2a2e34` |
| Rack units | `oklch(44% .014 255)` `#4d535a` |
| Bars on the units | `oklch(70% .012 255)` `#9a9fa6`, and one brighter, `oklch(90% .008 255)` `#dadee3` |
| The two lights that are off | `oklch(58% .012 255)` `#767b81` |
| The one light that is on | `success` `#6dc88f` |
| Wordmark | `foreground`: `#fafafa` on dark, `#0a0a0a` on light |

The rack is a cool grey, a step toward the primary's hue, in four steps far enough apart that each unit reads at 16 pixels. The tile is dark on a light page too. The sky and the hills are the drawing's alone: no surface takes them. The cover image is the mark and the wordmark on `background` `#0a0a0a`, with its one line of text in the primary.

## Do and don't

- Use the primary for one thing in a view: what the person acts on. Don't use it for decoration.
- Use green, amber and red only for what they say. Don't make any of them an accent.
- Keep surfaces neutral. Don't tint a background with the primary.
- Don't recolour the logo, add a second brand colour, or put the mark on a tile of another colour.
- Give every state a mark or a word as well as its colour, so it reads without colour.
