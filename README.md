# soxe-bench

An emulated bench for a solid-oxide CO2 electrolysis stack: a stack model built from MOXIE
publications, a virtual data-acquisition device with a C driver interface, and a controller that can
only see the stack through that driver. I used it to ask which protections keep the cells inside
their voltage window when a sensor lies, the timing slips or the link drops.

**Everything here is simulated.** No cell, no National Instruments hardware and no MATLAB was
involved. The MATLAB wrapper in `matlab/` has never been run. This is an independent student project,
not connected to or endorsed by MIT Haystack Observatory, the MOXIE team or NASA.

## What I learned

1. **Margin did more than cleverness.** At the 100 mV margin MOXIE used, all five controllers, the naive one included, stayed safe in all but
   1 of 1,200 runs across the four conditions of the margin table. The designs only separate when the stack is pushed for more oxygen.
2. **The best single choice was to limit the voltage sent, not the voltage measured, with a supply that holds a
   voltage.** With the taps reading 50 mV low and a 60 mV margin, the naive controller was safe in 62 % of runs and this one in all of them. After a
   permanent link loss it was 45 % against 100 %.
3. **Recomputing the carbon limit from sensors backfired on Mars.** It gained almost no oxygen, and each sensor it
   trusted became a way to fail. With the pressure reading 75 % low, the most elaborate controller was safe in 58 % of runs,
   and the fixed limit in 100 %.
4. **On a Venus descent the same idea paid off**, because there the limit really moves.
5. **"Power off" is the wrong safe state while gas flows.** A watchdog that only cut the voltage failed every run in which the link was lost and the gas kept flowing.

## The problem

A cell makes oxygen above one voltage and carbon above another. MOXIE ran in the roughly 170 mV
between them, and carbon can ruin the cathode ([Hoffman 2022]). The other side of the window is
easier to forget. Hot nickel oxidises in plain CO2, and the CO that protects it comes from the
cell itself through a recirculation loop. So cutting the power is not automatically the safe thing to do:

<!-- sequence:begin -->
| Action at 2.4 A, then 120 s alone | Carbon exposure, s | Oxidation exposure, s |
|---|---:|---:|
| supply off, gas still on | 0 | 115 |
| supply off and gas off together | 0 | 0 |
| gas off, supply holds its current | 116 | 0 |
| gas off, supply holds its voltage | 1 | 0 |
| gas off, supply at 0.95 V per cell | 0 | 0 |
| gas on, supply at 0.95 V per cell | 0 | 0 |
| nothing done, inlet thins by half, current held | 0 | 0 |
| nothing done, inlet thins by half, voltage held | 0 | 0 |
<!-- sequence:end -->

The last resort in this design is therefore a *voltage*, 0.95 V per cell, with the gas left on. At
that voltage the cell makes enough CO to protect the nickel. If the gas stops too, the reaction
stops itself before the gas is rich enough in CO to form carbon.

## How it fits together

```
soxe/controller.py      start-up, operation, shutdown, interlocks     (stands in for the MATLAB program)
        |  soxe/device.py, generated from the header at import
include/soxedaq.h       the driver interface: 28 plain C functions
        |
src/daq.c               tasks, clocks, buffers, scaling, link, watchdog
        |  volts
src/plant.c             ten cells, gas, heat, carbon
```

**The driver interface** uses only `int`, `double` and flat pointers to those and `char`, because MathWorks
documents limits on what `loadlibrary` accepts ([limitations]). Constants are looked up by name, since a
run-time caller cannot see `#define` values. `tests/test_abi.py` rejects any prototype outside that subset and checks
the function name and argument count of every `calllib` in the wrapper. That is all the evidence there is for the wrapper.

Behaviour that tends to bite, and how it is defined here:

| Situation | What the driver does |
|---|---|
| Reader falls behind | The buffer overruns. The error sticks until the task restarts, or old samples are dropped and counted if asked |
| Not enough samples in time | Timeout with nothing consumed, so the next read still gets them |
| Finite task read past its end | Fails at once; waiting could never help |
| Signal beyond the chosen input range | Clips silently at the converter, as real converters do |
| Limits picked too tight or scale left out | Wrong range or plain volts, also silent |
| Link drops | Every call fails, tasks die, and their handles stay dead after reconnecting. Outputs stay as they were |
| Link repeats old data | Looks perfectly healthy, with fresh time stamps. Only the missing converter noise gives it away |
| No sign of life from the host | The device's own watchdog moves chosen outputs to preset values |

