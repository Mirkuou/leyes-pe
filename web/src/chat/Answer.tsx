import { memo, useMemo, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { Components } from 'react-markdown'
import { Check, Copy } from 'lucide-react'
import type { Citation } from '../sse/contract'
import { LINK_CLASS } from './Articles'
import { answerToCopy } from './reference'
import { cn } from '../ui/cn'

interface Node {
  type: string
  value?: string
  children?: Node[]
  data?: { hName?: string; hProperties?: Record<string, unknown> }
}

const MARK_TAG = 'citation-mark'

const NO_CONTROLS = new Set(['link', 'linkReference', 'definition'])

const PATTERN_MARK = /\[(\d{1,2})\]/

const markNode = (mark: string): Node => ({
  type: 'citationMark',
  children: [{ type: 'text', value: mark }],
  data: { hName: MARK_TAG, hProperties: { mark } },
})

const ATTACHED_PUNCTUATION = /^[.,;:)\]»…]+/

function splitText(value: string): Node[] | null {
  const chunks = value.split(PATTERN_MARK)
  if (chunks.length === 1) return null
  const output: Node[] = []
  for (let i = 0; i < chunks.length; i++) {
    const chunk = chunks[i] ?? ''
    if (i % 2 === 1) {
      const next = chunks[i + 1] ?? ''
      const attached = ATTACHED_PUNCTUATION.exec(next)?.[0]
      if (attached) {
        chunks[i + 1] = next.slice(attached.length)
        output.push({
          type: 'markWithItsPunctuation',
          data: { hName: 'span', hProperties: { className: 'whitespace-nowrap' } },
          children: [markNode(chunk), { type: 'text', value: attached }],
        })
      } else {
        output.push(markNode(chunk))
      }
    } else if (chunk !== '') {
      output.push({ type: 'text', value: chunk })
    }
  }
  return output
}

function split(node: Node): void {
  const children = node.children
  if (!children) return
  const output: Node[] = []
  let change = false
  for (const child of children) {
    if (child.type === 'text' && typeof child.value === 'string') {
      const chunks = splitText(child.value)
      if (chunks) {
        change = true
        output.push(...chunks)
        continue
      }
    } else if (!NO_CONTROLS.has(child.type)) {
      split(child)
    }
    output.push(child)
  }
  if (change) node.children = output
}

const citationMarks = () => split

const PLUGINS = [remarkGfm, citationMarks]

interface Props {
  text: string
  citations: Citation[]
  onGoToCitation?: ((mark: number) => void) | undefined
  ordinals: Map<number, number>
}

