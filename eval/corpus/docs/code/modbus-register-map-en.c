/*
 * Modbus RTU register map for the pump-station control cabinet.
 *
 * Holding-register layout shared by the PKL-40 pump controller and the
 * Delta-2 pressure regulator. Addresses are zero-based; all multi-register
 * values are big-endian per the Modbus spec.
 *
 * Power notes (from the vendor datasheets, mirrored here so cabinet wiring
 * reviews can grep one file):
 *   - PKL-40 pump controller: rated supply voltage 24 V DC, cabinet rail A.
 *   - Delta-2 pressure regulator: rated supply voltage 24 V DC as well, but
 *     it is fed from rail B so a rail-A brownout cannot drop both devices.
 */

#include <stdint.h>

/* Supply-voltage constants, millivolts (both devices are 24 V nominal). */
#define PKL40_SUPPLY_MV 24000u /* PKL-40 pump controller, rail A */
#define DELTA2_SUPPLY_MV 24000u /* Delta-2 pressure regulator, rail B */
#define SUPPLY_TOLERANCE_MV 1000u /* alarm outside nominal +/- 1 V */

/* --- PKL-40 pump controller: holding registers 0x0000..0x001F ---------- */
#define REG_PKL40_STATUS 0x0000u /* bitfield, see STATUS_* below */
#define REG_PKL40_SETPOINT 0x0001u /* flow setpoint, 0.1 L/s units */
#define REG_PKL40_ACTUAL_FLOW 0x0002u /* measured flow, 0.1 L/s units */
#define REG_PKL40_SUPPLY_MV 0x0003u /* measured supply, millivolts */
#define REG_PKL40_FW_VERSION 0x0004u /* BCD, e.g. 0x0214 = 2.1.4 */

/* --- Delta-2 pressure regulator: holding registers 0x0100..0x011F ------ */
#define REG_DELTA2_STATUS 0x0100u
#define REG_DELTA2_PRESSURE 0x0101u /* line pressure, kPa */
#define REG_DELTA2_SUPPLY_MV 0x0102u /* measured supply, millivolts */
#define REG_DELTA2_PROFILE 0x0103u /* 0 = standard, 1 = fast */

/* STATUS_* bits, common to both devices. */
#define STATUS_RUNNING 0x0001u
#define STATUS_SUPPLY_ALARM 0x0002u /* supply outside 24 V +/- tolerance */
#define STATUS_COMM_TIMEOUT 0x0004u

static inline uint16_t supply_alarm(uint16_t measured_mv, uint16_t nominal_mv)
{
    uint16_t lo = (uint16_t)(nominal_mv - SUPPLY_TOLERANCE_MV);
    uint16_t hi = (uint16_t)(nominal_mv + SUPPLY_TOLERANCE_MV);
    return (measured_mv < lo || measured_mv > hi) ? STATUS_SUPPLY_ALARM : 0u;
}
