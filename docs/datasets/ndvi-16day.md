# Dataset card: vegetation index of the German states

Two satellites give two separate datasets. TerraScope never joins them.

| Property | Main dataset | For comparison |
|---|---|---|
| TerraScope identifier | `modis-ndvi-16day` | `viirs-ndvi-16day` |
| Product of NASA | [MYD13Q1 version 6.1](https://doi.org/10.5067/MODIS/MYD13Q1.061) | [VNP13A1 version 2](https://doi.org/10.5067/VIIRS/VNP13A1.002) |
| Instrument and satellite | MODIS on Aqua | VIIRS on Suomi NPP |
| Coverage | 4 July 2002 to 10 December 2026 | 17 January 2012 to 8 June 2024 |
| Pixels | 232 m | 463 m |
| First composite of a year | 9 January | 1 January |
| Eleven years of Hesse | 220 files, 1.7 GB | not available |

Both have these properties:

| Property | Value |
|---|---|
| Retrieved through | [Subset service of ORNL DAAC](https://modis.ornl.gov/data/modis_webservice.html), no account |
| Origin | Satellite measurement, averaged over a state by TerraScope |
| Resolution | One value for 16 days and one of the 16 German states |
| Variables | `vegetation_index` (NDVI), and `vegetation_index_area`, the share of the state it is based on |
| Licence | Free to use, citation requested |
| State borders | [Natural Earth](https://www.naturalearthdata.com/), 1:10 million, public domain |

## What the index means

Green plants reflect much near-infrared light and little red light. The index compares the two. Dense
green plants are near 0.9, bare soil is near 0.1. The value of a state mixes forests, fields, meadows and
towns, so it says how green the state is and not how healthy its plants are.

## From pixels to a state

1. NASA takes the best observation of each pixel from 16 days.
2. TerraScope keeps the pixels that NASA calls good or marginal (Aqua), or excellent, good, acceptable or
   marginal (Suomi NPP). It leaves out clouds, snow and every worse judgement, and never fills them.
3. The remaining pixels are averaged. A pixel on the border counts with the part that lies in the state.
   All pixels of the grid have the same area.
4. If less than half of the state is usable, the value is stored but marked as `rejected`, and the
   calculations leave it out. Water does not count as part of the state if NASA marks it as water.

## Known limitations

- **Winter has gaps.** Clouds and snow often hide more than half of a state. Changes and correlations
  therefore use only April to October.
- **Aqua drifts.** Since its last manoeuvre in December 2021, [the satellite passes later and
  later](https://aqua.nasa.gov/). The sun then stands lower in the images, which can change the index without
  any change of the plants. The effect on Hesse is not known.
- **The images of Suomi NPP end in June 2024 at this service,** although the satellite worked longer.
- **Its composites start every 8 days there,** and each covers 16. TerraScope uses every second one,
  because otherwise most observations would count twice.
- **The composites start again every January,** so the last one of a year overlaps with the first of the
  next. TerraScope ends it where the next one starts.
- **The borders are simplified.** The area differs from the official one by 1% in Hesse and by less than
  3% in most states, but by 8% in Bremen.
- **The service can be slow or absent.** On 28 December 2026 it did not answer for some hours. A run
  then ends after some attempts, and the next one continues with the files that are already there.
