# Decode the Storm | Controller review

The revised controller scored **669.45** on the four public maps, up **41.11** from the working controller in commit `639777b`. It won **33 of 42** comparisons on generated maps reserved until the code was frozen. No organizer-private scenario was available. Competitor scores and the judges’ video marks remain unknown.

## Public results

| Map | Previous | Revised | Change | Delivered | On time |
|---|---:|---:|---:|---:|---:|
| Valley Ops | 627.23 | 710.72 | +83.49 | 92/145 | 85 |
| Gale Corridor | 665.66 | 705.65 | +39.99 | 101/155 | 96 |
| Cold Chain Surge | 682.19 | 680.69 | −1.50 | 108/160 | 96 |
| Frontier Relay | 595.15 | 636.77 | +41.62 | 72/145 | 69 |
| **Round score** | **628.34** | **669.45** | **+41.11** | **373/605** | **346** |

The engine gives 70% weight to the average and 30% to the minimum within a set. The public average went from 642.56 to 683.46. The worst map improved from 595.15 to 636.77. The public change alone adds 4.11 points to the composite. The private set still determines 60% of the final ranking and the video determines 30%.

The public runs had zero crashes, no-fly hits, invalid actions or controller fallbacks. All three recon zones were scanned. Cold Chain illustrates why a raw count can mislead. Seven more packages arrived, but six of those additional deliveries were late by count. The delivery and efficiency components rose by 1.82 and 1.46, while priority- and freshness-weighted on-time points fell by 3.16 and early credit fell by 1.62.

## What changed

| Failure mode | Controller change | Evidence or trade-off |
|---|---|---|
| Each next leg began at an assumed target center. The engine allows service at the edge. | Carry forward the expected arrival point during insertion. On the actual approach, compare 16 positions inside the delivery or docking radius while preserving the arrival tick. | The geometry estimate alone lifted public scoring to 643.03. The final approach also checks speed, crosswind, bounds, storms and zones. |
| Cheap terminal hovering could displace a required hub trip. | Allow hovering to replace only an optional last return. | In an isolated check with 20 ticks left, the same drone heads toward a required pickup but can hover when finished. |
| A conservative estimate could send a loaded drone home through a storm even when dropping its cargo first was cheaper. | Recheck the remaining drops at forecast flight resolution, reducing weight at each delivery. Test alternate landings and enforce a reserve. Deliver reachable cargo even when repair removed its stop. | Valley Ops D02_H served two orders on time and reached H3 with 1.4 battery. The narrow margin is a real limitation. |
| A delivery immediately before a zone activated could trap the drone. | Check the remaining escape distance under forecast drift, and divert early when needed. | A validation case with four hits was fixed. Departing an already covered hub can still cost a hit. |
| Immediate pickup committed drones before compatible orders arrived. | Defer a flexible single pickup for up to four ticks from arrival of the order. Keep Critical jobs, tight deadlines and the last 40 ticks exempt. | This leaves room for a batch or another assignment before freshness starts falling. Waiting is not always beneficial. |

The controller retains the repository’s forecast model, fixed-seed route search, credit-aware draft and single-file interface. No map IDs, hidden orders, future arrivals or scenario-specific branches guide decisions. There are no external calls. The engine, supplied public scenarios, runner and Viewer source were left unchanged.

### Choices tested and rejected

- A three-Heavy fleet policy gave up an average 18.6 points per map in an early comparison on four public and 21 generated maps. The loss of faster couriers outweighed the gain on heavy-only work. The public drafts use four or five Scouts, three Runners and two Heavies.
- A more aggressive price for time improved the public score to 638.8 in an early trial but reduced the first generated set from about 602 to 581. Keeping more aircraft idle did not pay consistently.
- Rebuilding the whole assignment, replacing individual bookings, adding a separate pair search and steering drones toward hubs without their class produced inconsistent gains. An opportunistic handoff experiment gave no measured gain on the development comparison. The selected version uses intermediate charging and keeps the same carrier.
- The final selection prioritized the average, worst map and safety across several layouts. We did not switch policies based on the map name.

