# soxe-bench

An emulated bench for a solid-oxide CO2 electrolysis stack: a stack model built from MOXIE
publications, a virtual data-acquisition device with a C driver interface, and a controller that can
only see the stack through that driver. I used it to ask which protections keep the cells inside
their voltage window when a sensor lies, the timing slips or the link drops.

**Everything here is simulated.** No cell, no National Instruments hardware and no MATLAB was
involved. The MATLAB wrapper in `matlab/` has never been run. This is an independent student project,
not connected to or endorsed by MIT Haystack Observatory, the MOXIE team or NASA.

## What I learned

TO_FILL

## The problem

A cell makes oxygen above one voltage and carbon above another. MOXIE ran in the roughly 170 mV
between them, and carbon can ruin the cathode ([Hoffman 2022]). The other side of the window is
easier to forget. Hot nickel oxidises in plain CO2, and the CO that protects it comes from the
cell itself through a recirculation loop. So cutting the power is not automatically the safe thing to do:

<!-- sequence:begin -->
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
<!-- windows:end -->

![Safe voltage zone against conversion](results/windows.png)

TO_FILL_VENUS

Pressures are Pioneer Venus sounder-probe values ([Seiff 1980], 0.2199, 0.4959 and 1.004 bar) and MOXIE run
OC9 for uncompressed Mars (751 Pa). Composition is 96.4 % CO2 on Venus ([Oyama 1979]) and 95.1 % on Mars
([Trainer 2019]). The Venus rows assume both sides of the cell sit at ambient pressure and the same
cells are used. Sulfur is left out entirely. The same Venus measurement found 186 ppm SO2, and
sulfur poisons nickel, so a real Venus cell could be worse than this.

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
<!-- margin:end -->

![Share of safe runs against margin](results/margin.png)

TO_FILL_MARGIN

### Every fault, at five sizes, with a 60 mV margin

<!-- faults:begin -->
<!-- faults:end -->

TO_FILL_FAULTS

![One run with the link lost](results/trace.png)

### Taking one thing away at a time

Share of safe runs, in per cent, at 60 mV.

<!-- ablation:begin -->
<!-- ablation:end -->

TO_FILL_ABLATION

### A case for tracking: descending on Venus

The plan is made at 60 km and the pressure then climbs to the 50 km value with a 60 s time constant, much faster than a real
descent. In brackets: the median run's closest approach to the carbon limit, and oxygen made.

<!-- descent:begin -->
<!-- descent:end -->

TO_FILL_DESCENT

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

Needs a C compiler, `make` and Python 3.11 or newer.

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
[Oyama 1979]: https://ntrs.nasa.gov/citations/19790040162
[Trainer 2019]: https://doi.org/10.1029/2019JE006175
[limitations]: https://www.mathworks.com/help/matlab/matlab_external/limitations-to-shared-library-support.html
