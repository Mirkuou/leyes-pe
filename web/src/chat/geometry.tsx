import type { ValidityAction } from '../sse/contract'

const ANGLE: Record<ValidityAction, number> = {
  derogado: 52,
  modificado: 72,
  sustituido: 88,
  incorporado: 104,
  rectificado: 120,
  otro: 136,
}

export const ACTION_LABEL: Record<ValidityAction, string> = {
  derogado: 'Deroga',
  modificado: 'Modifica',
  sustituido: 'Sustituye',
  incorporado: 'Incorpora',
  rectificado: 'Rectifica',
  otro: 'Afecta',
}

export function Arrow({ action, height = 14 }: { action: ValidityAction; height?: number }) {
  const degrees = ANGLE[action]
  const middle = ((degrees / 2) * Math.PI) / 180
  const long = 11
  const cx = 13
  const cy = height / 2
  const dx = cx - long * Math.cos(middle)
  const dy = long * Math.sin(middle)
  return (
    <svg
      width={16}
      height={height}
      viewBox={`0 0 16 ${height}`}
      aria-hidden="true"
      focusable="false"
    >
      <polygon
        points={`${cx},${cy} ${dx},${cy - dy} ${dx},${cy + dy}`}
        fill="currentColor"
      />
    </svg>
  )
}
