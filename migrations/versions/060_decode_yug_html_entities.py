"""060: Decode HTML entities in YUGCONTRACT attribute values (reversible).

Problem
-------
The YUGCONTRACT feed leaks numeric HTML entities into characteristic values
(``&#215;``, ``&#8211;``, ``&#8230;``, ``&#177;`` ...).  The dictionary import
path (``yugcontract_mapping.normalize_value_for_mapping``) canonicalised
yes/no synonyms but returned the raw feed text, so 105 ``attribute_values``
rows were persisted with entity-encoded text instead of decoded Unicode.

Consequences:

* the value is unreadable in the admin UI and in any marketplace export
  (unlike the Google channel, Rozetka and Prom do NOT decode entities);
* the encoded duplicate collides with an already-correct decoded row, because
  ``uq_attribute_values_attr_normalized_value`` is
  ``(attribute_id, lower(TRIM(BOTH FROM value)))``.

Audited population (read-only audit, verified counts — not rediscovered here):

* 105 affected rows across 32 attributes
* 54 SAFE_UPDATE  — decode in place
* 51 COLLISION    — the decoded value already exists as another row
* 0  OTHER_PROBLEM

Every record below is embedded explicitly so the migration is deterministic
and reviewable; nothing is discovered by a broad ``WHERE value ~ ...`` scan at
run time.  Decoding is Python ``html.unescape`` (captured as literals here) —
PostgreSQL has no HTML entity decoder.

Upgrade order (forced by the constraints)
-----------------------------------------
All referencing FKs are ``ON DELETE NO ACTION`` and the unique index is
immediate, so the order is mandatory:

1. repoint the 51 ``attribute_value_mappings`` rows from duplicate -> keep;
2. delete the 51 duplicate ``attribute_values`` rows;
3. only then update the 54 safe rows (their decoded value could otherwise
   transiently collide with a not-yet-deleted encoded row).

Every step asserts the expected pre-state first and aborts on any mismatch, so
a partially-transformed database is impossible.

Reversibility
-------------
Unlike 029 (whose downgrade is explicitly lossy for mapping rows), this
migration is fully reversible: ``MAPPING_SNAPSHOTS`` stores every column of
each repointed mapping row, and ``COLLISIONS`` stores the full deleted row, so
``downgrade()`` restores the exact pre-migration state.
"""

import sqlalchemy as sa
from alembic import op

revision: str = "060_decode_yug_html_entities"
down_revision: str = "059_product_attribute_multi_value"


