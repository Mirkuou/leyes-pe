const MONTHS = [
  'ene',
  'feb',
  'mar',
  'abr',
  'may',
  'jun',
  'jul',
  'ago',
  'set',
  'oct',
  'nov',
  'dic',
]

export function shortDate(iso: string): string {
  const t = new Date(iso)
  if (Number.isNaN(t.getTime())) return iso
  const time = `${String(t.getHours()).padStart(2, '0')}:${String(t.getMinutes()).padStart(2, '0')}`
  const year = t.getFullYear() === new Date().getFullYear() ? '' : ` ${t.getFullYear()}`
  return `${t.getDate()} ${MONTHS[t.getMonth()]}${year} · ${time}`
}
