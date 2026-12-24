import {
  ART_16,
  ART_DCF_First,
  ART_22,
  ART_25,
  ART_38,
  REPEALED_ART,
  NEIGHBORS,
  REPEALED_BY,
  REPEAL_DATE,
  REPEAL_NOTE,
} from '../data/corpus'
import type { Article, StreamEvent } from './contract'

const sleep = (ms: number, signal: AbortSignal) =>
  new Promise<void>((resolve, reject) => {
    if (signal.aborted) return reject(new DOMException('cancelled', 'AbortError'))
    const t = setTimeout(() => {
      signal.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    const onAbort = () => {
      clearTimeout(t)
      reject(new DOMException('cancelled', 'AbortError'))
    }
    signal.addEventListener('abort', onAbort, { once: true })
  })

const LABOR_PROSE = [
  'No por faltar tres días sin más. El despido de un trabajador del régimen privado exige',
  'causa justa contemplada en la ley y debidamente comprobada, relacionada con su capacidad',
  'o con su conducta, y la demostración corresponde al empleador [1]. La falta grave que',
  'cubre las inasistencias es el abandono de trabajo por más de tres días consecutivos, o',
  'las ausencias injustificadas por más de cinco días en un período de treinta días',
  'calendario [2]. Tres días de falta no alcanzan ese supuesto: el literal exige superarlos,',
  'no igualarlos. Si el despido se produce sin causa justa demostrada, la indemnización',
  'equivale a una remuneración y media ordinaria mensual por cada año completo de servicios,',
  'con un máximo de doce remuneraciones [3].',
].join(' ')

const EXPANDED_TERMS = [
  'falta grave',
  'abandono de trabajo',
  'inasistencia injustificada',
  'causa justa de despido',
]

const SUBQUESTIONS = [
  '¿qué faltas justifican el despido?',
  '¿cuántos días de inasistencia se exigen?',
  '¿qué indemnización corresponde por despido arbitrario?',
]

export type Scenario = 'answer' | 'repealed' | 'no_answer'

const withoutAccents = (text: string) =>
  text
    .toLowerCase()
    .normalize('NFD')
    .replace(/[̀-ͯ]/g, '')
    .replace(/[¿¡]/g, '')

export function scenarioOf(question: string): Scenario {
  const p = withoutAccents(question)

  const citesTheRepealed =
    p.includes('27337') ||
    p.includes('adopcion') ||
    (p.includes('127') && (p.includes('nino') || p.includes('adolescente')))
  if (citesTheRepealed) return 'repealed'

  if (
    /\b(19|20)\d{2}\b/.test(p.replace(/202[3-6]/g, '')) ||
    p.includes('jurisprudencia') ||
    p.includes('cuanto cuesta')
  ) {
    return 'no_answer'
  }

  return 'answer'
}

const FOLLOW_UP = /^(y|entonces)\b|\b(eso|ese|esa|esos|esas)\b/

function rewritingOf(question: string, scenario: Scenario): string | null {
  if (!FOLLOW_UP.test(withoutAccents(question))) return null
  return scenario === 'repealed'
    ? '¿sigue vigente el artículo 127 del Código de los Niños y Adolescentes?'
    : '¿puede el empleador despedir por inasistencias en el régimen laboral privado?'
}

const RETRIEVED: Article[] = [ART_22, ART_25, ART_38, ART_16, ART_DCF_First]

export async function* simulate(
  question: string,
  signal: AbortSignal,
  literal = false,
): AsyncGenerator<StreamEvent> {
  const scenario = scenarioOf(question)
  const rewritten = literal ? null : rewritingOf(question, scenario)

  if (rewritten !== null) {
    yield { event: 'stage', stage: 'reformulando', question: rewritten }
    await sleep(900, signal)
  }

  yield { event: 'stage', stage: 'clasificando' }
  await sleep(380, signal)

  if (scenario === 'repealed') {
    await sleep(520, signal)
    yield {
      event: 'repealed',
      article: REPEALED_ART,
      provenance: 'nota_del_editor',
      repealed_by: REPEALED_BY,
      date: REPEAL_DATE,
      note: REPEAL_NOTE,
    }
    return
  }

  yield {
    event: 'stage',
    stage: 'expandiendo',
    terms: EXPANDED_TERMS,
    subquestions: SUBQUESTIONS,
  }
  await sleep(640, signal)

  yield { event: 'stage', stage: 'recuperando' }
  await sleep(430, signal)

  yield {
    event: 'articles',
    articles: RETRIEVED,
    mode: 'natural',
    neighbors: NEIGHBORS,
  }

  if (scenario === 'no_answer') {
    yield { event: 'stage', stage: 'redactando' }
    await sleep(4200, signal)
    yield { event: 'stage', stage: 'verificando', done: 0, total: 2 }
    await sleep(900, signal)
    yield { event: 'stage', stage: 'verificando', done: 2, total: 2 }
    await sleep(700, signal)
    yield {
      event: 'no_answer',
      reason: 'citas_no_verificables',
      articles: RETRIEVED,
      failed: [
        {
          mark: 1,
          reason: 'no_recuperada',
          assertion:
            'El plazo de caducidad para impugnar el despido es de treinta días hábiles [1].',
          article: null,
        },
        {
          mark: 2,
          reason: 'no_sostenida',
          assertion:
            'La indemnización se calcula sobre la remuneración de los últimos doce meses [2].',
          article: ART_38,
        },
      ],
    }
    return
  }

  yield { event: 'stage', stage: 'redactando' }
  await sleep(5400, signal)

  const total = 3
  for (let done = 0; done <= total; done++) {
    yield { event: 'stage', stage: 'verificando', done, total }
    if (done < total) await sleep(780, signal)
  }
  await sleep(320, signal)

  yield {
    event: 'answer',
    text: LABOR_PROSE,
    citations: [
      {
        mark: 1,
        article: ART_22,
        verdict: 'sostiene',
        assertion:
          'El despido de un trabajador del régimen privado exige causa justa contemplada en la ley y debidamente comprobada, relacionada con su capacidad o con su conducta, y la demostración corresponde al empleador [1].',
      },
      {
        mark: 2,
        article: ART_25,
        verdict: 'sostiene',
        assertion:
          'La falta grave que cubre las inasistencias es el abandono de trabajo por más de tres días consecutivos, o las ausencias injustificadas por más de cinco días en un período de treinta días calendario [2].',
      },
      {
        mark: 3,
        article: ART_38,
        verdict: 'sostiene',
        assertion:
          'Si el despido se produce sin causa justa demostrada, la indemnización equivale a una remuneración y media ordinaria mensual por cada año completo de servicios, con un máximo de doce remuneraciones [3].',
      },
    ],
    failed: [],
  }
}