# ── A. 51 collision pairs (duplicate -> keep) ────────────────────────────
COLLISIONS = [
    (
        25982, '18&#8211;20000 Гц',
        '18-8211-20000-hts',
        17806, 676, True, 0,
    ),
    (
        25984, '20 Гц &#65374; 20 кГц',
        '20-hts-65374-20-khts',
        17795, 676, True, 0,
    ),
    (
        25986, '20 &#8211; 20000 Гц (режим Bluetooth); 16 &#8211; 40000 Гц (режим AUX)',
        '20-8211-20000-hts-rezhym-bluetooth-16-8211-40000-hts-rezhym-aux',
        17794, 676, True, 0,
    ),
    (
        25987, '31,5 Гц &#8212; 20 кГц',
        '31-5-hts-8212-20-khts',
        17808, 676, True, 0,
    ),
    (
        25990, '97 дБ &#177; 3 дБ при 1 кГц',
        '97-db-177-3-db-pry-1-khts',
        17885, 679, True, 0,
    ),
    (
        25991, '103 &#177; 3 дБ 1 кГц/1 мВт',
        '103-177-3-db-1-khts-1-mvt',
        17895, 679, True, 0,
    ),
    (
        25992, '101.6 &#177; 3 дБ',
        '101-6-177-3-db',
        17910, 679, True, 0,
    ),
    (
        25993, '94 &#177; 3 дБ при 1 кГц, 0,01 мм, 0,01 Вт',
        '94-177-3-db-pry-1-khts-0-01-mm-0-01-vt',
        17912, 679, True, 0,
    ),
    (
        26082, '39.2 &#215; 14.4 &#215; 6',
        '39-2-215-14-4-215-6',
        16299, 355, True, 0,
    ),
    (
        26200, '22.8&#215;9.5&#215;22.7',
        '22-8-215-9-5-215-22-7',
        15985, 355, True, 0,
    ),
    (
        26210, '40.2 &#215; 16.1 &#215; 8.3',
        '40-2-215-16-1-215-8-3',
        16300, 355, True, 0,
    ),
    (
        26212, '30 &#215; 30',
        '30-215-30',
        15898, 355, True, 0,
    ),
    (
        26216, '37.5 х 6.5 &#215; 6.5',
        '37-5-kh-6-5-215-6-5',
        16186, 355, True, 0,
    ),
    (
        26218, 'До 24 годин (залежить від гучності та контенту) + 6 годин у режимі Playtime Boost &#8212; музика без перерви.',
        'do-24-hodyn-zalezhyt-vid-huchnosti-ta-kontentu-6-hodyn-u-rezhymi-playtime-boost-8212-muzyka-bez-perervy',
        21166, 507, True, 0,
    ),
    (
        26272, 'Qualcomm Snapdragon&#174; 7 Gen 4 Mobile Platform',
        'qualcomm-snapdragon-174-7-gen-4-mobile-platform',
        18099, 196, True, 0,
    ),
    (
        26313, '6 кнопок (ліва, права, середня кнопка на коліщатку прокручування, &#171;Назад&#187;, &#171;Вперед&#187;, кнопка DPI)',
        '6-knopok-liva-prava-serednya-knopka-na-kolishchatku-prokruchuvannya-171-nazad-187-171-vpered-187-knopka-dpi',
        19252, 705, True, 0,
    ),
    (
        26317, '-44 дБ &#177; 3 дБ дБ',
        '44-db-177-3-db-db',
        18545, 679, True, 0,
    ),
    (
        26318, '&#8722;42 дБ',
        '8722-42-db',
        18546, 679, True, 0,
    ),
    (
        26347, 'XOS 16, Powered by Android&#8482; 16',
        'xos-16-powered-by-android-8482-16',
        18364, 194, True, 0,
    ),
    (
        26388, 'Keep&apos;n&apos;box',
        'keep-apos-n-apos-box',
        14154, 540, True, 0,
    ),
    (
        26479, '20&#8211;16000 Гц',
        '20-8211-16000-hts',
        19329, 676, True, 0,
    ),
    (
        26480, '20 &#8211; 16000 Гц',
        '20-8211-16000-hts',
        19341, 676, True, 0,
    ),
    (
        26481, '50&#8211;8000 Гц',
        '50-8211-8000-hts',
        19340, 676, True, 0,
    ),
    (
        26482, '100 Гц &#8211; 10 кГц',
        '100-hts-8211-10-khts',
        19339, 676, True, 0,
    ),
    (
        26483, '100&#8211;16000 Гц',
        '100-8211-16000-hts',
        19334, 676, True, 0,
    ),
    (
        26484, '100&#8211;10000 Гц',
        '100-8211-10000-hts',
        19343, 676, True, 0,
    ),
    (
        26485, '20 Гц &#8211; 8 кГц',
        '20-hts-8211-8-khts',
        19342, 676, True, 0,
    ),
    (
        26486, '100 Гц &#8212; 18 кГц',
        '100-hts-8212-18-khts',
        19351, 676, True, 0,
    ),
    (
        26489, '20 &#8211; 10000 Гц',
        '20-8211-10000-hts',
        19350, 676, True, 0,
    ),
    (
        26493, 'A2DP, AVRCP, HFP / SBC, AAC, aptX&#8482;',
        'a2dp-avrcp-hfp-sbc-aac-aptx-8482',
        19613, 724, True, 0,
    ),
    (
        26571, '02:37 (&#916;T=55°С)',
        '02-37-916-t-55-s',
        21527, 764, True, 0,
    ),
    (
        26572, '01:38 (&#916;T=55°С)',
        '01-38-916-t-55-s',
        21526, 764, True, 0,
    ),
    (
        26573, '03:05 (&#916;T=65°С)',
        '03-05-916-t-65-s',
        21534, 764, True, 0,
    ),
    (
        26574, '00:29 (&#916;T=55°С)',
        '00-29-916-t-55-s',
        21514, 764, True, 0,
    ),
    (
        26575, '04:42 (&#916;T=55°С)',
        '04-42-916-t-55-s',
        21518, 764, True, 0,
    ),
    (
        26576, '04:54 (&#916;T=55°С)',
        '04-54-916-t-55-s',
        21519, 764, True, 0,
    ),
    (
        26577, '02:31 (&#916;T=55°С)',
        '02-31-916-t-55-s',
        21520, 764, True, 0,
    ),
    (
        26578, '03:55 (&#916;T=65°С)',
        '03-55-916-t-65-s',
        21521, 764, True, 0,
    ),
    (
        26579, '01:55 (&#916;T=65°С)',
        '01-55-916-t-65-s',
        21528, 764, True, 0,
    ),
    (
        26580, '02:37 (&#916;T=60°С)',
        '02-37-916-t-60-s',
        21532, 764, True, 0,
    ),
    (
        26581, '02:01 (&#916;T=55°С)',
        '02-01-916-t-55-s',
        21533, 764, True, 0,
    ),
    (
        26785, '1200&#8230;.2100 х 800 х 800',
        '1200-8230-2100-kh-800-kh-800',
        20378, 355, True, 0,
    ),
    (
        26786, 'G1/2&#8221;',
        'g1-2-8221',
        21446, 825, True, 0,
    ),
    (
        26787, 'G1/2&#8221;',
        'g1-2-8221',
        21444, 824, True, 0,
    ),
    (
        26792, '2400 МГц &#8211; 2483,5 МГц',
        '2400-mhts-8211-2483-5-mhts',
        19993, 676, True, 0,
    ),
    (
        26793, '90 Гц &#8211; 20 кГц',
        '90-hts-8211-20-khts',
        19995, 676, True, 0,
    ),
    (
        26868, 'Пилосос без мішка для пилу серії 1000 &#8211; XB1111, XB1112, XB1142, XB1012, XB1042',
        'pylosos-bez-mishka-dlya-pylu-seriyi-1000-8211-xb1111-xb1112-xb1142-xb1012-xb1042',
        19295, 184, True, 0,
    ),
    (
        27042, '3 години (при 12 &#8211; 20 В / 3 A); Лише 10 хвилин зарядки забезпечують до 150 хвилин відтворення музики.',
        '3-hodyny-pry-12-8211-20-v-3-a-lyshe-10-khvylyn-zaryadky-zabezpechuyut-do-150-khvylyn-vidtvorennya-muzyky',
        18257, 691, True, 0,
    ),
    (
        27049, 'SBC, AAC, aptX&#8482;',
        'sbc-aac-aptx-8482',
        20294, 783, True, 0,
    ),
    (
        27053, 'apt-X &#174;, apt-X &#174; LL, AAC, SBC',
        'apt-x-174-apt-x-174-ll-aac-sbc',
        20289, 783, True, 0,
    ),
    (
        27071, '170 &#8451;, 190 &#8451;, 210 &#8451;',
        '170-8451-190-8451-210-8451',
        19822, 736, True, 0,
    ),
]

