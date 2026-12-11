// Tasas de cambio del día (USD y EUR en pesos), cuánto se movieron desde ayer
// y un convertidor rápido entre COP, USD y EUR.
import { useState } from 'react'
import api from '../api'
import Sheet from './Sheet'
import { CampoMonto, Segmentado } from './Controles'
import { formatCOP } from '../utils/formato'
import { MONEDAS, NOMBRE_MONEDA, formatMoneda } from '../utils/moneda'

const FILAS = [
  { moneda: 'USD', nombre: 'Dólar', sigla: 'US$', color: '#30D158' },
  { moneda: 'EUR', nombre: 'Euro', sigla: '€', color: '#0A84FF' },
]

const hace = (iso) => {
  const min = Math.round((Date.now() - new Date(iso)) / 60000)
  if (min < 1) return 'hace un momento'
  if (min < 60) return `hace ${min} min`
  const h = Math.round(min / 60)
  return h < 24 ? `hace ${h} h` : `hace ${Math.round(h / 24)} días`
}

export default function TasasSheet({ abierto, onCerrar }) {
  const [datos, setDatos] = useState(null)
  const [error, setError] = useState(false)
  const [de, setDe] = useState('USD')
  const [valor, setValor] = useState('1')

  // Al abrir se piden las tasas de nuevo: el servidor las refresca si están viejas
  const [abiertoAntes, setAbiertoAntes] = useState(false)
  if (abierto !== abiertoAntes) {
    setAbiertoAntes(abierto)
    if (abierto) {
      setError(false)
      api.get('/tasas/').then(r => setDatos(r.data)).catch(() => setError(true))
    }
  }

  const tasas = datos?.tasas
  const enPesos = (n, m) => (m === 'COP' ? n : n * (tasas?.[m] || 0))
  const convertir = (n, desde, hacia) => {
    const cop = enPesos(n, desde)
    return hacia === 'COP' ? Math.round(cop) : Math.round((cop / tasas[hacia]) * 100) / 100
  }
  const numero = Number(valor) || 0

  return (
    <Sheet abierto={abierto} onCerrar={onCerrar} titulo="Tasas de cambio">
      {error && !datos ? (
        <p className="texto-nota" style={{ padding: '8px 4px 16px' }}>No se pudieron cargar las tasas. Revisa tu conexión.</p>
      ) : !tasas ? (
        <div className="skeleton" style={{ height: 120, borderRadius: 16, marginBottom: 16 }} aria-busy="true" />
      ) : (
        <>
          <div className="lista-grupo" style={{ background: 'var(--card-hover)' }}>
            {FILAS.map(f => {
              const v = datos.variacion?.[f.moneda]
              return (
                <div key={f.moneda} className="fila" style={{ minHeight: 64 }}>
                  <span className="mosaico" style={{ background: f.color + '26', color: f.color, fontWeight: 700, fontSize: 13 }}>{f.sigla}</span>
                  <div className="fila-cuerpo">
                    <p className="fila-titulo" style={{ fontWeight: 600 }}>{f.nombre}</p>
                    <p className="fila-sub">1 {f.moneda}</p>
                  </div>
                  <span style={{ textAlign: 'right', flexShrink: 0 }}>
                    <span className="cifra" style={{ display: 'block', fontWeight: 700, fontSize: 18 }}>
                      {formatCOP(tasas[f.moneda])}
                    </span>
                    {v != null && Math.round(v) !== 0 && (
                      <span className="texto-mini cifra" style={{ display: 'block' }}>
                        {v > 0 ? '▲' : '▼'} {formatCOP(Math.abs(v))} desde ayer
                      </span>
                    )}
                  </span>
                </div>
              )
            })}
          </div>
          <p className="campo-ayuda" style={{ marginBottom: 24 }}>
            Actualizada {hace(datos.actualizada)} · {datos.fuente}. Tu banco puede cobrar una tasa un poco distinta.
          </p>

          <h3 className="seccion-label">Convertir</h3>
          <div className="campo" style={{ marginBottom: 12 }}>
            <Segmentado etiqueta="Moneda a convertir" opciones={MONEDAS} valor={de} onChange={setDe} />
          </div>
          <label className="sr-only" htmlFor="convertir-monto">Monto en {NOMBRE_MONEDA[de]}</label>
          <CampoMonto id="convertir-monto" moneda={de} valor={valor} onChange={setValor} />
          <div className="lista-grupo" style={{ background: 'var(--card-hover)', marginTop: 12 }} aria-live="polite">
            {MONEDAS.filter(m => m.valor !== de).map(m => (
              <div key={m.valor} className="fila" style={{ minHeight: 48 }}>
                <span className="fila-cuerpo texto-cuerpo">En {NOMBRE_MONEDA[m.valor]}</span>
                <span className="cifra" style={{ fontWeight: 600 }}>{formatMoneda(convertir(numero, de, m.valor), m.valor)}</span>
              </div>
            ))}
          </div>
        </>
      )}
    </Sheet>
  )
}
