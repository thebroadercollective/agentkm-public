# TD-77 — Orion Program Consolidated Engineering Notes (EN)

This technical note collects engineering clarifications for the Orion
modernization program. Each section addresses a recurring source of
confusion in the project files. Values are quoted from the governing
documents; where sources disagree, the disagreement is stated explicitly.

## 1. Nasos-3000 efficiency depends on impeller trim

The hydraulic efficiency of the Nasos-3000 depends on the installed impeller trim. With the full 265 mm impeller the datasheet lists a hydraulic efficiency of 78 %, while the reduced 240 mm trim reaches only 71 %. Orders that omit the trim designation have already caused disputes during acceptance runs.

## 2. Vikhr-120 flow depends on impeller option

For slurry duty the Vikhr-120 is offered with two impeller options. With the standard impeller the pump delivers a maximum flow of 80 L/s; with the reduced impeller the maximum flow drops to 64 L/s. The Vikhr-120 is a slurry pump, and it must not be confused with the corrosion-resistant Vikhr-120K, which is a separate model.

## 3. Vikhr-120 power draw by duty mode

Power draw of the Vikhr-120 depends on the duty mode. In nominal duty the motor consumes 30 kW; in peak duty the power consumption rises to 38 kW. Sizing the feeder cable for the nominal figure alone is a known commissioning mistake at both sites.

## 4. PKL-40 timing figures are firmware-scoped

Under firmware 2.1 the PKL-40 controller guarantees a response time of 40 ms. The scan cycle is fixed at 20 ms and does not depend on the firmware line. Readers should note that the Russian edition of the manual describes firmware 3.0 and therefore quotes a different response time.

## 5. Nasos-3000 reliability differs by site

Field reliability of the Nasos-3000 differs sharply between the two installations. At the Sever pumping station the survey recorded an MTBF of 18000 h; at the Baltika coastal terminal the same model reached an MTBF of 26000 h. Quoting a single fleet-wide MTBF for this pump is therefore misleading.

## 6. Two scan profiles for the Delta-2, and two meanings of Delta

The Delta-2 pressure regulator ships with two scan profiles. In the fast profile the scan cycle is 10 ms; in the standard profile the scan cycle is 50 ms. In our documents Delta may also mean Delta Fluid Controls, the company that was confirmed as selected supplier for the regulator batch — the register should name the unit, not just the brand.

## 7. Measured vs specified flow on the autumn campaign

During the autumn test campaign the delivered flow of the Nasos-3000 was measured at approximately 118 L/s, against the datasheet maximum flow of 120 L/s. The measured figure is preliminary and will be re-checked after the suction strainer is cleaned.

## 8. Design guideline vs field survey on MTBF

As a design guideline, a well-maintained centrifugal pump achieves an MTBF of approximately 20000 h. The modernized Nasos-3000M exceeded this figure in practice: the field survey reports an MTBF of 21000 h for the modernized units.

## 9. DF-7 sensor lag inside the loop budget

Bench checks of the DF-7 flow sensor showed a response time of approximately 5 ms, matching the configured response time of 5 ms in the telemetry parser. The PKL-40 controller uses the DF-7 sensor on loop 2, so the sensor lag is already inside the control budget.

## 10. Mercury: the pump and the company

Two different things are called Mercury in the project records. The Mercury P-50 dosing pump delivers a maximum flow of 0.5 L/s at a rated pressure of 6 MPa. Mercury Hydraulics Ltd, by contrast, is a company: the catalog page lists the firm as authorized distributor for the P-50 line.

## 11. Atlas: the tool and the vendor

During the incident review the Atlas configuration tool was running firmware version 7.0.3. That Atlas is our in-house software. Atlas Industrial LLC is the pump vendor which the supply agreement designates as approved supplier. Mixing the two names in tickets keeps producing mis-routed requests.

## 12. Orion: the program and the test rig