# ── B. 54 safe updates: (id, attribute_id, original, decoded, orig_slug, new_slug) ──
SAFE_UPDATES = [
    (
        21857, 864,
        '2200 (1170&#8230;.2950)',
        '2200 (1170….2950)',
        '2200-1170-8230-2950',
        '2200-1170-2950',
    ),
    (
        21862, 864,
        '2600 (1170&#8230;.2950)',
        '2600 (1170….2950)',
        '2600-1170-8230-2950',
        '2600-1170-2950',
    ),
    (
        22165, 864,
        '3300 (1290&#8230;3780)',
        '3300 (1290…3780)',
        '3300-1290-8230-3780',
        '3300-1290-3780',
    ),
    (
        23557, 1095,
        '2500 (910&#8230;2990)',
        '2500 (910…2990)',
        '2500-910-8230-2990',
        '2500-910-2990',
    ),
    (
        23562, 1095,
        '2900 (910&#8230;2990)',
        '2900 (910…2990)',
        '2900-910-8230-2990',
        '2900-910-2990',
    ),
    (
        23565, 1095,
        '3500 (1060&#8230;4040)',
        '3500 (1060…4040)',
        '3500-1060-8230-4040',
        '3500-1060-4040',
    ),
    (
        23580, 1097,
        '777&#215;250&#215;201',
        '777×250×201',
        '777-215-250-215-201',
        '777-250-201',
    ),
    (
        23582, 1097,
        '698&#215;255&#215;190',
        '698×255×190',
        '698-215-255-215-190',
        '698-255-190',
    ),
    (
        23589, 1098,
        '712&#215;276&#215;459',
        '712×276×459',
        '712-215-276-215-459',
        '712-276-459',
    ),
    (
        23590, 1098,
        '777&#215;290x498',
        '777×290x498',
        '777-215-290x498',
        '777-290x498',
    ),
    (
        23591, 1098,
        '777&#215;290&#215;498',
        '777×290×498',
        '777-215-290-215-498',
        '777-290-498',
    ),
    (
        23634, 1106,
        '+15&#8230;+43 / -7&#8230;+24',
        '+15…+43 / -7…+24',
        '15-8230-43-7-8230-24',
        '15-43-7-24',
    ),
    (
        23635, 1106,
        '0&#8230;+50 / -15&#8230;+24',
        '0…+50 / -15…+24',
        '0-8230-50-15-8230-24',
        '0-50-15-24',
    ),
    (
        23636, 1106,
        '-15&#8230;+50 / -20&#8230;+24',
        '-15…+50 / -20…+24',
        '15-8230-50-20-8230-24',
        '15-50-20-24',
    ),
    (
        23637, 1106,
        '-15&#8230;+53 / -20&#8230;+24',
        '-15…+53 / -20…+24',
        '15-8230-53-20-8230-24',
        '15-53-20-24',
    ),
    (
        23638, 1106,
        '-15&#8230;+50 / -15&#8230;+24',
        '-15…+50 / -15…+24',
        '15-8230-50-15-8230-24',
        '15-50-15-24',
    ),
    (
        23669, 1110,
        '840&#215;315&#215;260',
        '840×315×260',
        '840-215-315-215-260',
        '840-315-260',
    ),
    (
        23671, 1110,
        '764&#215;325&#215;257',
        '764×325×257',
        '764-215-325-215-257',
        '764-325-257',
    ),
    (
        23678, 1111,
        '765&#215;310&#215;481',
        '765×310×481',
        '765-215-310-215-481',
        '765-310-481',
    ),
    (
        23679, 1111,
        '818&#215;325x520',
        '818×325x520',
        '818-215-325x520',
        '818-325x520',
    ),
    (
        23680, 1111,
        '818&#215;325&#215;515',
        '818×325×515',
        '818-215-325-215-515',
        '818-325-515',
    ),
    (
        23718, 1117,
        '3&#215;1.0;2&#215;0.75',
        '3×1.0;2×0.75',
        '3-215-1-0-2-215-0-75',
        '3-1-0-2-0-75',
    ),
    (
        23719, 1117,
        '4&#215;1,5',
        '4×1,5',
        '4-215-1-5',
        '4-1-5',
    ),
    (
        23721, 1117,
        '4&#215;0.75',
        '4×0.75',
        '4-215-0-75',
        '4-0-75',
    ),
    (
        23722, 1117,
        '5 &#215; 1.5 (х2)',
        '5 × 1.5 (х2)',
        '5-215-1-5-kh2',
        '5-1-5-kh2',
    ),
    (
        23723, 1117,
        '5&#215;1.5',
        '5×1.5',
        '5-215-1-5',
        '5-1-5',
    ),
    (
        24002, 221,
        'Windows XP &#8211; Windows 10, MAC OS, Linux, Android, iOS',
        'Windows XP – Windows 10, MAC OS, Linux, Android, iOS',
        'windows-xp-8211-windows-10-mac-os-linux-android-ios',
        'windows-xp-windows-10-mac-os-linux-android-ios',
    ),
    (
        24212, 1183,
        'A4, B5, A5, Executive, конверти (COM10, Monarch, DL, B5, C5), LTR, LGL, Statement, формати, які визначаються користувачем: ширина 76 &#215; 216 мм; довжина 127 &#215; 356 мм.',
        'A4, B5, A5, Executive, конверти (COM10, Monarch, DL, B5, C5), LTR, LGL, Statement, формати, які визначаються користувачем: ширина 76 × 216 мм; довжина 127 × 356 мм.',
        'a4-b5-a5-executive-konverty-com10-monarch-dl-b5-c5-ltr-lgl-statement-formaty-yaki-vyznachayutsya-korystuvachem-shyryna-76-215-216-mm-dovzhyna-127-215-356-mm',
        'a4-b5-a5-executive-konverty-com10-monarch-dl-b5-c5-ltr-lgl-statement-formaty-yaki-vyznachayutsya-korystuvachem-shyryna-76-216-mm-dovzhyna-127-356-mm',
    ),
    (
        24253, 1188,
        '+17&#8230;+32 / 0&#8230;+30',
        '+17…+32 / 0…+30',
        '17-8230-32-0-8230-30',
        '17-32-0-30',
    ),
    (
        24254, 1188,
        '+17&#8230;+32 / 0&#8230;+27',
        '+17…+32 / 0…+27',
        '17-8230-32-0-8230-27',
        '17-32-0-27',
    ),
    (
        24255, 1188,
        '+16&#8230;+32 / 0&#8230;+30',
        '+16…+32 / 0…+30',
        '16-8230-32-0-8230-30',
        '16-32-0-30',
    ),
    (
        25972, 355,
        '101&#215;64&#215;16.9',
        '101×64×16.9',
        '101-215-64-215-16-9',
        '101-64-16-9',
    ),
    (
        25981, 676,
        '20 Гц &#8211; 20 кГц (режим Bluetooth); 20 Гц &#8211; 40  кГц (режим AUX)',
        '20 Гц – 20 кГц (режим Bluetooth); 20 Гц – 40  кГц (режим AUX)',
        '20-hts-8211-20-khts-rezhym-bluetooth-20-hts-8211-40-khts-rezhym-aux',
        '20-hts-20-khts-rezhym-bluetooth-20-hts-40-khts-rezhym-aux',
    ),
    (
        25983, 676,
        '10 Гц  &#8211; 24 кГц',
        '10 Гц  – 24 кГц',
        '10-hts-8211-24-khts',
        '10-hts-24-khts',
    ),
    (
        25985, 676,
        '18&#8211;22000 Гц',
        '18–22000 Гц',
        '18-8211-22000-hts',
        '18-22000-hts',
    ),
    (
        26002, 274,
        'NVIDIA GeForce RTX&#8482; 5050',
        'NVIDIA GeForce RTX™ 5050',
        'nvidia-geforce-rtx-8482-5050',
        'nvidia-geforce-rtx-5050',
    ),
    (
        26003, 274,
        'Intel&#174; Graphics',
        'Intel® Graphics',
        'intel-174-graphics',
        'intel-graphics',
    ),
    (
        26004, 196,
        'Intel&#174; Core&#8482; 3 Processor 100U',
        'Intel® Core™ 3 Processor 100U',
        'intel-174-core-8482-3-processor-100u',
        'intel-core-3-processor-100u',
    ),
    (
        26198, 355,
        '16.7 &#215; 40.6 &#215; 16.7',
        '16.7 × 40.6 × 16.7',
        '16-7-215-40-6-215-16-7',
        '16-7-40-6-16-7',
    ),
    (
        26270, 196,
        '&#945;7 AI Processor 4K Gen8',
        'α7 AI Processor 4K Gen8',
        '945-7-ai-processor-4k-gen8',
        '7-ai-processor-4k-gen8',
    ),
    (
        26277, 196,
        '&#945;7 AI 4K Gen9',
        'α7 AI 4K Gen9',
        '945-7-ai-4k-gen9',
        '7-ai-4k-gen9',
    ),
    (
        26281, 196,
        '&#945;7 AI 4K Gen8',
        'α7 AI 4K Gen8',
        '945-7-ai-4k-gen8',
        '7-ai-4k-gen8',
    ),
    (
        26286, 196,
        '&#945;11 AI Processor 4K',
        'α11 AI Processor 4K',
        '945-11-ai-processor-4k',
        '11-ai-processor-4k',
    ),
    (
        26287, 196,
        '&#945;8 AI 4K Gen3',
        'α8 AI 4K Gen3',
        '945-8-ai-4k-gen3',
        '8-ai-4k-gen3',
    ),
    (
        26488, 676,
        '100  &#8211; 8000 Гц',
        '100  – 8000 Гц',
        '100-8211-8000-hts',
        '100-8000-hts',
    ),
    (
        26814, 1447,
        '178&#186;',
        '178º',
        '178-186',
        '178',
    ),
    (
        26824, 1449,
        '&#177;0,1',
        '±0,1',
        '177-0-1',
        '0-1',
    ),
    (
        26825, 1449,
        '&#177;0,01',
        '±0,01',
        '177-0-01',
        '0-01',
    ),
    (
        27052, 783,
        'SBC, AAC, AptX&#8482;, AptX&#8482; Low Latency',
        'SBC, AAC, AptX™, AptX™ Low Latency',
        'sbc-aac-aptx-8482-aptx-8482-low-latency',
        'sbc-aac-aptx-aptx-low-latency',
    ),
    (
        27120, 1512,
        '585 &#215; 488 &#215; 134',
        '585 × 488 × 134',
        '585-215-488-215-134',
        '585-488-134',
    ),
    (
        27121, 1512,
        '505 &#215; 815 &#215; 120',
        '505 × 815 × 120',
        '505-215-815-215-120',
        '505-815-120',
    ),
    (
        27122, 1512,
        '435 х 620&#215;140',
        '435 х 620×140',
        '435-kh-620-215-140',
        '435-kh-620-140',
    ),
    (
        27249, 187,
        '4K 3840 &#215; 2160 60 Гц',
        '4K 3840 × 2160 60 Гц',
        '4k-3840-215-2160-60-hts',
        '4k-3840-2160-60-hts',
    ),
    (
        27253, 187,
        '4K 3840 &#215; 2160 30 Гц',
        '4K 3840 × 2160 30 Гц',
        '4k-3840-215-2160-30-hts',
        '4k-3840-2160-30-hts',
    ),
]

