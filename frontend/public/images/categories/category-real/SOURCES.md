# Real category photos — «Популярні категорії» (homepage)

These are real photographs used by the homepage "Popular categories" section. For the
five categories listed below the photo **replaced** the earlier generated SVG
illustration, and that SVG was deleted once it had no remaining references anywhere
in the project. The three categories with no suitable licensed photo still point at
their generated SVG in the parent directory (`../peripherals.svg`, `../routers.svg`,
`../chargers.svg`).

All five files are **CC0 1.0 Universal (public domain dedication)** from
[StockSnap](https://stocksnap.io), which permits commercial use without attribution.
Attribution is listed anyway as good practice.

| File | Category | Title | Author | License | Source |
| --- | --- | --- | --- | --- | --- |
| `components.jpg` | Комплектуючі | Computer Ram | Tim Sullivan | CC0 1.0 | StockSnap |
| `smartphones.jpg` | Смартфони | Smartphone Mobile | Negative Space | CC0 1.0 | StockSnap |
| `tablets.jpg` | Планшети | Tablet Computer | Birch Landing Home | CC0 1.0 | StockSnap |
| `headphones.jpg` | Навушники та гарнітури | Wireless Headphones | Burst | CC0 1.0 | StockSnap |
| `printers.jpg` | БФП та принтери | Office Equipment | Matt Moloney | CC0 1.0 | [StockSnap](https://stocksnap.io/photo/office-equipment-CDTOCJJ1RN) |

## How these were sourced

Candidates were discovered through the public
[Openverse](https://openverse.org) API and restricted to `cc0` / public-domain
markings, then filtered by title relevance for each category. Only files whose
licence is machine-confirmed as `cc0` were downloaded.

Downloads are the 960 px-wide renditions served by StockSnap, which is sufficient for
these cards (largest card is ~303 CSS px wide, i.e. ~606 px at 2×).

## Crop selection

`HomepageCategoryCards` crops artwork with `object-cover` at roughly 303×156 CSS px
(largest card). Candidates were compared in that exact crop, because a photo that
reads well full-frame can become unreadable once cropped.

For «БФП та принтери» three CC0 frames from the same photographer were rejected in
favour of `CDTOCJJ1RN`: the rejected ones are dominated by hands and a sheet of
paper, while the selected one shows the MFP body large enough to recognise at a
glance.

## Categories that intentionally still use the existing SVG

| Category | SVG still in use | Reason no CC0 photo was used |
| --- | --- | --- |
| Периферія | `../peripherals.svg` | CC0 pool contained only branded frames (Mac/Apple) or unrelated subjects. |
| Маршрутизатори та Wi-Fi | `../routers.svg` | Every CC0 hit was a false positive (insects, antennas, cabling). |
| Зарядні пристрої | `../chargers.svg` | CC0 pool returned batteries/power strips rather than chargers. |

Per the task rules, a doubtful asset is never used — the pre-existing generated SVG
remains for these three, so the rail currently mixes photographs and illustrations.
