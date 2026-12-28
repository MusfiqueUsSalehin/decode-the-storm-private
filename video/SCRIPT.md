# Decode the Storm: video script (draft)

Target length is about 4:30. The limit is 3 to 5 minutes. Read it in your own voice, or show the lines as captions. AI voiceovers are not allowed.

**Fill in before recording:** every `[BRACKET]` below. The credit line must be true for your team, so write that one yourselves.

---

## 1. Opening (0:00 to 0:20)

**Show:** Clip 1, starter bot and our bot side by side.

> Same map. Same storms. Two controllers.
>
> On the left is the starter bot. By tick one hundred, it has lost seven of its nine drones. On the right is ours. It has lost none.
>
> We are [TEAM NAME], and this is how it works.

## 2. Strategy and trade-offs (0:20 to 1:40)

**Show:** a simple slide with three boxes, **Forecast → Plan → Execute**. At "For our fleet", switch to the fleet table at the end of this file.

> Every tick, our controller forecasts, plans and executes.
>
> It uses the engine's own rules to predict wind, storms, no-fly zones and blackouts.
>
> Then every drone gets a list of stops. Each new order goes where it adds the most expected score. Then we pull a few orders out, put them back another way, and keep the change only if the total improves. A simple "nearest drone" rule can't see that two orders could share one trip.
>
> A Critical order is worth four times a Standard one. But drone time and battery have a price too, so a small order far away has to earn its trip.
>
> Before leaving a hub, a drone simulates the whole flight, and goes only if it can finish safely with battery to spare.
>
> For our fleet, we take four or five Scouts, three Runners and two Heavies, or fewer on a tight budget. We tested other mixes on twenty-five maps. Five Heavies and no Runners lost about fifty points a map. Five Runners and one Heavy gained about seven. But on twenty-one maps we had kept aside, it lost seven. So we kept the balanced fleet.

## 3. Replay walkthrough (1:40 to 2:55)

**Show:** Clip 2.

> Gale Corridor. This Heavy has just delivered an order. Before going home, it scans the recon zone and reveals six hidden orders. Within twenty ticks, one Runner has delivered two of them. Both are Critical, and both are on time.

**Show:** Clip 3.

> Later, this Scout loads a Critical order, but a storm blocks the straight line. It flies around, twenty-three percent further, never touches the storm, and still arrives on time.

**Show:** Clip 4.

> Frontier Relay. This drop is over seven hundred units away. The Scout slips past a surging storm, stops at hub three for one quick charge, and delivers with three ticks to spare.

**Show:** Clip 5.

> Cold Chain. Hub one loses power for forty-six ticks. The fleet still makes twenty-four deliveries during the blackout, twenty-three of them on time.
>
> But look at this Runner. It lands with four battery just as the power goes out, and it is stuck until the power returns. That is a real weakness, and we'll come back to it.

## 4. Generalization (2:55 to 3:45)

**Show:** the results table at the end of this file.

> Nothing in our code is written for one map. It reads the hubs, the budget and the hazards, and adapts.
>
> To check that, we generated our own maps: tight budgets, heavy cargo, few charging pads, blackouts and long distances. On twenty-one maps never used for tuning, the starter bot scores one hundred sixty-seven. Ours scores six hundred and two, with no crashes and no no-fly hits.
>
> Then we tried to break it, with a single drone, every hub dark at once, and no-fly zones on top of the hubs. Nothing crashed.
>
> Perishables lose value from the moment they are loaded, so the planner counts that loss in every plan.

## 5. Limitations and credit (3:45 to 4:30)

**Show:** a slide with the four weaknesses as short bullets, then your team names.

> It is not perfect. Only about a third of the heaviest Critical orders get delivered. Our drones never hand cargo to each other. The planner underestimates the risk of landing at a dark hub, like that Runner. And it can't predict surprise orders. When we let it see them early, as an experiment, it gained over twenty points a map on average.
>
> For credit: we used Claude Code, an AI coding assistant, to write, test and tune this controller. Our team [WHAT YOUR TEAM DID, IN YOUR OWN WORDS].
>
> We are [TEAM NAME]. Thank you for watching.

---

# Recording guide

Open `viewer/index.html` and drag in a replay from `video/replays/`. Use a wide window, or the side-by-side maps in Clip 1 will stack on top of each other.

| Clip | Replay file | Ticks | Speed | Point at |
|---|---|---|---|---|
| 1 | A: `starter_gale.json`, B: `our_gale.json` | 40 to 100, then pause | 1x | Crash count and the "B vs A" score |
| 2 | `our_gale.json` | 28 to 56 | .5x | `D02_H` scans at tick 36. `D04_R` delivers at ticks 52 and 55 |
| 3 | `our_gale.json` | 99 to 110 | .5x | `D09_S` going around storm S2 near hub H3 |
| 4 | `our_frontier.json` | 82 to 105 | .5x | `D06_S` charging at hub H3 on tick 94, delivering at 104 |
| 5 | `our_cold.json` | 86 to 137 | 1x | `D05_R` stuck at hub H1 from tick 90 |

- **Follow one drone:** open the **Inspector** tab, click the drone's name, then press `F`.
- **Clean screen:** press `V` for presentation mode.
- **Side by side (Clip 1):** open the `...` menu, choose **Compare runs**, then load one file into A and one into B.
- **Short clips:** playback runs at 6 ticks a second at 1x. If a clip ends before your line does, pause on the last frame and keep talking.

The viewer shows the bot's file name as the team name, so these replays say `TEAM_CODE`. After you rename the submission file, save the three replays again. The tick numbers stay the same as long as the code doesn't change.

```powershell
py run.py --bot your_code_here.py --scenario pub_02_gale_corridor --save-replay video/replays/our_gale.json
```

```powershell
py run.py --bot your_code_here.py --scenario pub_03_cold_chain_surge --save-replay video/replays/our_cold.json
```

```powershell
py run.py --bot your_code_here.py --scenario pub_04_frontier_relay --save-replay video/replays/our_frontier.json
```

# Tables for your slides

**Results**

| Maps | Starter bot | Our bot |
|---|---|---|
| 4 public maps | 151.5 | 628.3 |
| 21 new maps never used for tuning | 166.6 | 602.0 |

Each figure is 70% average score plus 30% worst map, the same formula the contest uses.

**Fleet tests** (average change per map, compared with our fleet)

| Fleet | 25 tuning maps | 21 maps kept aside |
|---|---|---|
| Ours: 3 Runners, 2 Heavies, rest Scouts | 0 | 0 |
| 5 Runners, 1 Heavy, rest Scouts | +6.6 | −6.9 |
| 0 Runners, 5 Heavies, rest Scouts | −50.2 | not tested |

# If a judge asks

- **Why not search longer?** Six times more search changed the average score by less than one point, so we kept the faster version. It uses under 2 of the 30 seconds allowed.
- **Why keep a fleet that lost on the tuning maps?** The other fleet's gain disappeared on maps we hadn't tuned on. The differences are small, so we chose the one that didn't depend on the tuning maps.
- **What if the code hits an error mid-game?** That tick falls back to a simple safe mode, so one bad tick can't lose the whole map. It was never needed in our tests.
- **What would you improve next?** Heavy Critical orders and the dark-hub risk, because those are the losses we can see in the replays.