# ── C. 51 attribute_value_mappings snapshots ──────────────────────────────
MAPPING_SNAPSHOTS = [
    (74464, 25982, 17806, 53290, True, None),
    (74466, 25984, 17795, 53292, True, None),
    (74468, 25986, 17794, 53294, True, None),
    (74469, 25987, 17808, 53295, True, None),
    (74474, 25990, 17885, 53298, True, None),
    (74475, 25991, 17895, 53299, True, None),
    (74476, 25992, 17910, 53300, True, None),
    (74477, 25993, 17912, 53301, True, None),
    (74640, 26082, 16299, 53406, True, None),
    (74758, 26200, 15985, 53524, True, None),
    (74768, 26210, 16300, 53534, True, None),
    (74770, 26212, 15898, 53536, True, None),
    (74774, 26216, 16186, 53540, True, None),
    (74777, 26218, 21166, 53541, True, None),
    (74847, 26272, 18099, 53576, True, None),
    (74912, 26313, 19252, 53613, True, None),
    (74919, 26317, 18545, 53615, True, None),
    (74920, 26318, 18546, 53616, True, None),
    (74971, 26347, 18364, 53647, True, None),
    (75024, 26388, 14154, 53661, True, None),
    (75132, 26479, 19329, 53709, True, None),
    (75133, 26480, 19341, 53710, True, None),
    (75134, 26481, 19340, 53711, True, None),
    (75135, 26482, 19339, 53712, True, None),
    (75136, 26483, 19334, 53713, True, None),
    (75137, 26484, 19343, 53714, True, None),
    (75138, 26485, 19342, 53715, True, None),
    (75139, 26486, 19351, 53716, True, None),
    (75142, 26489, 19350, 53719, True, None),
    (75146, 26493, 19613, 53721, True, None),
    (75263, 26571, 21527, 53768, True, None),
    (75264, 26572, 21526, 53769, True, None),
    (75265, 26573, 21534, 53770, True, None),
    (75266, 26574, 21514, 53771, True, None),
    (75267, 26575, 21518, 53772, True, None),
    (75268, 26576, 21519, 53773, True, None),
    (75269, 26577, 21520, 53774, True, None),
    (75270, 26578, 21521, 53775, True, None),
    (75271, 26579, 21528, 53776, True, None),
    (75272, 26580, 21532, 53777, True, None),
    (75273, 26581, 21533, 53778, True, None),
    (75500, 26785, 20378, 54002, True, None),
    (75501, 26786, 21446, 54003, True, None),
    (75502, 26787, 21444, 54004, True, None),
    (75507, 26792, 19993, 54005, True, None),
    (75508, 26793, 19995, 54006, True, None),
    (75605, 26868, 19295, 54024, True, None),
    (75811, 27042, 18257, 54076, True, None),
    (75818, 27049, 20294, 54079, True, None),
    (75822, 27053, 20289, 54083, True, None),
    (75849, 27071, 19822, 54096, True, None),
]

