# Wear model and its limits

**A charge percentage is not health.** It is relative to the present full charge: a battery
that lost half of its capacity still shows 100%. The program therefore never derives wear
from a single percentage, nor from any number of percentages without time and equal load.

| Status | Source | Confidence |
|---|---|---|
| `wear_reported` | the device itself sends health or full/design capacity | up to `high` |
| `wear_estimated` | `delivered_energy`: measured Wh of full discharges / declared Wh | up to `high` |
| `wear_estimated` | `runtime_trend`: recent running time / first recorded running time | up to `medium` |
| `unavailable` | only a percentage, or not enough data | `none` |

Reported capacity becomes `high` only after agreeing samples spread over at least one day.

Reported and estimated values are always separate fields and are never averaged.

## Delivered energy (power banks)

`health = energy * 100 / depth / (rated * efficiency)`

- Only discharges of 90 points or more, with measured energy, are used. Energy put *into*
  a bank includes charging losses and is stored but not used.
- With the declared **output** energy (`--rated-output-wh`) no efficiency is assumed.
  With cell energy (`--rated-wh`) efficiency is assumed to be 80-94%, which widens the range
  and limits confidence to `medium`.
- A label in mAh refers to the cell voltage (about 3.6-3.85 V), not to the 5 V output:
  10000 mAh at 3.7 V is 37 Wh.
- One cycle gives `low`, two `medium`; `high` needs three that agree within 5% and were all
  measured by an instrument (`usb_meter`). Unsourced and `manual` energy stays at `medium`.
- Cycles recorded below 10 C or above 40 C are excluded.

## Runtime trend (headsets, mice)

- Works only for history recorded with a usage profile (`--usage-profile`), so that equal
  loads are compared.
- A session is a continuous discharge of at least 30 points. Gaps over 30 minutes, charging
  and jumps end it.
- At least 6 sessions are needed; the first 3 and the last 3 must be 30 days apart.
- The result is relative to the first recorded sessions, **not** to a new battery.

## What the range does not cover

- **Temperature**: cold reduces the available energy temporarily.
- **Load**: codec, volume, ANC, distance, polling rate, backlight and firmware updates change
  consumption without any wear.
- **Polling**: many headsets report steps of 10% and only when the value changes.
- **Cell age**: calendar ageing before the first record is invisible to the trend.
- **Earbuds**: the level usually belongs to the weaker bud; swapping buds looks like a jump.
- **Reported health**: the Bluetooth Battery Health Summary is a manufacturer-defined index
  (0% means end of life), not a share of the original capacity.

The range is a bound built from the listed errors, not a statistical confidence interval.

## Jumps

A drop of 15 points or more within 10 minutes, at 2 points per minute or faster, is reported.
It is a hint at a degraded cell or a badly calibrated gauge, not a diagnosis, and it does not
change the wear value. A level that recovers within 10 minutes is reported as `glitch`.
