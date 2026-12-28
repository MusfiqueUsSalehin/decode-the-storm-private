# Decode the Storm | Four-minute caption script

Each section takes ten seconds. The film uses the supplied Viewer’s map rendering with the four saved replays in `video/replays`. The gold ring marks the selected drone. Battery and payload come from the recorded frame. The route diagram is illustrative. The film is silent and the captions include AI credit.

## Rebuilding the [finished video](Decode-the-Storm.mp4)

Edit [story.json](story.json) to change the captions or replay selections. The [renderer](render.cjs) uses Node.js, Playwright, Google Chrome and FFmpeg with the `libopenh264` encoder. These tools are only needed to rebuild the video. From the repository root, run the following commands with Chrome installed and FFmpeg on your path.

```sh
npm install --prefix video --no-save --no-package-lock playwright@1.62.1
node video/render.cjs
node video/render.cjs render
```

The first Node command writes 24 preview images. The second encodes the MP4. Both write to `video/build/` so the checked-in film stays intact.

## 00:00–00:10  Decode the Storm

Replay `our_valley.json`, ticks 51–83, drone `D02_H`.

A Heavy enters a storm with two parcels. Should it turn back now or deliver both and fly home lighter?

Follow D02_H in Valley Ops.

## 00:10–00:20  Drafting the fleet

Graphic showing the 1,000-credit fleet.

Two Heavies carry bulky loads. Three Runners handle medium orders. Scouts bring speed and wide sensors.

A third Heavy cost 18.6 points per map in an early 25-map test.

## 00:20–00:30  Time is worth points

Replay `our_valley.json`, ticks 0–34.

Critical orders count four times as much as Standard. Late deliveries in grace earn half value and lose deadline credit.

We subtract estimated time and energy costs from each route’s reward.

## 00:30–00:40  Replan every tick

Replay `our_gale.json`, ticks 61–94.

We try different stops for new orders, then remove and reassign a few uncollected jobs. We keep changes that raise estimated points.

A fixed seed makes the search repeatable.

## 00:40–00:50  Wait for a partner

Replay `our_valley.json`, ticks 8–37.

A flexible single order can wait up to four ticks for another parcel. This saves a flight when the two fit together.

Critical orders skip this wait.

## 00:50–01:00  Aim inside the circle

Graphic showing service geometry.

Among points we can reach this tick, we prefer one that shortens the next leg in the forecast wind.

Delivery and docking each have a radius.

## 01:00–01:10  Plan an exit

Replay `our_gale.json`, ticks 98–132.

We compare storm detours and check each flight segment against active zones. A warning can trigger an early exit.

Wind forecasts cover only 20 ticks.

## 01:10–01:20  Two orders in a storm

Replay `our_valley.json`, ticks 68–75, drone `D02_H`.

At tick 72, D02_H loads 9.3 kg at H2. The Critical parcel loses 3.3% of its original value per tick after pickup.

Freshness bottoms out at 35%.

## 01:20–01:30  Deliver or retreat?

Replay `our_valley.json`, ticks 75–86, drone `D02_H`.

We simulate the return with a lighter load. The Heavy delivers 6.3 kg at tick 85, two ticks before deadline.

Just 3 kg remain on board.

## 01:30–01:40  A second deadline

Replay `our_valley.json`, ticks 86–96, drone `D02_H`.

The Heavy continues east. At tick 93 it delivers the Urgent parcel with three ticks to spare.

It can now fly empty to a different hub.

## 01:40–01:50  A narrow return

Replay `our_valley.json`, ticks 96–116, drone `D02_H`.

D02_H reaches H3 with only 1.4 battery at tick 112. It starts charging one tick later.

A wind change could have erased that margin.

## 01:50–02:00  Six hidden orders

Replay `our_gale.json`, ticks 20–32, drone `D10_S`.

Scout D10_S sweeps its sensor past the recon center at tick 28. The scan reveals six jobs and starts their deadlines.

Hidden orders count even if we miss the scan.

## 02:00–02:10  One flight for three

Replay `our_gale.json`, ticks 35–45, drone `D02_H`.

At tick 41, D02_H picks up 11.8 kg of newly revealed cargo. A Runner could carry only 7.5 kg.

The Heavy can take all three parcels.

## 02:10–02:20  Three on-time drops

Replay `our_gale.json`, ticks 45–62, drone `D02_H`.

The Heavy delivers the Urgent parcel at tick 56 and the Critical parcels at 57 and 60.

Across the fleet, four of six hidden orders arrive on time.

## 02:20–02:30  An 866-unit delivery

Replay `our_frontier.json`, ticks 44–62, drone `D07_S`.

Scout D07_S loads a 3.6 kg Urgent parcel at H2 on tick 51. It heads for H3 to recharge en route.

The deadline is tick 84.

## 02:30–02:40  Charge just enough

Replay `our_frontier.json`, ticks 62–69, drone `D07_S`.

Four charging ticks at H3 raise the battery from 28.6 to 64.6. The Scout leaves before reaching its capacity of 85.

The same drone keeps the parcel.

## 02:40–02:50  Five ticks to spare

Replay `our_frontier.json`, ticks 69–89, drone `D07_S`.

D07_S delivers at tick 79 and returns to H3. Waiting for a full battery would have cost three more ticks.

This route uses an intermediate charging stop.

## 02:50–03:00  When H1 loses power

Replay `our_cold.json`, ticks 83–113.

At tick 90 the central hub stops charging. We compare the wait for power with the cost of reaching another hub.

Drones can still load and rest here.

## 03:00–03:10  More drops, fewer points

Replay `our_cold.json`, ticks 113–139.

During the outage, 20 of 22 deliveries arrive on time. Over the full map, seven more deliveries still cost us 1.50 points.

Deadline and early credit fell.

## 03:10–03:20  Public score up 41.11

Graphic showing the four public map results.

Each set counts 70% of the mean and 30% of the weakest map. Frontier Relay rose from 595.15 to 636.77.

The baseline is our previous working controller.

## 03:20–03:30  42 new maps

Graphic showing the two held-out groups.

We froze the code before testing. The second set adds clustered drops, uneven hub demand and bursts of new orders.

These are generated maps. The judging maps remain unseen.

## 03:30–03:40  Where we still lose

Replay `our_cold.json`, ticks 145–181.

We won 33 of 42 tests. There were two no-fly violations across those maps, but no crashes or invalid actions.

Heavy cargo and long routes still limit throughput.

## 03:40–03:50  AI and offline play

Replay `our_frontier.json`, ticks 183–215.

Claude Code and Codex helped develop and test the controller. Codex also prepared the captions and replay video.

The Python controller runs offline using visible information only.

## 03:50–04:00  669.45 public points

Replay `our_valley.json`, ticks 215–239.

We group compatible orders, aim for the next leg and check the battery after each drop.

Across four public maps, 373 deliveries and zero safety penalties.

## Reproduction notes

The reference for the results is the controller in commit `639777b`. See `../RESULTS.md` for details and the test commands. If the controller changes, re-export the replays and verify the timing, scores and captions again. Use the assigned filename for the submission. The contest permits captions or the team’s own voice.