# ══ TABLE SHAPES (verified against the live schema) ═══════════════════════════
# attribute_values:        attribute_id, value, slug, sort, is_active, id, created_at, updated_at
# attribute_value_mappings: id, supplier_attribute_value_id, attribute_value_id,
#                           is_active, created_by_user_id, created_at, updated_at
#
# Only the columns this migration actually touches are snapshotted.  created_at /
# updated_at are intentionally NOT restored byte-for-byte: they are bookkeeping
# timestamps with no semantic meaning, and restoring them would require freezing
# wall-clock values.  Every semantic column is preserved exactly.

# References that must be absent from the duplicates.  The audit measured zero,
# but the migration fails loudly rather than deleting a row that is still in use.
_FK_TABLES = (
    ("product_attributes", "attribute_value_id"),
    ("channel_value_mappings", "internal_value_id"),
    ("category_attribute_values", "attribute_value_id"),
)


def _fail(msg):
    raise RuntimeError("060 aborts: " + msg)


def _fetch_one(conn, sql, params, label):
    row = conn.execute(sa.text(sql), params).mappings().first()
    if row is None:
        _fail("%s: expected row is missing (%s)" % (label, params))
    return row


def _assert_no_foreign_refs(conn, dup_ids):
    """The duplicates must not be referenced anywhere else."""
    for table, column in _FK_TABLES:
        n = conn.execute(
            sa.text("SELECT count(*) AS n FROM %s WHERE %s = ANY(:ids)" % (table, column)),
            {"ids": list(dup_ids)},
        ).mappings().first()["n"]
        if n:
            _fail("unexpected %d reference(s) to the duplicate rows in %s.%s; "
                  "re-audit before migrating" % (n, table, column))


