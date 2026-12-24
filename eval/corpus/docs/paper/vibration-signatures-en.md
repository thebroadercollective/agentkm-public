# Vibration Signatures of Slurry-Duty Pumps: Early Failure Precursors in the Vikhr-120

**Authors:** D. S. Volkov, A. Grinberg
**Affiliation:** Condition Monitoring Laboratory, Orion Modernization Program
**Status:** preprint, internal review

## Abstract

Slurry-duty pumps fail differently from clean-liquid machines: abrasive wear
shifts the vibration spectrum long before a functional failure occurs. We
instrumented the Vikhr-120 slurry pumps at the Baltika coastal terminal with
tri-axial accelerometers and high-rate flow sensing over 24 months and analysed
the evolution of their spectral signatures against subsequent maintenance
outcomes. The study finds an MTBF of 16000 h for the Vikhr-120 under slurry
duty, and identifies a reproducible precursor pattern — a broadband rise in the
2–4 kHz band accompanied by growth of the vane-passing harmonic — that precedes
impeller-wear failures by 400–700 operating hours. We also characterise the
measurement chain itself: the DF-7 electromagnetic flow sensor used for
transient correlation responded in approximately 5 ms in our step tests, fast
enough to resolve the surge transients relevant to wear diagnosis.

## 1. Introduction

The Vikhr-120 carries the abrasive tailings duty at the Baltika coastal
terminal, and its maintenance is currently scheduled on fixed calendar
intervals. Fixed intervals waste life on lightly loaded units and miss rapid
wear on heavily loaded ones. Condition-based scheduling requires two inputs
this study set out to provide: a field reliability baseline for the model, and
a validated vibration precursor that gives actionable lead time.

## 2. Method

### 2.1 Instrumentation

All four Vikhr-120 units at Baltika were fitted with tri-axial piezoelectric
accelerometers on the drive-end and non-drive-end bearing housings, sampled at
25.6 kHz. Discharge flow was measured with the program-standard DF-7
electromagnetic flow sensor so that vibration transients could be correlated
with hydraulic transients. Before deployment we bench-verified the sensing
chain: in step-response tests against a solenoid-driven reference valve, the
DF-7 settled in approximately 5 ms, which we took as adequate for resolving
surge events with rise times an order of magnitude slower.

### 2.2 Data reduction

Spectra were computed as 8-average Welch periodograms every 10 minutes. For
each unit we tracked: overall RMS velocity (10–1000 Hz), the vane-passing
frequency harmonic amplitudes, and band energy in 2–4 kHz. Maintenance work
orders over the same period provided ground-truth failure times and teardown
findings.

### 2.3 Reliability estimation

Failure events (unplanned corrective stoppages, process-trip stoppages
excluded) were fitted with an exponential model with right-censoring for units
running at window end, mirroring the estimation protocol of the companion
MTBF survey so that figures are comparable across studies.

## 3. Results

### 3.1 Reliability baseline

Across 24 months and four units the study finds an MTBF of 16000 h for the
Vikhr-120 in slurry duty (90 % CI: 11800–22400 h). Teardowns attributed the
majority of failures to impeller and wear-plate erosion, as expected for the
duty; seal and bearing contributions were secondary.

### 3.2 Precursor signature

In 7 of the 9 impeller-wear failures observed, the failure was preceded by a
joint signature: band energy in 2–4 kHz rising monotonically for at least
300 hours, together with growth of the second vane-passing harmonic relative to
the first. The median lead time from signature onset to functional failure was
540 operating hours (range 400–700). Neither feature alone was reliable; the
broadband rise appears without harmonic growth during transient sand slugs, and
harmonic growth alone occurred after impeller re-trims.

### 3.3 Transient correlation

Correlating flow and vibration records shows that surge transients logged by
the DF-7 flow sensor coincide with short-lived broadband bursts but do not
produce the persistent 2–4 kHz floor rise. The sensor's fast step response
(approximately 5 ms in our bench tests) was sufficient to separate hydraulic
transients from wear-driven spectral change; a slower sensor would have
smeared surge events into the trend and inflated false-positive rates.

## 4. Discussion

An MTBF of 16000 h with a 540-hour median precursor lead time implies that a
weekly spectral review cadence is sufficient to catch most impeller-wear
failures before functional loss. We recommend migrating the Vikhr-120 fleet
from calendar-based to condition-based maintenance using the joint signature
defined above, and retaining the DF-7-based flow correlation to suppress
sand-slug false positives.

## 5. Conclusions

1. Field MTBF of the Vikhr-120 under slurry duty is 16000 h.
2. A joint spectral signature (2–4 kHz band rise plus vane-passing harmonic
   growth) precedes impeller-wear failures with a median lead of 540 hours.
3. The DF-7 flow sensor's step response of approximately 5 ms is adequate for
   discriminating hydraulic transients from wear-driven spectral trends.

## References

1. Grinberg, A., "Welch-periodogram trending for abrasive-duty pumps,"
   Proc. Condition Monitoring Conf., 2024.
2. Larionova, M., Ekberg, P., Volkov, D. S., "Mean Time Between Failures of
   Orion-Program Centrifugal Pumps: A Two-Site Field Survey," preprint.
3. Orion Modernization Program, Instrumentation Standard IS-11: flow
   measurement chains, internal rev. 2.
