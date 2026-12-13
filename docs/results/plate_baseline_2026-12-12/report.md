# Plate baseline, 2026-12-12

Command: `python scripts/plate_baseline.py --date 2026-12-12 --reuse-crops`

62 labelled passes, 50 with a plate a human could read. 62 were matched to a vehicle track and 48 gave at least one crop that passed the quality gate (562 crops in total). All engines read the same crops. No threshold was changed after seeing results.

Exact, wrong and unreadable are shares of the human-readable passes and add up to 100 %.

![Outcome per engine](outcomes.png)

## Engines

| engine | passes | exact | wrong | unreadable | character accuracy on read plates |
|---|---|---|---|---|---|
| awiros | 50 | 29 (58.0%) | 12 (24.0%) | 9 (18.0%) | 96.3% |
| easyocr | 50 | 4 (8.0%) | 0 (0.0%) | 46 (92.0%) | 100.0% |
| easyocr_direct | 50 | 0 (0.0%) | 0 (0.0%) | 50 (100.0%) | n/a |
| easyocr_whole | 50 | 6 (12.0%) | 2 (4.0%) | 42 (84.0%) | 97.5% |

| engine | exact, 95 % interval | wrong, 95 % interval | correct when a plate is shown | single frames exact | ms per read |
|---|---|---|---|---|---|
| awiros | 44.2% to 70.6% | 14.3% to 37.4% | 70.7% | 55.6% | 171 (cpu) |
| easyocr | 3.2% to 18.8% | 0.0% to 7.1% | 100.0% | 2.0% | 17 (gpu) |
| easyocr_direct | 0.0% to 7.1% | 0.0% to 7.1% | n/a | 0.0% | 14 (gpu) |
| easyocr_whole | 5.6% to 23.8% | 1.1% to 13.5% | 75.0% | 3.1% | 12 (gpu) |

## Paired comparison (exact McNemar test)

| A | B | only A exact | only B exact | p |
|---|---|---|---|---|
| awiros | easyocr | 25 | 0 | 5.96e-08 |
| awiros | easyocr_direct | 29 | 0 | 3.73e-09 |
| awiros | easyocr_whole | 23 | 0 | 2.38e-07 |
| easyocr | easyocr_direct | 4 | 0 | 0.125 |
| easyocr | easyocr_whole | 0 | 2 | 0.5 |
| easyocr_direct | easyocr_whole | 0 | 6 | 0.0312 |

## Why plates were not read

| engine | reasons (human-readable passes) |
|---|---|
| awiros | invalid_format: 1, low_quality: 1, no_plate_box: 6, too_few_reads: 1 |
| easyocr | invalid_format: 24, low_quality: 1, no_plate_box: 6, no_reads: 3, too_few_reads: 12 |
| easyocr_direct | invalid_format: 30, low_quality: 1, no_plate_box: 6, too_few_reads: 13 |
| easyocr_whole | invalid_format: 24, low_quality: 1, no_plate_box: 6, no_reads: 1, too_few_reads: 10 |

## Plates a human could not read

| engine | passes | engine still showed a plate |
|---|---|---|
| awiros | 12 | 3 |
| easyocr | 12 | 0 |
| easyocr_direct | 12 | 0 |
| easyocr_whole | 12 | 0 |

## What if a plate not ending in four digits were withheld

Not applied above. Every labelled plate has four digits, so this set cannot show the cost for real plates with fewer.

| engine | passes | exact | wrong | unreadable | character accuracy on read plates |
|---|---|---|---|---|---|
| awiros | 50 | 29 (58.0%) | 2 (4.0%) | 19 (38.0%) | 99.4% |
| easyocr | 50 | 4 (8.0%) | 0 (0.0%) | 46 (92.0%) | 100.0% |
| easyocr_direct | 50 | 0 (0.0%) | 0 (0.0%) | 50 (100.0%) | n/a |
| easyocr_whole | 50 | 6 (12.0%) | 2 (4.0%) | 42 (84.0%) | 97.5% |

## Breakdowns

