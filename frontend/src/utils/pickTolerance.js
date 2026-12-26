// Text only — the check itself uses the limits the server sends
// (KGS_TOLERANCE / PCS_TOLERANCE / SMALL_TARGET_PCT in pranera_roll/api/roll_pick.py). Keep in step.
export const KGS_TOLERANCE = 30
const SMALL_TARGET_PCT = 0.1
export const TOLERANCE_TEXT = 'fabric ±30 Kgs, collar ±150 Pcs, cuff ±300 Pcs, or 10% if that is less'

export function kgsRange(qty) {
  const q = Number(qty) || 0
  const t = Math.min(KGS_TOLERANCE, q * SMALL_TARGET_PCT)
  return q ? `${(q - t).toFixed(2)} – ${(q + t).toFixed(2)} kg` : '—'
}