def _assert_preconditions(conn):
    """Verify the exact audited state before touching anything."""
    problems = []

    for (dup_id, dup_value, dup_slug, keep_id, attribute_id, is_active, sort) in COLLISIONS:
        dup = _fetch_one(
            conn,
            "SELECT attribute_id, value, slug, sort, is_active FROM attribute_values WHERE id = :i",
            {"i": dup_id}, "duplicate %d" % dup_id)
        if dup["attribute_id"] != attribute_id:
            problems.append("dup %d: attribute_id %s != %s" % (dup_id, dup["attribute_id"], attribute_id))
        if dup["value"] != dup_value:
            problems.append("dup %d: value changed since the audit" % dup_id)
        if dup["slug"] != dup_slug:
            problems.append("dup %d: slug changed since the audit" % dup_id)
        if dup["is_active"] != is_active or dup["sort"] != sort:
            problems.append("dup %d: is_active/sort changed since the audit" % dup_id)

        keep = _fetch_one(
            conn, "SELECT attribute_id, value FROM attribute_values WHERE id = :i",
            {"i": keep_id}, "keep %d" % keep_id)
        if keep["attribute_id"] != attribute_id:
            problems.append("keep %d: attribute_id %s != %s" % (keep_id, keep["attribute_id"], attribute_id))
        if keep["value"] == dup_value:
            problems.append("keep %d: is not a decoded value" % keep_id)

    for (av_id, attribute_id, orig, decoded, orig_slug, new_slug) in SAFE_UPDATES:
        row = _fetch_one(
            conn, "SELECT attribute_id, value, slug FROM attribute_values WHERE id = :i",
            {"i": av_id}, "safe row %d" % av_id)
        if row["attribute_id"] != attribute_id:
            problems.append("safe %d: attribute_id changed since the audit" % av_id)
        if row["value"] != orig:
            problems.append("safe %d: value changed since the audit" % av_id)
        if row["slug"] != orig_slug:
            problems.append("safe %d: slug changed since the audit" % av_id)
        if orig == decoded:
            problems.append("safe %d: decoding is a no-op, re-audit" % av_id)
        if new_slug == orig_slug:
            problems.append("safe %d: slug regeneration expected to change the slug" % av_id)

    dup_ids = set(c[0] for c in COLLISIONS)
    keep_ids = set(c[3] for c in COLLISIONS)
    safe_ids = set(s[0] for s in SAFE_UPDATES)
    if dup_ids & keep_ids:
        _fail("a row appears both as a duplicate and as a keep row")
    if dup_ids & safe_ids:
        _fail("a row appears both as a duplicate and as a safe update")
    if len(dup_ids) != len(COLLISIONS) or len(safe_ids) != len(SAFE_UPDATES):
        _fail("duplicate ids inside the embedded dataset")
    if len(MAPPING_SNAPSHOTS) != len(COLLISIONS):
        _fail("mapping snapshot count does not match the collision count")

    for (mid, dup_id, keep_id, sav, is_active, created_by) in MAPPING_SNAPSHOTS:
        row = _fetch_one(
            conn,
            "SELECT attribute_value_id, supplier_attribute_value_id, is_active, "
            "created_by_user_id FROM attribute_value_mappings WHERE id = :i",
            {"i": mid}, "mapping %d" % mid)
        if row["attribute_value_id"] != dup_id:
            problems.append("mapping %d: no longer points at duplicate %d" % (mid, dup_id))
        if (row["supplier_attribute_value_id"] != sav or row["is_active"] != is_active
                or row["created_by_user_id"] != created_by):
            problems.append("mapping %d: snapshot column changed since the audit" % mid)

    _assert_no_foreign_refs(conn, sorted(dup_ids))

    if problems:
        raise RuntimeError(
            "060 aborts - the database no longer matches the audited state:\n  - "
            + "\n  - ".join(problems))