Plate width is the median width of the detected plate in pixels and stands in for distance.

### By camera

| camera | engine | passes | exact | wrong | unreadable | character accuracy on read plates |
|---|---|---|---|---|---|---|
| cam01 | awiros | 25 | 15 (60.0%) | 6 (24.0%) | 4 (16.0%) | 95.7% |
| cam01 | easyocr | 25 | 0 (0.0%) | 0 (0.0%) | 25 (100.0%) | n/a |
| cam01 | easyocr_direct | 25 | 0 (0.0%) | 0 (0.0%) | 25 (100.0%) | n/a |
| cam01 | easyocr_whole | 25 | 1 (4.0%) | 2 (8.0%) | 22 (88.0%) | 93.3% |
| cam03 | awiros | 25 | 14 (56.0%) | 6 (24.0%) | 5 (20.0%) | 96.9% |
| cam03 | easyocr | 25 | 4 (16.0%) | 0 (0.0%) | 21 (84.0%) | 100.0% |
| cam03 | easyocr_direct | 25 | 0 (0.0%) | 0 (0.0%) | 25 (100.0%) | n/a |
| cam03 | easyocr_whole | 25 | 5 (20.0%) | 0 (0.0%) | 20 (80.0%) | 100.0% |

### By category

| category | engine | passes | exact | wrong | unreadable | character accuracy on read plates |
|---|---|---|---|---|---|---|
| car | awiros | 36 | 27 (75.0%) | 6 (16.7%) | 3 (8.3%) | 97.3% |
| car | easyocr | 36 | 4 (11.1%) | 0 (0.0%) | 32 (88.9%) | 100.0% |
| car | easyocr_direct | 36 | 0 (0.0%) | 0 (0.0%) | 36 (100.0%) | n/a |
| car | easyocr_whole | 36 | 6 (16.7%) | 2 (5.6%) | 28 (77.8%) | 97.5% |
| truck | awiros | 2 | 2 (100.0%) | 0 (0.0%) | 0 (0.0%) | 100.0% |
| truck | easyocr | 2 | 0 (0.0%) | 0 (0.0%) | 2 (100.0%) | n/a |
| truck | easyocr_direct | 2 | 0 (0.0%) | 0 (0.0%) | 2 (100.0%) | n/a |
| truck | easyocr_whole | 2 | 0 (0.0%) | 0 (0.0%) | 2 (100.0%) | n/a |
| two_wheeler | awiros | 12 | 0 (0.0%) | 6 (50.0%) | 6 (50.0%) | 89.6% |
| two_wheeler | easyocr | 12 | 0 (0.0%) | 0 (0.0%) | 12 (100.0%) | n/a |
| two_wheeler | easyocr_direct | 12 | 0 (0.0%) | 0 (0.0%) | 12 (100.0%) | n/a |
| two_wheeler | easyocr_whole | 12 | 0 (0.0%) | 0 (0.0%) | 12 (100.0%) | n/a |

### By view

| view | engine | passes | exact | wrong | unreadable | character accuracy on read plates |
|---|---|---|---|---|---|---|
| front | awiros | 25 | 15 (60.0%) | 6 (24.0%) | 4 (16.0%) | 95.7% |
| front | easyocr | 25 | 0 (0.0%) | 0 (0.0%) | 25 (100.0%) | n/a |
| front | easyocr_direct | 25 | 0 (0.0%) | 0 (0.0%) | 25 (100.0%) | n/a |
| front | easyocr_whole | 25 | 1 (4.0%) | 2 (8.0%) | 22 (88.0%) | 93.3% |
| rear | awiros | 25 | 14 (56.0%) | 6 (24.0%) | 5 (20.0%) | 96.9% |
| rear | easyocr | 25 | 4 (16.0%) | 0 (0.0%) | 21 (84.0%) | 100.0% |
| rear | easyocr_direct | 25 | 0 (0.0%) | 0 (0.0%) | 25 (100.0%) | n/a |
| rear | easyocr_whole | 25 | 5 (20.0%) | 0 (0.0%) | 20 (80.0%) | 100.0% |

