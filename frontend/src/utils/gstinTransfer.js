// Shared by the GSTIN Transfer pages.

export const STATUSES = ['Pending', 'Draft Receipt', 'Partly Received', 'Received']
export const STATUS_CLASS = {
  Pending: 'pending', 'Draft Receipt': 'draft', 'Partly Received': 'partial', Received: 'received',
}

export const num = (n, d = 3) => (Number(n) || 0).toLocaleString('en-IN', { maximumFractionDigits: d })
export const money = n => '₹' + num(n, 0)
export function day(d) {
  if (!d) return ''
  const [y, m, dd] = String(d).slice(0, 10).split('-')
  return `${dd}-${m}-${y}`
}
export const deskUrl = (doctype, name) => `/app/${doctype}/${encodeURIComponent(name)}`

export function isPcs(uom) { return /^(pcs|nos)$/i.test((uom || '').trim()) }

// Totals per UOM: "250.7 Kgs + 500 Pcs"
export function qtyText(rows, field = 'qty') {
  const t = {}
  for (const r of rows) t[r.uom || ''] = (t[r.uom || ''] || 0) + (Number(r[field]) || 0)
  return Object.entries(t).map(([u, q]) => `${num(q)} ${u}`.trim()).join(' + ') || '0'
}

// Same reading as gstin_rules.parse_sticker:
// item#batch#lot#roll (QI sticker), item#x#roll (Roll sticker), or just the number.
export function parseSticker(value) {
  const parts = String(value || '').trim().split('#').map(p => p.trim())
  if (parts.length < 3) return { roll: parts.length === 2 ? '' : parts[0], batch: '', item: parts.length === 2 ? parts[0] : '' }
  return { roll: parts[parts.length - 1], batch: parts[1], item: parts[0] }
}

// Which of `rolls` a scan means.
//   { roll }              found
//   { roll, unsure }      number matches, but the sticker names another batch and
//                         item — ask before ticking
//   { error }             not here, or the number alone fits more than one roll
export function matchScan(value, rolls) {
  const s = parseSticker(value)
  if (!s.roll) return { error: 'This sticker has no roll number. Type the number printed on it.' }
  const hits = rolls.filter(r => String(r.roll).toLowerCase() === s.roll.toLowerCase())
  if (!hits.length) return { error: `Roll ${s.roll} is not on this invoice` }
  const exact = hits.find(r => s.batch && r.batch === s.batch)
  if (exact) return { roll: exact }
  if (hits.length > 1) {
    const byItem = hits.filter(r => s.item && r.item_code === s.item)
    if (byItem.length === 1) return { roll: byItem[0] }
    return { error: `Roll ${s.roll} is in ${hits.length} batches of this invoice. Scan its sticker, or tap the roll in the list.` }
  }
  if (!s.batch || hits[0].item_code === s.item) return { roll: hits[0] }
  return { roll: hits[0], unsure: `Sticker says ${s.item}, batch ${s.batch}. The list has roll ${s.roll} as ${hits[0].item_code}, batch ${hits[0].batch}.` }
}

export function groupByBatch(rolls) {
  const out = new Map()
  for (const r of rolls) {
    const k = `${r.item_code}|${r.batch}`
    if (!out.has(k)) out.set(k, { key: k, item_code: r.item_code, batch: r.batch, uom: r.uom, rolls: [] })
    out.get(k).rolls.push(r)
  }
  return [...out.values()]
}