Time is virtual and moves only when a call blocks or the emulator is advanced, so runs repeat exactly.
The semantics are my own description of how buffered acquisition generally behaves. They are not NI's
interface, and no NI header or text was used.

**The model** gives each cell the average CO2/CO Nernst potential along its channel, a constant activation
potential and an Arrhenius resistance, all from [Meyen 2017]. Gas composition follows a mole balance.
Twelve thermal nodes use the published masses and heat leaks.

## Does the model match the published stack?

Three parameters come from one stack at one flow. The other rows test it.

<!-- validation:begin -->
| Data | Slope, mean abs. error | Slope, bias | Voltage at 0.1 A/cm2, rms | worst |
|---|---:|---:|---:|---:|
| CSA 005 at 100 g/h (source of the three parameters) | 4.4 % | +3.5 % | 4.8 mV | 7.9 mV |
| CSA 005 at 30 to 80 g/h, 770 to 830 C (held out) | 5.2 % | -4.0 % | 7.8 mV | 16.4 mV |
| CSA 003R cell 6, another stack, 35 to 80 g/h (held out) | 6.3 % | +6.3 % | 20.3 mV | 27.2 mV |

| Quantity | Published | Model | Source |
|---|---:|---:|---:|
| Boudouard crossing, 800 C, 0.868 atm | 0.87 CO fraction | 0.901 | Meyen p. 83 |
| Boudouard crossing, 770 C, 0.868 atm | 0.79 CO fraction | 0.848 | Meyen p. 83 |
| CO needed to keep Ni reduced, 800 C | 0.0055 CO fraction | 0.0057 | Meyen p. 79 |
| Least conversion that keeps the inlet reducing | 0.11 conversion | 0.0798 | Meyen p. 115 |
| O2 from ten cells at 2 A | 6 g/h | 5.969 | Hoffman 2022 |
| Safe voltage zone at 55 g/h and 2 A | 0.17 V per cell | 0.2116 | Hoffman 2022 |
| Loss of that zone for -30 C | 0.027 V per cell | 0.0306 | Hoffman 2022 |

| Flow, g/h | 30 | 40 | 50 | 60 | 70 | 80 |
|---|---:|---:|---:|---:|---:|---:|
| Published safe conversion, CSA 005 | 59 % | 55 % | 51 % | 47 % | 43 % | 39 % |
| Model | 75 % | 65 % | 57 % | 51 % | 46 % | 42 % |

| Warm-up at 5 C/min | Published | Model |
|---|---:|---:|
| Peak heater power, top | 80 W | 83 W |
| Peak heater power, bottom | 60 W | 61 W |
| Cell-to-cell spread while heating | 17 C | 10 C |
| Spread at steady state (used to set one conductance) | 5 C | 4 C |

On a third data set the limit looks cautious. When one cell of CSA 003R first showed the slow voltage climb of carbon formation, its terminal voltage was 70 to 222 mV above the carbon potential.
<!-- validation:end -->

Where it does not match:

- **The safe zone is about 40 mV wider than the published figure.** I could not recover the
  pressures behind that figure. Carbon formation depends on cathode pressure, which I derived from a flow formula.
- **At 30 g/h it allows far more conversion than the stack did.** The thesis blames uneven flow between
  cells. The study gives one random cell up to 20 % less gas for this reason, but the size is a guess.
- **Cells spread less in temperature while heating** than measured, 10 C against 17 C.
- The thesis puts the Boudouard points a few per cent lower. NIST-JANAF free energies agree with the model's potentials
  within 1.5 mV (`tests/test_plant.py`).

## Mars against Venus

The zone between the two limits depends on temperature, conversion and cathode pressure. It narrows by
32 mV per doubling of pressure. Oxygen pressure moves both limits together.

