# Finding: how green was Hesse from 2015 to 2025?

**Question.** Did the vegetation index of Hesse change between 2015 and 2025, and does it move with the
weather?

**Data.** Images of Aqua every 16 days (`modis-ndvi-16day`), 252 composites. In 39 of them, clouds or snow hid
more than half of the state, so they were left out. The weather is that of one DWD station, Marburg (03164).
Years are compared from April to October, and all 77 of these months have a value.

**Result.** No clear change. The line rises by 0.002 in eleven years, with a 95% interval from -0.042 to
+0.046. Single years usually lie 0.020 away from the line.

| Mean of April to October | 2015 | 2016 | 2017 | 2018 | 2019 | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Vegetation index | 0.704 | 0.722 | 0.728 | **0.671** | 0.705 | 0.681 | 0.708 | **0.677** | 0.713 | 0.723 | 0.716 |

**How much depends on the choices.** The interval includes zero in every variant that gives a number.

| Choice | Change over the period | 95% interval |
|---|---|---|
| Used here | +0.002 | -0.042 to +0.046 |
| Also pixels with snow | +0.002 | -0.043 to +0.046 |
| 30% of the state is enough | +0.001 | -0.044 to +0.045 |
| 70% of the state is needed | 0.000 | -0.044 to +0.044 |
| A month needs half of its days | 0.000 | -0.044 to +0.045 |
| A month needs 80% of its days | 0.000 | -0.048 to +0.048 |
| May to August only | -0.004 | -0.054 to +0.046 |
| 2017 to 2025 | +0.014 | -0.039 to +0.067 |
| 2015 to 2023 | -0.025 | -0.070 to +0.021 |
| Only pixels that NASA calls good | no value, too few months | |

The direction depends on the years, which is one more reason not to speak of a trend.

**Does a second satellite agree?** Suomi NPP has 62 of the same months from 2015 to 2023. After removing the
seasons, the two series correlate with 0.87. Aqua is 0.016 lower on average, so joining them would have
created a false step. For 2015 to 2023, both show a small decrease that is not clear: -0.025 for Aqua and
-0.015 for Suomi NPP. Between them, no jump is visible after 2021, when the orbit of Aqua began to drift.

**The weather.** Both series are differences from the usual value of the month. The intervals hold for all
four shifts together.

| Index compared with | Temperature | Precipitation |
|---|---|---|
| the same month | -0.02 (-0.33 to +0.29) | +0.27 (-0.05 to +0.55) |
| the month before | -0.05 (-0.35 to +0.25) | **+0.47 (+0.17 to +0.69)** |
| two months before | -0.06 (-0.36 to +0.25) | +0.28 (-0.05 to +0.56) |
| three months before | -0.16 (-0.43 to +0.14) | +0.15 (-0.16 to +0.43) |

Hesse was greener than usual after months with more rain than usual. Suomi NPP shows the same (+0.56). No
clear relation with the temperature was found.

**What it does not mean.** The correlation does not show that rain was the cause, although that is plausible.
One station does not stand for the weather of a whole state. The index mixes forests, fields and towns, and
also changes with harvests and with the angle of the sun and the satellite. Eleven years say nothing about
the climate.

**One rule was changed after seeing the data.** A month first needed half of its days and now needs a third,
because Suomi NPP lost too many months. The table above shows that this does not matter for Aqua.

**Repeat it.** Use the commands in the README, and `terrascope correlate` with `--max-lag 3`. The two satellites
and the variants were compared with a separate script on the same files.
