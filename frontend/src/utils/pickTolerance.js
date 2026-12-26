// Text only — the check itself uses the limits the server sends
// (KGS_TOLERANCE / PCS_TOLERANCE in pranera_roll/api/roll_pick.py). Keep in step.
export const KGS_TOLERANCE = 30
export const TOLERANCE_TEXT = 'fabric ±30 Kgs, collar ±150 Pcs, cuff ±300 Pcs'

export function kgsRange(qty) {
  const q = Number(qty) || 0
  return q ? `${Math.max(q - KGS_TOLERANCE, 0).toFixed(2)} – ${(q + KGS_TOLERANCE).toFixed(2)} kg` : '—'
}