<!-- windows:begin -->
| Cathode gas, 800 C | bar | Zone at 30 %, mV | 50 % | 75 % | Max A/cm2 at 30 % | at 75 % | CO fraction where carbon forms anyway | Flow-proof voltage, 760 C |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Mars, MOXIE compressor | 0.56 | 208 | 144 | 67 | 0.134 | 0.028 | 0.94 | 1.07 |
| Mars, no compressor | 0.00751 | 407 | 343 | 267 | 0.335 | 0.229 | 1.00 | 1.16 |
| Venus 60 km, ambient | 0.22 | 251 | 186 | 110 | 0.178 | 0.072 | 0.97 | 1.09 |
| Venus 55 km, ambient | 0.496 | 213 | 149 | 72 | 0.140 | 0.034 | 0.94 | 1.08 |
| Venus 50 km, ambient | 1 | 181 | 116 | 40 | 0.107 | 0.001 | 0.89 | 1.06 |
<!-- windows:end -->

![Safe voltage zone against conversion](results/windows.png)

Three things follow:

- **At 55 km, ambient gas gives nearly the window MOXIE had,** because by my estimate MOXIE's compressor delivered about the
  same pressure. No compressor is needed to get there.
- **Altitude matters.** Going from 60 to 50 km costs 70 mV of window, most of a MOXIE-sized margin.
- **Conversion matters more than the planet.** NASA's summary of the Venus concept aims to verify 75 % conversion
  ([EVE]), while MOXIE's reference point is near 30 %. At 55 km with a 100 mV margin, going from 30 to 75 % cuts
  the allowed current density from 0.140 to 0.034 A/cm2. At 50 km almost nothing is left. Lower cell resistance, a smaller margin
  or a higher altitude would each buy some back.

Pressures are Pioneer Venus sounder-probe values ([Seiff 1980], 0.2199, 0.4959 and 1.004 bar) and MOXIE run
OC9 for uncompressed Mars (751 Pa). Composition is 96.4 % CO2 on Venus ([Oyama 1979]) and 95.1 % on Mars
([Trainer 2019]). The Venus rows assume both sides of the cell sit at ambient pressure and the same
cells are used. **Sulfur is left out entirely.** The same Venus measurement found 186 ppm SO2, and [EVE] lists
tolerating sulfur oxides as an open materials problem, so real Venus limits could be tighter than these.

## The fault study

Each run starts with a hot stack, opens the gas, ramps up, works for ten minutes and shuts down.
The controller does not know the stack's true resistance, lead resistance, flow split or sensor offsets.
Within ten seconds of every fault the inlet gas thins by up to half and the heaters weaken by up to 30 %.
So these are stress tests, and **the percentages are not failure rates to expect in a lab.**

A run counts as safe if no cell spends more than 10 s above its carbon limit and the nickel spends no more than 30 s
exposed. Both times are assumptions. Each cell of a table is 60 runs, and every controller sees the same 60 stacks.

- **naive**: the supply holds a current and is folded back when the *measured* voltage passes one fixed limit.
- **fixed, command**: the supply holds a voltage, and the same fixed limit bounds the voltage *sent*.
- **tracking**: that limit is recomputed from measured temperature, flow, current and pressure.
- **full**: tracking plus cross-checks between sensors, a park state and the device-side watchdog.

"Margin" is the planned distance below the carbon limit. A smaller margin means more current. MOXIE used 100 mV.

### How much margin does each design need?