function componentsOf(
  byMark: Map<number, Citation>,
  onGoToCitation: ((mark: number) => void) | undefined,
  ordinals: Map<number, number>,
): Components {
  const Mark = ({ mark }: { mark?: string }) => {
    const n = Number(mark)
    const citation = byMark.get(n)
    if (!citation) return <>[{mark}]</>

    const ordinal = ordinals.get(n) ?? n

    const shape =
      'inline-flex h-[18px] min-w-[18px] items-center justify-center rounded-md border px-1 -mr-0.5 align-baseline text-[11px] font-semibold tabular-nums select-none'

    if (!onGoToCitation)
      return (
        <span
          className={cn(shape, 'border-transparent bg-muted text-muted-foreground')}
          title={`${citation.article.reference} · esta marca no lleva a ningún sitio`}
        >
          {ordinal}
        </span>
      )

    return (
      <button
        type="button"
        onClick={() => onGoToCitation(n)}
        aria-label={`Cita ${ordinal}: ir a ${citation.article.reference}`}
        title={`Ir a ${citation.article.reference}`}
        className={cn(
          shape,
          'cursor-pointer border-primary/20 bg-primary/10 text-primary shadow-sm transition-colors outline-none',
          'hover:bg-primary/20 focus-visible:ring-[3px] focus-visible:ring-ring/50',
        )}
      >
        {ordinal}
      </button>
    )
  }

  return {
    [MARK_TAG]: Mark,
    p: ({ children }) => <p className="mb-3 leading-relaxed last:mb-0">{children}</p>,
    ul: ({ children }) => (
      <ul className="mb-3 list-disc space-y-1 pl-5 last:mb-0">{children}</ul>
    ),
    ol: ({ children }) => (
      <ol className="mb-3 list-decimal space-y-1 pl-5 last:mb-0">{children}</ol>
    ),
    li: ({ children }) => <li className="leading-relaxed">{children}</li>,
    strong: ({ children }) => <strong className="font-semibold">{children}</strong>,
    em: ({ children }) => <em className="italic">{children}</em>,
    h1: ({ children }) => <p className="mt-4 mb-2 font-semibold first:mt-0">{children}</p>,
    h2: ({ children }) => <p className="mt-4 mb-2 font-semibold first:mt-0">{children}</p>,
    h3: ({ children }) => <p className="mt-4 mb-2 font-semibold first:mt-0">{children}</p>,
    h4: ({ children }) => <p className="mt-4 mb-2 font-semibold first:mt-0">{children}</p>,
    blockquote: ({ children }) => (
      <blockquote className="mb-3 border-l border-border pl-3 text-muted-foreground italic last:mb-0">
        {children}
      </blockquote>
    ),
    hr: () => <hr className="my-4 border-border" />,
    a: ({ children, href }) => (
      <a
        href={href}
        target="_blank"
        rel="noreferrer"
        className="text-primary underline underline-offset-4 transition-colors hover:text-primary/80"
      >
        {children}
      </a>
    ),
    code: ({ children }) => (
      <code className="rounded border border-border/60 bg-muted px-1.5 py-0.5 font-mono text-[13px] text-foreground">
        {children}
      </code>
    ),
    pre: ({ children }) => (
      <pre className="mb-3 overflow-x-auto rounded-xl border border-border bg-muted/50 p-3 font-mono text-[13px] last:mb-0">
        {children}
      </pre>
    ),
    table: ({ children }) => (
      <div className="mb-3 overflow-x-auto rounded-xl border border-border last:mb-0">
        <table className="w-full border-collapse text-left text-[13px]">{children}</table>
      </div>
    ),
    thead: ({ children }) => (
      <thead className="border-b border-border bg-muted/60 text-muted-foreground">
        {children}
      </thead>
    ),
    th: ({ children }) => <th className="px-3 py-2 font-semibold">{children}</th>,
    td: ({ children }) => (
      <td className="border-t border-border/60 px-3 py-2">{children}</td>
    ),
  } as Components
}

export const Answer = memo(function Answer({ text, citations, onGoToCitation, ordinals }: Props) {
  const byMark = useMemo(() => new Map(citations.map((c) => [c.mark, c])), [citations])
  const components = useMemo(
    () => componentsOf(byMark, onGoToCitation, ordinals),
    [byMark, onGoToCitation, ordinals],
  )

  return (
    <div className="text-[15px] leading-relaxed text-foreground">
      <p className="mb-3 border-l border-border pl-2.5 text-[13px] text-muted-foreground">
        Redactado por el modelo: no obliga. Lo que obliga es el artículo citado.
      </p>
      <ReactMarkdown remarkPlugins={PLUGINS} components={components}>
        {text}
      </ReactMarkdown>
    </div>
  )
})

export function CopyAnswerButton({
  text,
  citations,
  ordinals,
}: {
  text: string
  citations: Citation[]
  ordinals: Map<number, number>
}) {
  const [copied, setCopied] = useState<boolean | null>(null)

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(answerToCopy(text, citations, ordinals))
      setCopied(true)
    } catch {
      setCopied(false)
    }
    window.setTimeout(() => setCopied(null), 1800)
  }

  return (
    <button type="button" className={cn(LINK_CLASS, 'mt-2')} onClick={() => void copy()}>
      {copied === true ? (
        <Check className="h-3.5 w-3.5 shrink-0" />
      ) : (
        <Copy className="h-3.5 w-3.5 shrink-0" />
      )}
      {copied === null
        ? 'Copiar la respuesta con sus citas'
        : copied
          ? 'Copiada con sus citas'
          : 'No se pudo copiar'}
    </button>
  )
}
