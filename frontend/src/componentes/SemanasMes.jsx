// Gráficas → Mes: cada semana (lunes a domingo, completa) frente al tope semanal.
// Tocar una semana abre su detalle: los gastos de cada día y en qué se fue.
import { useEffect, useState } from 'react'
import { toast } from 'sonner'
import api from '../api'
import Icono from './Icono'
import { DetalleSemanaSheet } from './Semana'
import { formatCOP } from '../utils/formato'
import { COLOR_ESTADO, rangoSemana } from '../utils/semana'

export default function SemanasMes() {
  const [datos, setDatos] = useState(null)
  const [detalle, setDetalle] = useState(null)
  const [abriendo, setAbriendo] = useState(null)

  useEffect(() => {
    let vivo = true
    api.get('/semana/mes/').then(r => { if (vivo) setDatos(r.data) }).catch(() => {})
    return () => { vivo = false }
  }, [])

  const abrir = async (semana) => {
    setAbriendo(semana.inicio)
    try {
      const { data } = await api.get('/semana/', { params: { fecha: semana.inicio } })
      setDetalle(data)
    } catch {
      toast.error('No se pudo abrir la semana')
    } finally {
      setAbriendo(null)
    }
  }

  if (!datos) return <div className="skeleton" style={{ height: 230, borderRadius: 20 }} aria-busy="true" />
  const { tope, semanas, promedio } = datos
  // Sin tope, las barras se comparan con la semana de más gasto
  const referencia = tope || Math.max(...semanas.map(s => s.gastado), 1)

  return (
    <section className="card" style={{ padding: 16 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', marginBottom: 10, padding: '0 2px' }}>
        <h2 className="texto-nota" style={{ fontWeight: 500 }}>Semanas del mes</h2>
        <span className="texto-mini cifra">{tope ? `Tope ${formatCOP(tope)}` : `Promedio ${formatCOP(promedio)}`}</span>
      </div>

      <div className="semanas-mes">
        {semanas.map(s => {
          const uso = s.gastado / referencia
          const color = tope ? COLOR_ESTADO[s.estado] : 'var(--acento)'
          return (
            <button
              key={s.inicio}
              type="button"
              className="semana-fila"
              data-futura={s.futura || undefined}
              disabled={s.futura}
              onClick={() => abrir(s)}
              aria-label={`Semana del ${rangoSemana(s)}: ${formatCOP(s.gastado)}${tope ? ` de ${formatCOP(tope)}` : ''}`}
            >
              <span className="semana-fila-cabeza">
                <span className="texto-nota" style={{ color: 'var(--texto-primario)', fontWeight: s.actual ? 600 : 400 }}>
                  {rangoSemana(s)}{s.actual && <span className="texto-mini"> · en curso</span>}
                </span>
                <span className="cifra" style={{ fontWeight: 600, color: s.estado === 'pasado' ? 'var(--gasto)' : undefined }}>
                  {s.futura ? '—' : formatCOP(s.gastado)}
                  {tope && !s.futura && <span className="texto-mini" style={{ fontWeight: 500 }}> {Math.round(uso * 100)} %</span>}
                </span>
              </span>
              <span className="progress-track" role="presentation" style={{ display: 'block', height: 6 }}>
                <span className="progress-fill" style={{ display: 'block', transform: `scaleX(${Math.min(uso, 1)})`, background: color }} />
              </span>
              {abriendo === s.inicio && <span className="sr-only">Abriendo…</span>}
            </button>
          )
        })}
      </div>
      <p className="texto-mini" style={{ marginTop: 10, textAlign: 'center', display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 4 }}>
        <Icono nombre="info" size={12} />
        Semanas completas de lunes a domingo, como el tope. Toca una para ver cada día.
      </p>

      <DetalleSemanaSheet abierto={!!detalle} onCerrar={() => setDetalle(null)} datos={detalle} />
    </section>
  )
}