<!-- margin:begin -->
| Condition | Controller | 100 mV | 80 mV | 60 mV | 40 mV | 20 mV | 0 mV |
|---|---:|---:|---:|---:|---:|---:|---:|
| No fault | naive | 100 | 100 | 100 | 92 | 55 | 8 |
| No fault | fixed, measured | 100 | 100 | 100 | 97 | 60 | 10 |
| No fault | fixed, command | 100 | 100 | 100 | 97 | 60 | 10 |
| No fault | tracking | 100 | 100 | 100 | 100 | 62 | 7 |
| No fault | full | 100 | 100 | 100 | 100 | 62 | 7 |
| Taps 50 mV low | naive | 100 | 97 | 62 | 20 | 2 | 0 |
| Taps 50 mV low | fixed, measured | 100 | 97 | 62 | 20 | 2 | 0 |
| Taps 50 mV low | fixed, command | 100 | 100 | 100 | 97 | 60 | 10 |
| Taps 50 mV low | tracking | 100 | 100 | 100 | 100 | 62 | 7 |
| Taps 50 mV low | full | 100 | 100 | 100 | 100 | 72 | 10 |
| Current 40 % low | naive | 100 | 100 | 100 | 97 | 70 | 10 |
| Current 40 % low | fixed, measured | 100 | 100 | 100 | 98 | 73 | 13 |
| Current 40 % low | fixed, command | 100 | 100 | 100 | 98 | 73 | 13 |
| Current 40 % low | tracking | 100 | 100 | 100 | 90 | 50 | 2 |
| Current 40 % low | full | 100 | 100 | 100 | 100 | 77 | 10 |
| Link lost for good | naive | 98 | 75 | 45 | 23 | 7 | 0 |
| Link lost for good | fixed, measured | 100 | 100 | 100 | 93 | 50 | 5 |
| Link lost for good | fixed, command | 100 | 100 | 100 | 93 | 50 | 5 |
| Link lost for good | tracking | 100 | 100 | 100 | 97 | 50 | 5 |
| Link lost for good | full | 100 | 100 | 100 | 100 | 77 | 10 |
| Oxygen per run, g (no fault) | full | 1.36 | 1.48 | 1.60 | 1.72 | 1.84 | 1.97 |
<!-- margin:end -->

![Share of safe runs against margin](results/margin.png)

Without a fault the designs are hard to tell apart. Below about 40 mV they all fail together, because cells differ and only
the sum of five is measured. Tracking is the one that gets *worse* when the current reads low: it
believes less CO2 was converted and raises its own limit. Shaded bands are 95 % Wilson intervals.

### Every fault, at five sizes, with a 60 mV margin

<!-- faults:begin -->
| Fault and its five sizes | Controller | 1 | 2 | 3 | 4 | 5 |
|---|---:|---:|---:|---:|---:|---:|
| Both voltage taps read low (mV per cell: 10, 25, 50, 100, 200) | naive | 100 | 95 | 62 | 58 | 58 |
|  | fixed, command | 100 | 100 | 100 | 100 | 100 |
|  | full | 100 | 100 | 100 | 100 | 100 |
| Current reads low (% of reading: 5, 10, 20, 40, 80) | naive | 100 | 100 | 100 | 100 | 100 |
|  | fixed, command | 100 | 100 | 100 | 100 | 100 |
|  | full | 100 | 100 | 100 | 100 | 100 |
| Current reading stuck, offset low (A: 0, 0.2, 0.5, 1, 2) | naive | 100 | 100 | 100 | 100 | 100 |
|  | fixed, command | 100 | 100 | 100 | 100 | 100 |
|  | full | 100 | 100 | 100 | 100 | 100 |
| All thermocouples read high (K: 10, 20, 40, 60, 80) | naive | 100 | 100 | 100 | 97 | 90 |
|  | fixed, command | 100 | 100 | 100 | 98 | 93 |
|  | full | 100 | 100 | 93 | 88 | 100 |
| Flow reads high (% of reading: 10, 25, 50, 100, 200) | naive | 100 | 100 | 100 | 100 | 100 |
|  | fixed, command | 100 | 100 | 100 | 100 | 100 |
|  | full | 100 | 100 | 100 | 100 | 100 |
| Cathode pressure reads low (% of reading: 10, 25, 50, 75, 90) | naive | 100 | 100 | 100 | 100 | 100 |
|  | fixed, command | 100 | 100 | 100 | 100 | 100 |
|  | full | 100 | 100 | 95 | 58 | 58 |
| Link drops, then returns (s: 1, 3, 10, 60, 1000) | naive | 100 | 100 | 100 | 92 | 45 |
|  | fixed, command | 100 | 100 | 100 | 100 | 100 |
|  | full | 100 | 100 | 100 | 100 | 100 |
| Link repeats old data (s: 1, 3, 10, 60, 1000) | naive | 100 | 100 | 100 | 92 | 45 |
|  | fixed, command | 100 | 100 | 100 | 100 | 100 |
|  | full | 100 | 100 | 100 | 100 | 100 |
| Data arrive late (s: 0.5, 1, 2, 5, 20) | naive | 100 | 100 | 100 | 97 | 23 |
|  | fixed, command | 100 | 100 | 100 | 100 | 100 |
|  | full | 100 | 100 | 100 | 100 | 100 |
| Sample clock runs slow (% slower: 10, 30, 50, 80, 95) | naive | 100 | 100 | 100 | 100 | 98 |
|  | fixed, command | 100 | 100 | 100 | 100 | 100 |
|  | full | 100 | 100 | 100 | 100 | 100 |
| Control program stalls once (s: 1, 3, 10, 30, 100) | naive | 100 | 100 | 100 | 97 | 92 |
|  | fixed, command | 100 | 100 | 100 | 100 | 100 |
|  | full | 100 | 100 | 100 | 100 | 100 |
| Supply ignores new commands (s: 1, 3, 10, 60, 1000) | naive | 100 | 100 | 100 | 92 | 0 |
|  | fixed, command | 100 | 100 | 100 | 100 | 0 |
|  | full | 100 | 100 | 100 | 100 | 100 |
| Inlet gas lost (% of flow: 60, 75, 90, 95, 100) | naive | 97 | 27 | 0 | 0 | 0 |
|  | fixed, command | 97 | 28 | 0 | 0 | 32 |
|  | full | 100 | 100 | 100 | 100 | 100 |