### By light

| light | engine | passes | exact | wrong | unreadable | character accuracy on read plates |
|---|---|---|---|---|---|---|
| day | awiros | 50 | 29 (58.0%) | 12 (24.0%) | 9 (18.0%) | 96.3% |
| day | easyocr | 50 | 4 (8.0%) | 0 (0.0%) | 46 (92.0%) | 100.0% |
| day | easyocr_direct | 50 | 0 (0.0%) | 0 (0.0%) | 50 (100.0%) | n/a |
| day | easyocr_whole | 50 | 6 (12.0%) | 2 (4.0%) | 42 (84.0%) | 97.5% |

### By plate width

| plate_width | engine | passes | exact | wrong | unreadable | character accuracy on read plates |
|---|---|---|---|---|---|---|
| 120-159 px | awiros | 5 | 4 (80.0%) | 0 (0.0%) | 1 (20.0%) | 100.0% |
| 120-159 px | easyocr | 5 | 1 (20.0%) | 0 (0.0%) | 4 (80.0%) | 100.0% |
| 120-159 px | easyocr_direct | 5 | 0 (0.0%) | 0 (0.0%) | 5 (100.0%) | n/a |
| 120-159 px | easyocr_whole | 5 | 1 (20.0%) | 0 (0.0%) | 4 (80.0%) | 100.0% |
| 60-89 px | awiros | 5 | 1 (20.0%) | 4 (80.0%) | 0 (0.0%) | 91.8% |
| 60-89 px | easyocr | 5 | 0 (0.0%) | 0 (0.0%) | 5 (100.0%) | n/a |
| 60-89 px | easyocr_direct | 5 | 0 (0.0%) | 0 (0.0%) | 5 (100.0%) | n/a |
| 60-89 px | easyocr_whole | 5 | 0 (0.0%) | 0 (0.0%) | 5 (100.0%) | n/a |
| 90-119 px | awiros | 6 | 5 (83.3%) | 1 (16.7%) | 0 (0.0%) | 98.3% |
| 90-119 px | easyocr | 6 | 1 (16.7%) | 0 (0.0%) | 5 (83.3%) | 100.0% |
| 90-119 px | easyocr_direct | 6 | 0 (0.0%) | 0 (0.0%) | 6 (100.0%) | n/a |
| 90-119 px | easyocr_whole | 6 | 1 (16.7%) | 0 (0.0%) | 5 (83.3%) | 100.0% |
| <60 px | awiros | 3 | 0 (0.0%) | 1 (33.3%) | 2 (66.7%) | 88.9% |
| <60 px | easyocr | 3 | 0 (0.0%) | 0 (0.0%) | 3 (100.0%) | n/a |
| <60 px | easyocr_direct | 3 | 0 (0.0%) | 0 (0.0%) | 3 (100.0%) | n/a |
| <60 px | easyocr_whole | 3 | 0 (0.0%) | 0 (0.0%) | 3 (100.0%) | n/a |
| >=160 px | awiros | 25 | 19 (76.0%) | 6 (24.0%) | 0 (0.0%) | 96.4% |
| >=160 px | easyocr | 25 | 2 (8.0%) | 0 (0.0%) | 23 (92.0%) | 100.0% |
| >=160 px | easyocr_direct | 25 | 0 (0.0%) | 0 (0.0%) | 25 (100.0%) | n/a |
| >=160 px | easyocr_whole | 25 | 4 (16.0%) | 2 (8.0%) | 19 (76.0%) | 96.7% |
| no plate found | awiros | 6 | 0 (0.0%) | 0 (0.0%) | 6 (100.0%) | n/a |
| no plate found | easyocr | 6 | 0 (0.0%) | 0 (0.0%) | 6 (100.0%) | n/a |
| no plate found | easyocr_direct | 6 | 0 (0.0%) | 0 (0.0%) | 6 (100.0%) | n/a |
| no plate found | easyocr_whole | 6 | 0 (0.0%) | 0 (0.0%) | 6 (100.0%) | n/a |