def upgrade():
    conn = op.get_bind()
    _assert_preconditions(conn)

    # -- STEP 1: repoint mapping rows duplicate -> keep ----------------------
    # Must precede the DELETE: the FK is ON DELETE NO ACTION.
    for (mid, dup_id, keep_id, _sav, _active, _by) in MAPPING_SNAPSHOTS:
        conn.execute(
            sa.text(
                "UPDATE attribute_value_mappings "
                "SET attribute_value_id = :keep, updated_at = NOW() "
                "WHERE id = :mid AND attribute_value_id = :dup"
            ),
            {"keep": keep_id, "mid": mid, "dup": dup_id},
        )

    still = conn.execute(
        sa.text("SELECT count(*) AS n FROM attribute_value_mappings "
                "WHERE attribute_value_id = ANY(:ids)"),
        {"ids": [c[0] for c in COLLISIONS]},
    ).mappings().first()["n"]
    if still:
        _fail("%d mapping row(s) still reference a duplicate after repointing" % still)

    # -- STEP 2: delete the duplicate attribute_values rows -----------------
    for (dup_id, _value, _slug, _keep, _attr, _active, _sort) in COLLISIONS:
        conn.execute(sa.text("DELETE FROM attribute_values WHERE id = :i"), {"i": dup_id})

    # -- STEP 3: decode the 54 safe rows (only after the deletes) -----------
    for (av_id, _attr, _orig, decoded, _orig_slug, new_slug) in SAFE_UPDATES:
        clash = conn.execute(
            sa.text(
                "SELECT id FROM attribute_values "
                "WHERE attribute_id = (SELECT attribute_id FROM attribute_values WHERE id = :i) "
                "  AND lower(TRIM(BOTH FROM value)) = lower(TRIM(BOTH FROM :d)) "
                "  AND id <> :i"
            ),
            {"i": av_id, "d": decoded},
        ).mappings().first()
        if clash is not None:
            _fail("decoded value for %d would collide with row %s" % (av_id, clash["id"]))

        conn.execute(
            sa.text(
                "UPDATE attribute_values "
                "SET value = :d, slug = :s, updated_at = NOW() WHERE id = :i"
            ),
            {"d": decoded, "s": new_slug, "i": av_id},
        )