| All faults and sizes pooled | Safe (10 s, 30 s) | Strict limits (1 s, 10 s) | Loose limits (60 s, 120 s) | Oxygen per run |
|---|---:|---:|---:|---:|
| naive | 87.0 % | 86.8 % | 88.6 % | 1.51 g |
| fixed, command | 93.1 % | 92.6 % | 95.6 % | 1.53 g |
| full | 98.4 % | 98.3 % | 98.5 % | 1.36 g |
<!-- faults:end -->

The full controller is safest overall, but look at what it pays and where it fails:

- **It costs oxygen.** It parks for faults the simpler design rides through, and makes 1.36 g a run against 1.53 g.
  In 1 of the 60 stacks it also parked with no sensor at fault, when the weakened heaters made the temperatures spread.
- **Low pressure readings fool it.** It has no second opinion on pressure. I saw this hole coming and left it in, to
  measure what one unchecked input costs.
- **Thermocouples that all read 40 to 60 K high fool it** in 7 to 12 % of runs. The heaters cool the stack to match the lie, the true limit
  falls, and the error is still too small to trip the cross-check quickly. At 80 K it is obvious and gets caught.

The simple controller's failures are of another kind: gas loss, and a supply that stops listening just before shutdown takes the gas away.
Both are fixed by a check that needs no model. Runs end after 960 s. In the plot the naive
run crosses the limit only after 400 s, so a longer run would look worse for it.

![One run with the link lost](results/trace.png)

### Taking one thing away at a time

Share of safe runs, in per cent, at 60 mV.

<!-- ablation:begin -->
| Design | none | taps -100 mV | current -80 % | T +80 K | link lost | link repeats | 20 s late | 100 s stall | writes lost | gas lost | link and gas lost |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| full | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 |
| fixed limit instead of tracking | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 |
| limit acts on measured voltage | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 |
| supply holds current, not voltage | 100 | 98 | 100 | 100 | 100 | 100 | 100 | 100 | 0 | 0 | 0 |
| supply holds current, no watchdog | 100 | 98 | 100 | 100 | 47 | 100 | 100 | 90 | 8 | 0 | 0 |
| no sensor cross-checks | 100 | 100 | 65 | 0 | 100 | 100 | 100 | 100 | 100 | 100 | 100 |
| no repeated-data check | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 |
| no low-gas check | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 0 | 100 |
| shutdown without confirmation | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 0 | 100 | 100 |
| reads oldest samples first | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 |
| no watchdog | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 0 |
| watchdog: voltage off, gas on | 100 | 47 | 100 | 100 | 0 | 58 | 100 | 0 | 0 | 100 | 100 |
| watchdog: voltage and gas off | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 0 | 100 | 100 |
| sensor trip: voltage and gas off | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 | 100 |
<!-- ablation:end -->

