# Chapter 7. Pump Selection Principles

Selecting a pump is not a matter of picking the largest machine in the
catalogue. A pump that is oversized for its system wastes energy, erodes its
own internals through off-design recirculation, and fails earlier than a
smaller machine running close to its best efficiency point. This chapter sets
out the general principles that govern sound selection: matching the duty
point, providing an adequate suction margin, and planning for reliability over
the whole service life.

## 7.1 The Duty Point

Every pumping system has a resistance curve: the head the system demands as a
function of flow. Every pump has a performance curve: the head it can deliver
as a function of flow. The machine operates where the two curves intersect —
the duty point. The first principle of selection is that the duty point should
fall within the preferred operating region of the pump curve, conventionally
between about 70 % and 110 % of the flow at best efficiency. Outside that
window, radial thrust grows, vibration rises, and the hydraulic passages begin
to work in regimes they were never shaped for.

A common error is to add "safety margin" to both the head and the flow when
specifying a machine. Margins compound: a pump selected this way runs far to
the right of its best efficiency point, or is throttled back so hard that it
runs far to the left. Either way, the operator pays twice — once in power and
once in maintenance.

## 7.2 Suction Conditions and the NPSH Margin

The suction side of the installation deserves more attention than it usually
receives. The net positive suction head available at the pump inlet must
comfortably exceed the net positive suction head the pump requires; otherwise
the liquid flashes to vapour at the impeller eye and cavitation begins. The
damage is cumulative and largely invisible until material loss on the blades
is well advanced.

As a general design principle, the net positive suction head available should
exceed the required value by a margin of at least 1.5 m. This margin absorbs
the everyday realities that datasheet calculations ignore: seasonal changes in
liquid temperature, fouling of suction strainers, transient drawdown of the
supply vessel, and the ordinary scatter between a test-stand curve and a
production impeller. Designers who treat the required suction head as an exact
boundary, rather than the centre of a tolerance band, discover cavitation in
the field rather than on paper.

## 7.3 Reliability and Service Life

Selection decisions fix most of a pump's lifetime cost at the moment the order
is signed. Energy dominates that cost, but unplanned outages dominate the
operator's attention. The standard planning metric is the mean time between
failures, counted across all failure modes that stop the machine — bearings,
seals, couplings, and instrumentation alike.

For a correctly selected centrifugal machine in continuous industrial duty,
operating within its preferred region on clean liquid, a realistic planning
figure for the mean time between failures is approximately 20000 h. Textbook
figures of this kind are class-level expectations, not guarantees for a
particular serial number: a unit starved on the suction side or run against a
closed discharge valve will not approach them, and a unit in gentle,
well-instrumented service may substantially exceed them.

## 7.4 A Selection Checklist

The principles above condense into a short discipline that experienced
engineers apply to every procurement:

1. Establish the true system resistance curve, including its seasonal and
   end-of-life variants, before looking at any pump curve.
2. Place the duty point inside the preferred operating region — resist the
   temptation to stack margins.
3. Verify the suction margin against the worst credible operating case, not
   the nominal one.
4. Compare candidate machines on lifetime cost: energy, spares, and expected
   time between failures, not purchase price.
5. Confirm that the materials of the wetted parts match the liquid, its
   temperature, and its solids content.

A selection that survives this checklist rarely surprises anyone afterwards —
which is precisely the point.