## Generalization

Each row below uses 21 scenarios with three seeds for each of seven families. These cover credit pressure, heavy cargo, pad shortages, rotating outages, long routes, recon and strong wind. Both controllers receive identical scenarios. The two development sets informed the selection. Only the last two sets were reserved for final testing.

| Set | Previous round | Revised round | Previous minimum | Revised minimum | Wins |
|---|---:|---:|---:|---:|---:|
| Training | 602.03 | 621.91 | 548.09 | 571.31 | 17/21 |
| Validation | 605.94 | 622.78 | 544.41 | 563.02 | 18/21 |
| Held-out fresh maps | 607.39 | 620.13 | 555.45 | 567.69 | 16/21 |
| Held-out burst demand | 542.60 | 566.78 | 469.84 | 504.64 | 17/21 |

The burst-demand set changes arrival timing, concentrates some jobs at one hub, groups destinations, shuffles hub ordering, varies pad counts and rotates wind. Both sets share a generator, so they cannot fully represent unknown judging conditions.

Across the 42 held-out maps, the mean paired improvement was **16.29** points, the median **17.77**, and the range **−12.83 to +60.58**. The new controller delivered 180 more orders, including 165 more on time. It found all 41 recon zones. The average gains came mainly from delivery value (+9.55) and on-time credit (+4.61), followed by efficiency (+1.49), safety (+0.60) and early bonus (+0.04).

The revised bot had zero crashes, zero invalid actions, zero fallbacks and two no-fly hits on these 42 maps. The previous version had six hits. Both remaining hits came from leaving a hub already covered by an active zone for a Critical order, on relay_9403 at tick 206 and heavy_11039 at tick 94. Each hit costs 6.25 safety points. A zero-hit constraint could also lose valuable deliveries.

The biggest held-out loss was 12.83 points on heavy_9403. The three fresh heavy maps averaged a 0.32-point decline, while the three burst-demand heavy maps improved by 29.55 on average. These samples are too small to conclude a fixed heavy-cargo mix is optimal.

## Checks and reproduction

The official checker passed the sandbox, fleet, timing and repeated-run determinism checks on all public maps. In that run, the highest initialization CPU time was 46.88 ms, total decision CPU was 3.10 seconds or less per map, and the slowest tick took 35.21 ms or less. Limits are 5 s, 30 s and 2 s respectively. Hardware and system load affect timing.

Six focused regression tests passed. Eleven extra stress runs covered corner destinations, a one-drone budget, all hubs dark, five storms, no orders and other extreme conditions. None caused a crash, no-fly hit, invalid command or fallback. The empty map scores zero by design. The all-heavy case completed only 27 of 201 orders. A draft made before the demand mix is revealed cannot adapt its fleet later.

From the repository root in PowerShell, the following commands reproduce the checks. The baseline export goes into a new local file for comparison. The benchmark script uses the supplied sandbox and score function, and builds additional maps in memory.

```powershell
py run.py --bot TEAM_CODE.py --check --all
py dev/test_regression.py
py dev/stress.py TEAM_CODE.py
git show 639777b:bot.py | Set-Content -Encoding utf8 base.py
py dev/compare.py base.py TEAM_CODE.py --suite public unseen shifted train validation --workers 4 --csv Map-comparisons.csv
```

The [comparison CSV](dev/results/Map-comparisons.csv) contains one row per controller and scenario, including component scores, safety counts, fallback count and timings. It covers 88 paired scenarios. The [11 stress cases](dev/results/stress.txt) and [official checker output](dev/results/precheck.txt) are recorded separately. See the [caption script](video/SCRIPT.md) for timings and the [replays](video/replays/) for the original frames.

## Submission

Use only the [single Python file](TEAM_CODE.py) under the assigned team code and the separate [four-minute video](video/Decode-the-Storm.mp4). The video uses written captions, original replay frames from the bundled Viewer, recorded telemetry, an illustrative geometry diagram and the actual comparison results. It has no voiceover. Review the AI credit and any organizer-specific upload requirements before submission.