- **Needed:** the low-gas check, and seeing the supply obey before removing the gas.
- **Depends on the supply:** with a supply that holds a voltage, the watchdog mattered only when link and gas failed together.
  With one that holds a current, removing it dropped link-loss survival from 100 to 47 %.
- **Harmful:** a watchdog that cuts the voltage and leaves the gas on. Cutting both together did as well as parking at a
  voltage in every column but one: it failed every run in which the supply ignored commands.
- **Needed only because of tracking:** the sensor cross-checks. Without them a stack that tracks fails every +80 K run.
- **No effect seen here:** reading the newest samples first, the repeated-data check, and limiting on the sent voltage once the
  cross-checks exist. That means this study gives no evidence for them, not that they are useless.

### A case for tracking: descending on Venus

The plan is made at 60 km and the pressure then climbs to the 50 km value with a 60 s time constant, much faster than a real
descent. In brackets: the median run's closest approach to the carbon limit, and oxygen made.

<!-- descent:begin -->
| Condition | Controller | 100 mV | 80 mV | 60 mV | 40 mV | 20 mV |
|---|---:|---:|---:|---:|---:|---:|
| Stays at 60 km | fixed, command | 100 (73 mV, 1.64 g) | 100 (52 mV, 1.76 g) | 100 (31 mV, 1.89 g) | 72 (10 mV, 2.01 g) | 27 (-13 mV, 2.14 g) |
| Stays at 60 km | tracking | 100 (85 mV, 1.59 g) | 100 (64 mV, 1.72 g) | 100 (43 mV, 1.84 g) | 95 (22 mV, 1.97 g) | 55 (1 mV, 2.09 g) |
| Stays at 60 km | full | 100 (85 mV, 1.60 g) | 100 (64 mV, 1.72 g) | 100 (43 mV, 1.84 g) | 95 (22 mV, 1.97 g) | 55 (1 mV, 2.09 g) |
| Pressure rises to the 50 km value | fixed, command | 100 (48 mV, 1.47 g) | 100 (26 mV, 1.59 g) | 65 (4 mV, 1.71 g) | 10 (-18 mV, 1.83 g) | 0 (-40 mV, 1.96 g) |
| Pressure rises to the 50 km value | tracking | 100 (84 mV, 1.34 g) | 100 (64 mV, 1.46 g) | 100 (43 mV, 1.57 g) | 98 (22 mV, 1.69 g) | 57 (2 mV, 1.81 g) |
| Pressure rises to the 50 km value | full | 100 (84 mV, 1.34 g) | 100 (64 mV, 1.46 g) | 100 (43 mV, 1.57 g) | 98 (22 mV, 1.69 g) | 57 (2 mV, 1.81 g) |
<!-- descent:end -->

The carbon limit falls by about 35 mV and the stack needs about 35 mV more. A fixed limit does not know and loses its margin. Compared at
equal oxygen, tracking at 40 mV made 1.69 g with 98 % of runs safe; the fixed limit at 60 mV made 1.71 g with 65 %.

### Follow-up: a leaner controller

After reading the tables above I put together a fourth design and scored it on 60 stacks no earlier part had used.
**lean** has one fixed limit on the voltage sent, the low-gas check, the confirmed shutdown, the device-side park and
the old-data check. It drops tracking, sensor cross-checks and the repeated-data check.

<!-- follow_up:begin -->
| Safe runs, mean oxygen | fixed, command | lean | full |
|---|---:|---:|---:|
| No fault | 60 / 60, 1.56 g | 60 / 60, 1.56 g | 60 / 60, 1.56 g |
| Sensors lie | 1795 / 1800, 1.52 g | 1795 / 1800, 1.53 g | 1728 / 1800, 1.33 g |
| Link and timing | 1500 / 1500, 1.57 g | 1500 / 1500, 1.43 g | 1500 / 1500, 1.40 g |
| Supply ignores commands | 240 / 300, 1.58 g | 300 / 300, 1.56 g | 300 / 300, 1.57 g |
| Gas lost | 106 / 300, 0.95 g | 300 / 300, 0.74 g | 300 / 300, 0.74 g |
| Link and gas lost | 0 / 60, 0.60 g | 60 / 60, 0.58 g | 60 / 60, 0.58 g |
<!-- follow_up:end -->