def downgrade():
    conn = op.get_bind()

    # -- 1. restore the 54 safe rows to their original text and slugs --------
    problems = []
    for (av_id, _attr, orig, decoded, orig_slug, new_slug) in SAFE_UPDATES:
        row = _fetch_one(
            conn, "SELECT value, slug FROM attribute_values WHERE id = :i",
            {"i": av_id}, "safe row %d" % av_id)
        if row["value"] != decoded:
            problems.append("safe %d: value is not the decoded text" % av_id)
        if row["slug"] != new_slug:
            problems.append("safe %d: slug is not the regenerated slug" % av_id)
    if problems:
        raise RuntimeError(
            "060 downgrade aborts - rows changed since upgrade:\n  - "
            + "\n  - ".join(problems))

    for (av_id, _attr, orig, _decoded, orig_slug, _new_slug) in SAFE_UPDATES:
        conn.execute(
            sa.text(
                "UPDATE attribute_values "
                "SET value = :o, slug = :s, updated_at = NOW() WHERE id = :i"
            ),
            {"o": orig, "s": orig_slug, "i": av_id},
        )

    # -- 2. re-insert the deleted duplicate rows, exactly as they were ------
    # The id sequence is left alone: supplying the original id is what makes the
    # restore exact, and the sequence is already past these values.
    for (dup_id, value, slug, keep_id, attribute_id, is_active, sort) in COLLISIONS:
        exists = conn.execute(
            sa.text("SELECT 1 FROM attribute_values WHERE id = :i"), {"i": dup_id}
        ).mappings().first()
        if exists:
            _fail("duplicate row %d still exists; downgrade would duplicate it" % dup_id)

        conn.execute(
            sa.text(
                "INSERT INTO attribute_values "
                "(id, attribute_id, value, slug, sort, is_active, created_at, updated_at) "
                "VALUES (:i, :a, :v, :s, :sort, :act, NOW(), NOW())"
            ),
            {"i": dup_id, "a": attribute_id, "v": value, "s": slug,
             "sort": sort, "act": is_active},
        )

        clash = conn.execute(
            sa.text(
                "SELECT id FROM attribute_values "
                "WHERE attribute_id = :a AND lower(TRIM(BOTH FROM value)) = "
                "      lower(TRIM(BOTH FROM :v)) AND id <> :i"
            ),
            {"a": attribute_id, "v": value, "i": dup_id},
        ).mappings().first()
        if clash is not None:
            _fail("restoring duplicate %d would collide with %s" % (dup_id, clash["id"]))

    # -- 3. point the mapping rows back at their original duplicates ---------
    for (mid, dup_id, keep_id, _sav, _active, _by) in MAPPING_SNAPSHOTS:
        row = _fetch_one(
            conn, "SELECT attribute_value_id FROM attribute_value_mappings WHERE id = :i",
            {"i": mid}, "mapping %d" % mid)
        if row["attribute_value_id"] != keep_id:
            _fail("mapping %d: expected keep id %d, found %s"
                  % (mid, keep_id, row["attribute_value_id"]))
        conn.execute(
            sa.text(
                "UPDATE attribute_value_mappings "
                "SET attribute_value_id = :dup, updated_at = NOW() "
                "WHERE id = :mid AND attribute_value_id = :keep"
            ),
            {"dup": dup_id, "mid": mid, "keep": keep_id},
        )
