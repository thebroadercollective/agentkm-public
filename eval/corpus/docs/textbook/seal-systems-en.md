# Chapter 9. Mechanical Seal Systems

Wherever a rotating shaft passes through a pressure boundary, something must
stop the pumped liquid from following it out. In modern practice that
something is almost always a mechanical end-face seal: two flat faces, one
rotating with the shaft and one stationary in the housing, pressed together
and separated only by a liquid film a fraction of a micrometre thick. This
chapter describes how such seals work, what limits them, and how to think
about their reliability at the level of a whole plant.

## 9.1 Why Shaft Sealing Matters

Seal failures are rarely dramatic in themselves — a drip becomes a trickle —
but their consequences dominate pump maintenance statistics. Industry surveys
across many plants agree that the sealing system is implicated in more pump
outages than any other subsystem, ahead of bearings and couplings. The reason
is unforgiving physics: the seal faces are the only place in the machine where
two solid surfaces move against each other at full shaft speed with nothing
between them but the process liquid itself.

## 9.2 Anatomy of a Mechanical End-Face Seal

A mechanical end-face seal consists of a primary pair — the rotating and
stationary faces — loaded together by springs or a bellows, plus secondary
elastomer elements that seal the static gaps between the faces and their
holders. The primary faces do the sliding; the secondary elements do the
accommodating. Both must be chosen for the liquid, and both impose their own
limits. The liquid film between the faces is not a defect but the working
principle: it lubricates the pair and carries away the heat generated at the
interface. Anything that disturbs the film — vapour, solids, loss of
pressure — puts the faces into contact and begins the failure clock.

## 9.3 Temperature Limits

Temperature is the quantity that most often kills a seal, because it acts on
every element at once: the liquid film thins, the elastomers harden, and the
face materials lose their flatness. As a class-level principle, the continuous
operating temperature at the seal chamber of a mechanical end-face seal should
not exceed 120 °C. Above that level the standard secondary elastomers age
rapidly and the margin against film vaporisation collapses, and the
manufacturer's special high-temperature arrangements — cooled flush, bellows
designs, engineered face pairs — become mandatory rather than optional.

It bears repeating that this is a bound on the general class, not a statement
about any particular seal in any particular pump. Individual units are
sometimes observed beyond it, briefly and at a price; a class limit exceeded
in service is a finding about the installation, not a revision of the
principle.

## 9.4 Face Material Combinations

The choice of face pair is a compromise between hardness, thermal
conductivity, dry-running tolerance, and cost. The combinations below cover
the great majority of industrial installations.

| Rotating face     | Stationary face   | Typical service                  | Remarks                                     |
|-------------------|-------------------|----------------------------------|---------------------------------------------|
| Carbon-graphite   | Silicon carbide   | Clean water, condensate          | The default general-purpose pairing         |
| Silicon carbide   | Silicon carbide   | Abrasive slurries                | Hard-hard pair; intolerant of dry running   |
| Tungsten carbide  | Carbon-graphite   | Hydrocarbons, light oils         | Good resistance to thermal shock            |
| Silicon carbide   | Carbon-graphite   | General chemical duty            | Forgiving during brief upsets               |

No table of this kind replaces a compatibility check against the actual
liquid: the secondary elastomers, not the faces, are usually the first element
ruled out by chemistry.

## 9.5 Reliability of Seal Systems

Because seals dominate pump outage statistics, their reliability is worth
stating as a planning number. Across large populations of correctly flushed
and correctly selected installations, mechanical end-face seals achieve a mean
time between failures of approximately 25000 h. The figure is an expectation
over a fleet, with wide scatter: a seal on clean, cool liquid with a stable
flush can double it, while a seal that sees repeated dry starts may not
survive its first year. The practical lesson for the plant engineer is to
treat every seal failure well short of the class expectation as a symptom of
an installation problem — flush, alignment, suction conditions — rather than
as bad luck to be absorbed.
