import type { ComponentType } from 'react'
import { CalendarOff, MessageCircleQuestion, Quote, Scale } from 'lucide-react'
import { VERIFIED_PROMISE } from '../data/honesty'

interface Example {
  text: string
  mode: string
  measure: string
  Icon: ComponentType<{ className?: string }>
}

const EXAMPLES: readonly Example[] = [
  {
    text: 'artículo 127 del Código de los Niños y Adolescentes',
    mode: 'Cita exacta',
    measure: '1,000 de acierto',
    Icon: Quote,
  },
  {
    text: 'indemnización por despido arbitrario',
    mode: 'Término técnico',
    measure: 'medido aparte',
    Icon: Scale,
  },
  {
    text: '¿me pueden despedir por faltar tres días?',
    mode: 'Lenguaje corriente',
    measure: '0,773–0,818, medido',
    Icon: MessageCircleQuestion,
  },
  {
    text: 'qué decía el artículo 1969 en 2015',
    mode: 'Fuera de cobertura',
    measure: 'el corpus empieza en 2023',
    Icon: CalendarOff,
  },
]

export function Greeting() {
  return (
    <div className="mx-auto w-full max-w-2xl">
      <h1 className="text-center text-2xl font-semibold tracking-tight text-balance text-foreground md:text-[28px]">
        ¿Sobre qué norma necesitas certeza?
      </h1>
      <div className="mt-4 space-y-2 text-sm leading-relaxed text-muted-foreground">
        <p>{VERIFIED_PROMISE}</p>
        <p>
          Citar el artículo es lo que mejor funciona. Preguntar con tus propias palabras
          también: unas 8 de cada 10 preguntas en lenguaje corriente traen el artículo que
          las responde entre los diez primeros (0,773–0,818, medido). Traerlo no garantiza
          poder redactar la respuesta —cada cita se comprueba antes de enseñarse—, y la
          medida de cada vía va escrita al lado de su ejemplo.
        </p>
      </div>
    </div>
  )
}

export function Examples({ onChoose }: { onChoose: (text: string) => void }) {
  return (
    <div className="mx-auto w-full max-w-3xl px-8">
      <p className="mb-1 flex flex-wrap items-baseline gap-x-2 px-3">
        <span className="text-[11px] font-semibold tracking-wider text-muted-foreground uppercase">
          Consultas reales
        </span>
        <span className="text-[12px] text-muted-foreground">
          del juego de evaluación · con su medida al lado
        </span>
      </p>
      <div className="flex flex-col items-stretch gap-0.5">
        {EXAMPLES.map(({ text, mode, measure, Icon }) => (
          <button
            key={text}
            type="button"
            onClick={() => onChoose(text)}
            className="group flex cursor-pointer flex-col gap-0.5 rounded-xl px-3 py-2.5 text-left text-sm text-muted-foreground transition-colors outline-none hover:bg-muted hover:text-foreground focus-visible:ring-[3px] focus-visible:ring-ring/50 sm:flex-row sm:items-center sm:gap-3"
          >
            <span className="flex items-center gap-3 sm:contents">
              <Icon className="h-4 w-4 shrink-0 text-primary/80 transition-colors group-hover:text-primary" />
              <span className="min-w-0">{text}</span>
            </span>
            <span className="pl-7 text-xs text-muted-foreground sm:ml-auto sm:pl-0 sm:text-right">
              {mode} · {measure}
            </span>
          </button>
        ))}
      </div>
    </div>
  )
}
