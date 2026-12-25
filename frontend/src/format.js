const number = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 2 })
const twoDecimals = new Intl.NumberFormat('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const day = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' })
// Numbers that name something: 10501 is review 10501, not 10,501 of anything.
const NOT_A_QUANTITY = /(^|[_ ])(id|year|pincode|phone)$/i

export const formatNumber = (value) => number.format(value)

// `decimals`: the column has fractions, so every number shows two decimals and the digits line up.
export function formatCell(value, column, decimals) {
  if (value === null) return '–'
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  if (typeof value === 'number') {
    if (NOT_A_QUANTITY.test(column)) return String(value)
    return decimals ? twoDecimals.format(value) : formatNumber(value)
  }
  if (/^\d{4}-\d\d-\d\d$/.test(value)) return day.format(new Date(`${value}T00:00:00Z`))
  return String(value)
}

export function columnTitle(name) {
  const text = name.replace(/_+/g, ' ').replace(/\bid\b/gi, 'ID').trim()
  return text && text !== '?column?' ? text[0].toUpperCase() + text.slice(1) : 'Result'
}

export const formatTime = (iso) =>
  new Date(iso).toLocaleString('en-GB', { weekday: 'short', hour: '2-digit', minute: '2-digit' })

export const percent = (share) => (share === null || share === undefined ? '–' : `${Math.round(share * 100)}%`)
