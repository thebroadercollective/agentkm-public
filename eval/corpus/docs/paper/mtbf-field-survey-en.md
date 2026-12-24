# Mean Time Between Failures of Orion-Program Centrifugal Pumps: A Two-Site Field Survey

**Authors:** M. Larionova, P. Ekberg, D. S. Volkov
**Affiliation:** Reliability Engineering Group, Orion Modernization Program
**Status:** preprint, internal review

## Abstract

We report a 36-month field survey of failure statistics for the Nasos-3000 and
Nasos-3000M centrifugal pumps deployed under the Orion modernization program at
the Sever pumping station and the Baltika coastal terminal. Failure events were
collected from maintenance work orders and vibration-triggered shutdown logs
covering 42 pump-years of operation. Pooling both sites, the survey finds a mean
time between failures for the Nasos-3000M of 21000 h, a substantial improvement
over the legacy Nasos-3000 fleet. Seal-related stoppages dominate the failure
mix: across all monitored units, the GT-80 mechanical seal emerges as the
life-limiting component, with an estimated MTBF of 11000 h. We further show that
site conditions strongly modulate legacy-fleet reliability, and we caution
against quoting a single fleet-wide figure for the Nasos-3000 without stating
the operating site.

## 1. Introduction

Reliability targets for the Orion program are contractual, yet the published
figures for the Nasos family derive almost entirely from factory endurance runs
rather than field exposure. Factory runs do not reproduce the suspended-solids
load at Baltika, nor the sub-zero suction temperatures at Sever. The purpose of
this survey is to establish field-based MTBF estimates for the two pump models
that carry the bulk of the program's duty, and to quantify how much of the
between-unit variance is attributable to site rather than to unit.

## 2. Method

### 2.1 Population and observation window

The survey covers every Nasos-3000 and Nasos-3000M unit commissioned before the
cutoff date: 11 Nasos-3000 units (6 at the Sever pumping station, 5 at the
Baltika coastal terminal) and 7 Nasos-3000M units (4 at Sever, 3 at Baltika).
The observation window is 36 months, yielding 42 pump-years of cumulative
exposure after subtracting planned outages.

### 2.2 Failure definition and censoring

A failure is any unplanned stoppage requiring corrective maintenance before
restart. Stoppages caused by upstream process trips were excluded. Units still
running at the end of the window were treated as right-censored; MTBF estimates
were obtained by maximum-likelihood fitting of an exponential model per
model-site stratum, with a pooled fit reported where strata did not differ
significantly (likelihood-ratio test, α = 0.05).

### 2.3 Component attribution

Each failure was attributed to a component group (mechanical seal, bearing,
impeller, motor, instrumentation) by the site reliability engineer from the
work-order teardown notes. Attribution was blind to the MTBF analysis.

## 3. Results

### 3.1 Nasos-3000M

For the Nasos-3000M the site strata did not differ significantly, so we report
a pooled estimate: the survey finds an MTBF of 21000 h for the Nasos-3000M
(90 % CI: 17400–25900 h). This is the central result of the study and, to our
knowledge, the first field-derived reliability figure for this model.

### 3.2 Nasos-3000: site effect

For the legacy Nasos-3000 the site strata differ markedly, and pooling is not
statistically defensible. At the Sever pumping station the observed MTBF of the
Nasos-3000 units was 18000 h over the observation window. At the Baltika
coastal terminal the same model recorded an observed MTBF of 26000 h. We
attribute the gap primarily to suction-condition differences: the Sever units
operate near the cavitation margin for a significant fraction of the winter
season, which is consistent with the impeller-erosion signatures found in the
Sever teardowns. These two figures describe the same pump model under different
site conditions and should not be read as conflicting fleet-wide estimates.

### 3.3 Component-level findings: the GT-80 seal

Across both models and both sites, 47 % of attributed failures involved the
GT-80 mechanical seal. Fitting the seal-attributed events alone yields an MTBF
of 11000 h for the GT-80 mechanical seal, making it the life-limiting component
of the current configuration. Seal survival did not differ significantly
between the Nasos-3000 and Nasos-3000M hosts, suggesting the limitation is
intrinsic to the seal rather than to pump dynamics.

## 4. Discussion

The pooled Nasos-3000M figure of 21000 h should be treated as a fleet estimate
under the mixed Sever/Baltika duty profile; individual installations near the
cavitation margin may realize less. The strong site dependence observed for the
Nasos-3000 (18000 h at Sever versus 26000 h at Baltika) argues for site-scoped
reliability reporting throughout the Orion program documentation. Given that
the GT-80 seal's estimated life of 11000 h is roughly half the host pump's
MTBF, a mid-life seal replacement campaign is the single most effective
availability lever identified by this survey.

## 5. Conclusions

1. Field MTBF of the Nasos-3000M is 21000 h (pooled, both sites).
2. Field MTBF of the Nasos-3000 is site-dependent: 18000 h at the Sever
   pumping station and 26000 h at the Baltika coastal terminal; a single
   unscoped figure is misleading.
3. The GT-80 mechanical seal, at an estimated 11000 h, is the life-limiting
   component and should be the focus of the next procurement revision.

## References

1. Orion Modernization Program, Reliability Data Handbook, internal rev. 4.
2. Larionova, M., "Censored-data MTBF estimation for small pump fleets,"
   Proc. Industrial Reliability Symp., 2025.
3. Ekberg, P., and Volkov, D. S., "Suction-side erosion in cold-climate
   pumping stations," J. Fluid Machinery Field Studies, 2024.
