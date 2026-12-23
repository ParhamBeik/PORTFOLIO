# Design guide: the overview look

Parham approved this look on 2026-12-23: "Perfect design choices and the actual
application pages are exactly useful in the way that i want them to be." It covers the
signed-in main page (Home) first; every later page follows it.

The approved drawing is a [private page](https://claude.ai/artifact/1SoujWXaC3iwckUoz2Eroj)
that Parham can open. A builder does not need it: every size, colour and rule is written
here. Its numbers are made up. **Built:** Home, the worth bar, the colours, the type and the
shared cards. Not built: the Bitcoin line, loan due dates and price targets
(section 7), and the redesign of the other pages (section 12).

**The idea in one line:** a calm, professional overview with clearly separated cards, where
the total is always on screen and the pictures (one chart, one map) carry the information.

## 1. Rules that decide everything else

1. The total worth in Toman, US dollar and euro is visible at all times.
2. Each section is its own bordered card with a title line. One card answers one question.
3. A picture comes with its numbers: the chart has a table, the map has a ranked list.
4. Colour carries meaning (growth, loss, which asset). It never decorates.
5. A missing number is shown as missing, with a reason. Never a zero, never a guess.
6. Persian, right to left, is the first design. English is the mirror of it.

## 2. Colour

Values live only in `frontend/src/index.css`. Pages use the Tailwind names (`bg-panel`,
`text-muted`) or `var(--c-*)`, never a hex.

### Existing tokens: keep the name, change the value

| Token | Used for | Light | Dark |
|---|---|---|---|
| `--c-bg` | page | `#f4f5f7` | `#0e1116` |
| `--c-panel` | card, worth bar | `#ffffff` | `#161b22` |
| `--c-panel-2` | switch track, highlighted row | `#f1f3f5` | `#1f2630` |
| `--c-border`, `--c-grid` | card edge, row line, chart grid | `#dfe3e8` | `#29303a` |
| `--c-text` | text | `#161b22` | `#e9edf2` |
| `--c-muted` | labels, axis text, zero line | `#5b6472` | `#98a2b0` |
| `--c-good-text` | gain, as text | `#1d7a50` | `#5cc296` |
| `--c-critical-text` | loss, as text | `#b03a32` | `#ec8d85` |
| `--c-accent-text` | links | `#266dc4` (same) | `#4a93e8` |

- `--c-accent` (focus ring), `--c-warn*`, `--c-serious*` and the solid `--c-good` /
  `--c-critical` fills keep today's values. So do `--c-s1` to `--c-s8`, for the charts that
  are not about one asset (Ops, risk).
- Dark `--c-accent-text` has to change: today's `#3c89e5` drops to 4.28:1 on the new
  `--c-panel-2`, under the 4.5:1 bar.
- The light values are written **twice** in `index.css` (the media query and
  `:root[data-theme="light"]`). The page colour is also in `src/theme.js` and `index.html`
  (`theme-color`). Change all of them together.

### New tokens

| Token | Used for | Light | Dark |
|---|---|---|---|
| `--c-key` / `--c-on-key` | main button and its text | `#1d2632` / `#ffffff` | `#e9edf2` / `#10151c` |
| `--c-asset-you` | your portfolio's line | `#161b22` | `#f4f6f8` |
| `--c-asset-gold` | gold | `#c08f1f` | `#d9ab45` |
| `--c-asset-coin` | Emami coin | `#8d5f0c` | `#e8cf94` |
| `--c-asset-cash` | dollar, cash | `#3f979d` | `#58b3b8` |
| `--c-asset-euro` | euro | `#4f78b8` | `#7fa3dc` |
| `--c-asset-stock` | stocks, stock index | `#8a7cc0` | `#a094d8` |
| `--c-asset-crypto` | Bitcoin, crypto | `#bd6a8f` | `#d685a8` |
| `--c-asset-house` | property | `#6b8fc9` | `#6b8fc9` |

The primary button is dark on light and light on dark, not blue. Many places write
`text-white` on `--c-accent-fill`; move those to `--c-key` with `--c-on-key`, or dark mode
shows white text on a white button.

An asset keeps its colour on every page. This replaces the slot numbers of `CLASS_SLOT` in
`format.js`; loans use `--c-muted`.

**Growth steps, for the map only.** The text colour belongs to the step.

| Token | Meaning | Light fill / text | Dark fill / text |
|---|---|---|---|
| `--c-map-up-3` | strong rise | `#2a8259` / `#ffffff` | `#28805a` / `#ffffff` |
| `--c-map-up-2` | rise | `#8cc5a8` / `#10201a` | `#235c45` / `#ffffff` |
| `--c-map-up-1` | small rise | `#d5e9de` / `#161b22` | `#1f3f34` / `#ffffff` |
| `--c-map-flat` | no change, no price | `#e3e6ea` / `#161b22` | `#2a313b` / `#ffffff` |
| `--c-map-down-1` | small fall | `#f3dbd8` / `#161b22` | `#45292b` / `#ffffff` |
| `--c-map-down-2` | fall | `#e2a29b` / `#10201a` | `#6f3335` / `#ffffff` |
| `--c-map-down-3` | strong fall | `#b4443b` / `#ffffff` | `#a8433f` / `#ffffff` |

### What was checked, and one weakness

Calculated from the hex values: every text colour above clears 4.5:1 on all three
surfaces, and every map step clears it with its own text (lowest 4.73:1).

The asset colours **fail** the colour-blind check. Dollar and stocks look alike to some
readers, and so do cash and crypto. Light gold is also faint on white (2.92:1). So an
asset colour never stands alone: each line has its name at its end, each bar part has a
named table row, and asset colours are never used for text. Keep that rule even when space
is tight.

`src/contrast.test.mjs` reads these tokens. Add `--c-on-key` on `--c-key` and the seven map
pairs to it in the same change.

## 3. Type

Font: **Vazirmatn**, weights 400, 500, 700 and 800, for Persian and Latin. **New**: the app
uses the system font today. Serve the files from the app itself; the site's security header
(`font-src 'self'`) blocks Google Fonts. Keep the current fonts as the fallback.

| Use | Size / weight | Phone |
|---|---|---|
| Total in Toman | 28 / 800 | 23 / 800 |
| Total in dollar and euro | 23 / 700 | 16 / 700 |
| Today's change | 18 / 700 | 14 / 700 |
| Card title | 17 / 700 | same |
| Body | 15 / 400 | same |
| Tables, lists, card subtitle | 14 | same |
| Labels, column heads, buttons | 13 | same |
| Axis text, smallest tile text | 12 | 12, never less |

Figures in columns use `tabular-nums`. No capital-letter labels and no letter spacing: they
do nothing in Persian.

## 4. Space, cards, buttons

- **Page:** 1360 px wide at most, 28 px sides (12 on a phone). `main` in `Shell.jsx` is
  1280 today.
- **Card:** 12 px corners, 1 px border, no shadow, no glow, no hover change. Padding 18 top,
  20 sides and bottom (14 and 16 on a phone). 18 px between cards (12 on a phone).
- **Card header:** title, optional one-line subtitle, controls at the far end, then a line
  across the full card.
- **Remove** the page's two background glows, the `.surface-card` shadows and hover, and
  `.hero-bento`. The new look is flat; only the worth bar (`0 1px 6px #0000000d`) and the
  detail drawer have a shadow.
- **Switches** (periods): the `Tabs` component. Track 9 px corners with 3 px padding,
  buttons at least 34 px high, the chosen one in card colour with a thin outline.
- **Buttons:** at least 36 px high, 8 px corners. At most one filled button per screen.
- **Breakpoints:** the app's own. Under `lg` (1024) two-column cards stack and the bottom
  tabs appear. Under `sm` (640) tables become cards. The drawing used 1000 and 700.

Change `Card`, `Tabs` and `Button` in `components/ui.jsx`, so every page gets the look at
once. Do not make a second card.

## 5. The worth bar

A strip in card colour across the full page width, directly under the header.

| Part | Persian label | English label |
|---|---|---|
| Total in Toman, first and largest | ارزش کل سبد، به تومان | Total worth, Toman |
| Total in US dollar | دلار | US dollar |
| Total in euro | یورو | Euro |
| Today, at the far end: amount and % | امروز | Today |

- `position: sticky; top: 0; z-index: 20`. The header scrolls away and the bar stays. The
  header is sticky at the same level today (`Shell.jsx`), so that has to go.
- Put the bar in `Shell.jsx`, on every signed-in page about the portfolio. He asked for the
  total "at all times"; the drawing only shows it on Home. Leave it out of onboarding and
  Ops.
- Phone, two rows: Toman and today, then dollar and euro.
- It follows the chosen portfolio. It ignores the Toman / USD switch, because it already
  shows all three.
- The Toman total is written in full, never shortened, and is after loans.
- No rate for a currency: show "—" and say the rate is missing. No total yet: keep the bar's
  height, so nothing jumps.

## 6. Home, section by section

Order (Parham, 2026-12-23): worth bar, market comparison, net worth over time, map, attention
beside money split, holdings, performance and cost.

### 6.1 Your portfolio against the market · سبد شما در برابر بازار

- **Shows:** a line chart beside a table (1.25 to 1 in width).
- **Periods:** Today, 1 month, 3 months, 1 year, All. Opens on 1 year.
- **All** (همه) runs from the day tracking began here, 30 days at least. The subtitle names
  that first day ("Since 7 Mordad 1405"), because All can be shorter than 1 year.
- **Lines:** you, 18k gold, Emami coin, dollar, euro, stock index, Bitcoin. Gold, dollar and
  index are on at first; a checkbox in the table row switches a line.
- **Table,** sorted by growth: asset, growth, a small bar, and "Your lead" (شما در برابر آن)
  in points. Your own row is highlighted and bold.
- **Subtitle:** one sentence with the answer, such as "Over 1 year: 6 points ahead of gold,
  21 ahead of the dollar".
- **API:** `GET /api/analytics/benchmarks/?window=1|30|90|365|all`. Its longer windows open a few
  days early, so `pages/home/growth.js` starts each line on the last day at or before N days
  ago, as the holdings do. A line runs to the last daily close and the holdings to the newest
  price, so gold can read 68.6% here and 67.9% there; the card says so.
- **Missing:** Bitcoin (2 in section 7).
- **Say on the card:** your line is today's holdings carried back in time, without
  property. It is not the history of your total.

### 6.2 Map of your holdings · نقشهٔ دارایی‌ها

- **Shows:** one tile per holding, grouped by asset type. Size is value, colour is change.
  Beside it, "What changed the total?" (چه چیزی کل را تغییر داد؟): the six largest effects,
  one line for the others, and the sum, with bars going left for a fall and right for a
  rise.
- **The card opens with one sentence:** how much, and which asset types pushed it that way,
  such as "Down 1.3M Toman, mostly because your gold fell 0.4%". One type is named when it
  made two thirds of the push, otherwise the two largest. A second short sentence names the
  largest one on the other side when it took back a tenth or more.
- **Closed market:** under Today, a market whose newest price is from an earlier day says so,
  with the date.
- **Under a line,** only what stored data proves: what gold did for a coin (the dollar for
  18k gold) between the very same two sessions; that the exchange lowered a share's price for
  a dividend or a capital increase; and the share's newest filing of the week, the others
  folded. Say "filed on the same day", never that a
  filing caused a move. Do not name which kind of price cut it was: the stored kind is a guess.
- **"That cut is not part of this change" is said under Today only.** In the longer periods
  most stored adjusted closes still carry the cut, days or weeks before its real date (66 of
  69 larger cuts checked on 2026-12-23), so there the card gives only the date. The sentence
  can return for them once the re-base repair (`ADJUSTED_CANDLE_REBASE`) has run.
- **Periods:** Today, 1 month, 3 months, 1 year (no All). Opens on Today.
- **House:** off at first, because it would cover the map. A checkbox adds it.
- **API:** `items` of `GET /api/valuation/` give name, type and value;
  `GET /api/valuation/changes/` gives the change and the effect of each holding,
  `totals.*.causes`, `holdings[].beside` and `companies`.
- **Effect of a holding:** `value now - value now / (1 + change)`. It is the effect of prices
  on what you hold now, so buying more does not count as a gain. For Today, the sum has to
  equal the amount in the worth bar.

### 6.3 Needs your attention · نیازمند توجه شما

- **Shows:** a short list, most urgent first: icon, one bold sentence, one line of detail,
  one button that goes where the job is done. When empty: "Nothing needs you today".

| Item | Today's source | Missing |
|---|---|---|
| New shares to confirm | `GET /api/corporate-actions/` | nothing |
| Property price is old | `items` with `is_house` and `quality_status` "stale" (over 90 days) | nothing |
| Holding without a price | `excluded` in the valuation | nothing |
| Loan payment due | `liabilities` give the monthly amount | the next due date (5) |
| New company filing | `companies` in the changes answer: filed today or yesterday, no alert of yours covers it, at most three | nothing |
| Price target passed | none | the whole feature (7) |

Not shipped: loan payment due and price target. Never show an item the server cannot prove.

### 6.4 Where your money is · پولتان کجاست

- **Shows:** one 16 px bar split by asset type, then a table with colour mark, name, share
  and value. Loans are the last row, negative and without a share.
- **Today's API:** `items`, `cash_tomans` and `total_liabilities` of the valuation, through
  `allocationByClass` in `format.js`. Nothing is missing.
- Shares are of everything you own, before loans. This replaces the donut.

### 6.5 Holdings · دارایی‌ها

- **Shows:** name, amount, unit price, 1-year trend, value, today, 1 year, share. Largest
  first; loans last.
- **Opens:** a row or a map tile opens the detail drawer. Escape closes it and focus returns.
- **Today's API:** the valuation gives name, amount, unit price and value.
  `holdingUnitPrice` in `format.js` already handles Rial, property and small prices.
- Today, 1 year and the trend come from `GET /api/valuation/changes/`. Do not call `/api/prices/history/` once per
  row; it answers for one asset at a time and is right for the drawer.
- A price the user typed shows "—" for today.

### 6.6 Parts of today's Home that the drawing does not show

Do not delete these without Parham's word.

| Today | Where it goes |
|---|---|
| New shares card | an item in 6.3 |
| Debts and excluded assets | a closed line under Holdings |
| Market open / closed, link to Data health | one small line at the foot of the page |
| Net worth over time | its own card, directly after the market comparison (Parham, 2026-12-23) |
| Net worth "vs markets" view | gone: the market comparison above it answers the same question |
| Performance and cost | its own card at the bottom, under Holdings (Parham, 2026-12-23) |

## 7. What the server has to add

Done: 0, 1, 3, 4 and 6. Open: 2, 5 and 7.

| # | Gap | Detail |
|---|---|---|
| 0 | Euro total | The euro price is already in `prices.euro_cash`. Add `total_eur` beside `total_usd` in `_with_usd` (`views/_common.py`) and leave it out when there is no rate. The bar needs the plain Toman, dollar and euro totals **whatever** the `basis`: with `basis=usd_denominated`, `total` is dollars and the Toman total is gone. |
| 1 | More market lines | `BenchmarkSeriesView.BENCHMARKS` has coin and dollar. `gold_18k_gram` and `euro_cash` are in the catalogue with price history. |
| 2 | Bitcoin line | The history exists: `DATA-SOURCES.md` records 2,491 days, back to 1398. But Bitcoin is not in the seeded catalogue and the benchmark view does not read it. Its old prices are not in Toman, so convert each day at that day's rate. Seeding a new asset stores data: read `STORAGE-POLICY.md` first. |
| 3 | "Today" comparison | Allowed windows are 30, 90, 180, 365 and all. Today needs last close to live price, for you and for each line. |
| 4 | Change per holding | For each holding: change over a day, 30, 90 and 365 days, and about 28 trend points, in one answer. The map, the effects list, the holdings table and the bar's Today all read it, so they cannot disagree. |
| 5 | Loan due date | Work it out on the server from the loan's start day, in Persian months, as `installments_paid` does. |
| 6 | Filings for your holdings | `companies` in `GET /api/valuation/changes/`: the last week of filings for each share you hold. |
| 7 | Price targets | Needs a new table and a rule for when it fires. A separate project; ask Parham first. |

**Rules for 3 and 4,** or the numbers will be wrong:

- Stock prices are Rial and values are Toman. Convert with `holding_value_to_toman`.
- "Last close" is the last session of that market, not yesterday. Friday is not a flat day.
- Do not carry a price over more than 5 sessions; use `calendars.sessions_between`. Beyond
  that the change is empty, not zero.
- Today for the total is the sum over holdings, at today's amounts. Do not subtract two
  snapshots: money you added would look like a gain.

Until a line exists, leave it out of the table.

## 8. Charts and the map

All drawing goes through `components/charts.jsx`. The map (`HoldingsMap`)
lays its tiles out itself and draws them as real buttons, not on an echarts canvas, because a
canvas tile cannot take focus or speak its label. `MiniTrend` is the small trend line.

**Lines**

- You: 3.5 px. Others: 1.8 px. Straight, not smoothed, no dots.
- In Persian, an axis over half a year or longer names months («مهر») where they begin, with
  the year on a second line under the first name and where it changes. Three names on a phone,
  seven elsewhere (`monthTicks` in `format.js`). English keeps "2026-03".
- One percent axis, about five grid lines, the zero line in `--c-muted`.
- The name stands at the end of its line, at least 18 px from the next, joined by a short
  line if it had to move. The names replace the legend.
- Height 330 px (250 on a phone). A pointer or finger shows all values for that day.
- `MultiLineTrend` takes a colour and a width per line, and `endLabels` for the names; do not
  write a second line chart.

**Map**

- Height 410 px (470 on a phone). A 22 px group name above each group. Tiles have 6 px
  corners and a 1.5 px gap in card colour.
- Text sits at the top: name, change, then value. The value needs a tile over 70 px high and
  84 wide.
- The trend line only uses the space left **under** the text, and disappears when that is
  under 22 px. It must never cross the text.
- A tile under 80 px wide or 56 high shows name and change at 12 px.
- Full colour is reached at ±3% for a day, ±7% for a month, ±25% for 3 months and ±60% for a
  year. Under 2% of that limit is flat, under 33% is step 1, under 62% is step 2, the rest is
  step 3. Show the scale with its limits under the map.
- A tile is a button with a full spoken label: name, change, value.

**Always:** the chart has its table and the map has the holdings table, so nothing exists
only as a picture. No entry animation.

The theme button repaints charts already on screen; `charts.spec.jsx` and the layout sweep
both hold that.

## 9. Tables

- Head 13 px in `--c-muted`; rows 14 px with 8 px padding and a line above each. No stripes.
- Numbers align to the end of the row, names to the start.
- Gains and losses are coloured and always carry + or −.
- On a phone, `Table` with `mobileCards`: name and value on the first line, amount and today
  on the second, unit price and 1 year on the third. The trend and share columns go.

## 10. Phone

- Nothing scrolls sideways at 393 px.
- One column: comparison, map, effects, attention, money, holdings.
- The bottom tabs stay as they are, in the new colours. Leave room under the last card.
- Anything you tap is at least 36 px high in cards and 44 px in the tab bar.

## 11. Persian

- The layout mirrors. Use `start` / `end` spacing, never left / right.
- Charts and the map run left to right in both languages; time goes to the right. Text
  inside a tile follows its language.
- Amounts, signs, percent and currency marks stay together as one piece. The helpers in
  `format.js` do this already.
- Toman is the word «تومان» after the number («۱٬۵۰۰ تومان»), in tables too; Rial is ﷼. Both
  come from `iranian` in `format.js`. English says T.
- The drawing uses **Persian digits** (۱۲۳) in Persian. The app prints Latin digits
  everywhere today. Change it once in `format.js`, for every page, never on one card.
- Large amounts use «میلیون» and «میلیارد», not M and B. Dates use the Persian calendar.
- Every new sentence goes through `t()` with its Persian in `i18n.fa.js`.

## 12. The other pages

Each page keeps the worth bar, the same cards, and one main picture with its table.

| Page | Main picture | Follows |
|---|---|---|
| Breakdown | the map, one block per portfolio | 6.2, then 6.4 per portfolio |
| Compare | "Did I beat gold and the dollar?", then one holding against the same money elsewhere | 6.1 |
| Activity | none; the table is the page | 6.5, with the entry form in the drawer |
| Research, company | one price line, then filings as a list | 6.1 and 6.3 |
| Watchlist | trend lines in the table | 6.5 |
| Data health, Ops | status table, no map | section 9, `--c-s*` colours |
| Onboarding, sign-in | one centred card, no worth bar | section 4 |

Compare opens with "Did I beat gold and the dollar?" (از طلا و دلار جلو زدم؟): the answer in
one sentence, then the chart and table of 6.1. It has two questions, and never mixes them:

- **What I bought** (خریدهای من), the default: every recorded purchase still held, against the
  same Toman on the same days (`GET /api/comparison/?view=purchases`). The chart is in Toman,
  with a thin line for the money put in, so a new purchase is not read as a gain. The card says
  what share of your holdings it counts and names each holding left out, with the reason.
  An old share purchase is drawn from adjusted prices, so its line can start below what was
  paid. When it does, by more than 5%, one sentence says so; the end and the table are right.
- **What I hold now** (دارایی‌های امروز من): the 6.1 card itself. It opens here only when no
  purchase has a day and a price, and says that it is not what the purchases did.

"Same money elsewhere" below it replays one holding (`GET /api/comparison/`). Do not feed the
Home card from either.

## 13. What was rejected

| Round | Shown | Parham's answer | Lesson |
|---|---|---|---|
| 1 | newspaper, tiles and map styles | "the Map was by far the closest"; he wants "the most information visually" | trends and colour are good |
| 2 | full-screen living map, flowing river | "You took the visual comment to the extreme"; "The previous versions were much more moderate" | no page that is one giant picture |
| 3 | this overview | "Yes, build this" | "professional with clear separations between the sections and a good overview" |

So do not bring back: a map or animation filling the screen, moving or glowing backgrounds,
decorative gradients, a page without separate cards, or a plain text page without pictures.

## 14. Before a page is called done

1. Before and after pictures at 1280 and 393 px, light and dark, Persian and English.
2. The Today amount is the same in the bar, the effects list and the holdings table.
3. A portfolio with no holdings, one holding, only a house, and a missing rate all read well.
4. `contrast.test.mjs` and the layout sweep pass on GitHub.

Not checked on the drawing: a real phone, a screen reader, and real portfolio data.
