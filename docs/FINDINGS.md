# What the platform found in real data

Twelve problems were planted in the replay. Everything on this page was already in the public NYC taxi data.

## A date-format bug in the source files

One contract rule says a trip cannot end before it starts. 18,430 trips broke it, and all but three of them had no vendor id.

Looking at those rows shows why. In records without a vendor, the **minute** of the timestamp is often the **month number**: `:01` in January, `:02` in February, `:03` in March.

![Pickup minutes of records without a vendor](images/source_defect.png)

| | Pickup and dropoff minute both equal the month |
| --- | --- |
| 324,518 records without a vendor | 11.7% |
| 4,342,019 records with a vendor | 0.01% |
| The 18,427 vendor-less trips that end before they start | 100% |

This is what a format string of `HH:MM:ss` (`MM` is the month) in place of `HH:mm:ss` (minutes) would produce for part of the records. That is an inference from the pattern, not something the publisher has confirmed. When both minutes are overwritten, the trip seems to end in the minute it began, and the seconds decide whether it runs backwards.

The platform sets the backwards trips aside instead of publishing them. The other affected trips (about 19,600) still look valid, with a wrong minute and a wrong duration. Reproduce with `python scripts/source_defect.py`.

## The blizzard of February 1, 2021

![Trips per day](images/real_events.png)

Trips fell by 85% in a storm that left 17.4 inches of snow in Central Park ([National Weather Service](https://www.weather.gov/media/okx/Climate/CentralPark/BiggestSnowstorms.pdf)). Four six-hour batches were held back.

The data was genuine, so in the evaluation these count as false alarms. They also show why the platform asks a person here: from the file alone, a storm and a half-empty export look alike. In three of the four batches the top-ranked cause was "missing values", because the few remaining trips held an unusual share of vendor-less records. That ranking is wrong, and "demand change" came further down the list.

## The hour that did not exist

On March 14 the clocks went forward from 2:00 to 3:00. The night batch of that day has no trips in that hour, and the platform warned about a changed spread of pickups within the window.