The name Orion is overloaded in the program files. The Orion modernization program must reach commissioning by 30 September 2025 under the supply agreement. The Orion hydraulic test rig, in contrast, is laboratory equipment: its Russian nameplate states a maximum inlet pressure of 6,3 МПа, and the equipment register (реестр оборудования) repeats the same value.

## 13. NPSH margin: rule of thumb, standard, and datasheet

Textbook guidance says a centrifugal pump should keep an NPSH margin of 1.5 m above the required value. STP-7412 turns the same figure into an acceptance requirement: an NPSH margin of 1.5 m is mandatory at the rated point. For the Nasos-3000 the datasheet gives an NPSH required of 3.5 m, and the Nasos-3000 conforms to STP-7412 in this respect.

## 14. Seal class limit vs the July observation

The seal-systems textbook states a general service limit for a mechanical end-face seal: a maximum operating temperature of 120 °C. During the July incident, however, the GT-80 seal was observed running at 135 °C for roughly forty minutes. Whether the class limit is conservative or the reading was wrong is still open with the vendor. The GT-80 cartridge is part of the Nasos-3000M seal assembly.

## 15. Cavitation margins: finding vs guidance

The cavitation field study found that cavitation does not begin while the NPSH margin stays above 1.2 m; the authors mark this as a finding valid for cold water only. General selection guidance still recommends an NPSH margin of 1.5 m. On Nasos-3000 unit NS3-014 the study measured an NPSH required of 4.2 m.

## 16. DF-7 inlet pressure: two authorities disagree

There is an unresolved discrepancy for the DF-7 flow sensor. TR-1108 lists a maximum inlet pressure of 1.6 MPa, while the wiring annex of the PKL-40 manual states a maximum inlet pressure of 2 MPa for the same sensor. Until the standards group rules on the conflict, installation crews apply the lower figure. The DF-7 conforms to TR-1108 as certified.

## 17. Orion schedule signals

As of the March review the Orion program was reported as on schedule, though the planner flagged that assessment as tentative pending the pump deliveries. The commissioning date recorded as a decision in the kickoff thread — 1 June 2025 — remains the working date for the program plan.

## 18. Noise figures at acceptance

STP-7412 requires that the Nasos-3000 stay within a noise level of 80 dB(A) at one metre. For comparison, the latest flow-test spreadsheet logs the Vikhr-120 at a noise level of 79 dB(A) under the same measurement setup, so both units currently sit near the acceptance boundary.

## 19. NS-3000M seal material: decision vs supplement

Seal material for the NS-3000M is a live conflict. The Orion kickoff email records a decision to fit FKM seals, while the Russian supplement (дополнение к паспорту) still specifies фторопласт (PTFE). Procurement has so far been buying to the supplement.

## 20. Efficiency: theory vs acceptance floor

In the ideal case a modern centrifugal pump can reach an efficiency of approximately 85 %. Acceptance practice is deliberately more modest: STP-7412 only requires an efficiency of 70 % at the duty point, leaving headroom for wear and off-design operation.

## 21. Nasos-3000 warranty terms diverge

Warranty terms for the Nasos-3000 do not line up. The Nova supply agreement requires a warranty period of 24 months, while the printed datasheet still specifies a warranty period of 18 months. Legal reads the contract as governing; engineering keeps citing the datasheet in RMA letters.

## 22. Sever: the vendor and the site

Sever Arctic Systems is a supplier; the Sever pumping station is a facility. They are unrelated despite the shared name. The survey MTBF of 18000 h discussed above refers to Nasos-3000 units at the Sever pumping station, not to any equipment made by Sever Arctic Systems.

## 23. ATEX status of the Vikhr line

The supply agreement is explicit that the Vikhr-120 must be delivered ATEX certified for zone 2 service. The base datasheet does not carry the marking today; certification work is being done on the Vikhr-120K variant first, and the two models must not be conflated in the compliance tracker.