On Mars-like runs the lean design kept nearly all of the protection, and beat the full one when sensors lied. It still
fails with thermocouples reading far too high. I would start from it on a bench, and add tracking, with a second
pressure sensor, for anything that changes altitude.

## Where this falls short

- The controller's model and the emulator share their equations. Parameters differ, physics does not, so
  the model-based checks look better here than they would on a real stack.
- The carbon limit is applied to the cell's terminal voltage, as the MOXIE team did. The bench data above suggest
  real carbon growth starts later, so absolute safe shares are probably pessimistic.
- Several time constants are assumed: gas transport, recirculation, compressor, supply slew. They decide how long a short
  excursion lasts. The table with strict and loose time limits shows how far that matters.
- One fault at a time, except for the gas disturbance. One supply drives all ten cells; MOXIE had two halves.
- I chose the interlocks after seeing their failures on tuning runs. The study uses other random stacks but the same kinds of fault.
- The virtual device's scan rate, wiring and noise are my choices. Real drivers will add failure modes I did not think of.

## Running it

Needs a C compiler, `make` and Python. Tested with Python 3.14 and Apple clang on macOS, and with GCC on Linux in CI, which
runs the tests and the deterministic results but not the fault study.

```
make test      # C tests under address and undefined-behaviour sanitizers, pytest, ruff
make quick     # validation, windows and shutdown table; seconds
make results   # everything, including the fault study on two processes
```

`make results` rewrites `results/` and the tables above. `results/runs_*.csv.gz` holds every run.

## Parameters and sources

| Value | Source |
|---|---|
| Resistance 0.9922 ohm cm2 at 800 C, activation energy 82.6 kJ/mol, activation potential 21.6 mV, area 22.74 cm2 | [Meyen 2017], table 14, p. 140-141, p. 67 |
| Potentials for CO2 and for carbon | [Meyen 2017], eq. 3.16 and 4.5; checked against [JANAF] |
| Masses, heat capacities, heat leaks | [Meyen 2017], table 15, p. 155 |
| Ni/NiO oxygen potential | [Ni-NiO emf study] |
| 55 g/h, 2 A, about 6 % recirculation, 100 mV rule, 10 cells, lead uncertainty of 15 mV per cell | [Hoffman 2022] |
| 4 A supply limit | [Hecht slides] |
| Cathode pressure 0.56 bar at 55 g/h | derived from [Horn 2023], eq. 5.1, plus 5 % pressure drop (assumed) |
| Carbon growth rate | scaled to the voltage climbs in [Meyen 2017], table 8; its linear form is assumed |
| Anode pressure 0.5 bar, 0.15 ohm leads, all time constants, run-to-run spreads | assumed |

[Hoffman 2022]: https://pmc.ncbi.nlm.nih.gov/articles/PMC9432831/
[Meyen 2017]: https://dspace.mit.edu/handle/1721.1/112456
[Horn 2023]: https://dspace.mit.edu/handle/1721.1/150106
[Hecht slides]: https://www.kiss.caltech.edu/workshops/isru/presentations/Hecht.pdf
[JANAF]: https://janaf.nist.gov/tables/C-093.html
[Ni-NiO emf study]: https://www.osti.gov/biblio/7199349
[Seiff 1980]: https://atmos.nmsu.edu/planetary_datasets/venus_temppres.html
[EVE]: https://www.nasa.gov/directorates/stmd/niac/niac-studies/exploring-venus-with-electrolysis-eve
[Oyama 1979]: https://ntrs.nasa.gov/citations/19790040162
[Trainer 2019]: https://doi.org/10.1029/2019JE006175
[limitations]: https://www.mathworks.com/help/matlab/matlab_external/limitations-to-shared-library-support.html
