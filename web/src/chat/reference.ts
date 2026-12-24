import type { Article, Citation } from '../sse/contract'

const PROVISION_BLOCK: Record<string, string> = {
  DCF: 'Disposición Complementaria Final',
  DCT: 'Disposición Complementaria Transitoria',
  DCD: 'Disposición Complementaria Derogatoria',
  DCM: 'Disposición Complementaria Modificatoria',
  DC: 'Disposición Complementaria',
  DTE: 'Disposición Transitoria Especial',
  DT: 'Disposición Transitoria',
  DD: 'Disposición Derogatoria',
  DM: 'Disposición Modificatoria',
  DF: 'Disposición Final',
}

export function readableReference(article: Article): string {
  const hyphen = article.number.indexOf('-')
  if (hyphen < 1) return article.reference
  const prefix = article.number.slice(0, hyphen)
  const block = PROVISION_BLOCK[prefix]
  if (!block) return article.reference
  const ordinal = article.number.slice(hyphen + 1)
  const n = article.law
  return `${n.kind} ${n.number}, ${ordinal} ${block}`
}

export function hierarchyOf(article: Article): string | null {
  if (!article.hierarchy) return null
  const parts = Object.values(article.hierarchy).filter(Boolean)
  return parts.length ? parts.join(' · ') : null
}

function statusWord(article: Article): string {
  return article.status === 'vigente'
    ? 'vigente'
    : article.status === 'modificado'
      ? 'texto modificado'
      : 'DEROGADO'
}

export function textToCopy(article: Article): string {
  const lines = [
    `${readableReference(article)} (${statusWord(article)})`,
    '',
    article.text.trim(),
  ]
  if (article.law.source_url) lines.push('', `Fuente: ${article.law.source_url}`)
  return lines.join('\n')
}

export function ordinalsOf(text: string, citations: Citation[]): Map<number, number> {
  const withCitation = new Set(citations.map((c) => c.mark))
  const order: number[] = []
  for (const m of text.matchAll(/\[(\d{1,2})\]/g)) {
    const n = Number(m[1])
    if (withCitation.has(n) && !order.includes(n)) order.push(n)
  }
  for (const c of [...citations].sort((a, b) => a.mark - b.mark)) {
    if (!order.includes(c.mark)) order.push(c.mark)
  }
  return new Map(order.map((mark, i) => [mark, i + 1]))
}

export function answerToCopy(
  text: string,
  citations: Citation[],
  ordinals: Map<number, number>,
): string {
  const prose = text.replace(/\[(\d{1,2})\]/g, (literal, digits: string) => {
    const ordinal = ordinals.get(Number(digits))
    return ordinal === undefined ? literal : `[${ordinal}]`
  })
  const lines = [prose.trim()]
  if (citations.length) {
    const byOrdinal = [...citations].sort(
      (a, b) => (ordinals.get(a.mark) ?? 99) - (ordinals.get(b.mark) ?? 99),
    )
    lines.push('', 'Citas:')
    for (const citation of byOrdinal) {
      const ordinal = ordinals.get(citation.mark)
      lines.push(
        `[${ordinal ?? citation.mark}] ${readableReference(citation.article)} (${statusWord(citation.article)})`,
      )
    }
  }
  lines.push('', 'Redactado por el modelo: no obliga. Lo que obliga es el artículo citado.')
  return lines.join('\n')
}

export function citationAnchor(index: number, mark: number): string {
  return `cita-${index}-${mark}`
}

export function longDate(iso: string | null): string {
  if (!iso) return 'sin fecha en el catálogo'
  const [a, m, d] = iso.split('-')
  const months = [
    'enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio',
    'julio', 'agosto', 'setiembre', 'octubre', 'noviembre', 'diciembre',
  ]
  const im = Number(m) - 1
  return a && d && months[im] ? `${Number(d)} de ${months[im]} de ${a}` : iso
}
