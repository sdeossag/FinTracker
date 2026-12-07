// Formulario compartido por Nueva y Editar transacción.
// Patrón de iOS para crear algo (Calendario, Contactos): tipo y monto arriba,
// y los datos en una lista agrupada — etiqueta a la izquierda, valor a la derecha.
import { Fragment } from 'react'
import { Link } from 'react-router-dom'
import Icono from './Icono'
import { CampoMonto, Segmentado } from './Controles'
import { COLOR_TIPO, TIPOS_TRANSACCION, casoMoneda, conTipo, monedaDelMonto, usaDestino, usaOrigen } from '../utils/transaccion'
import { esDeuda } from '../utils/cuentas'
import { formatCOP } from '../utils/formato'
import { MONEDAS, NOMBRE_MONEDA, aPesos, esExtranjera, formatMoneda, useTasas } from '../utils/moneda'

// [origen, destino] según el tipo
const ETIQUETA_CUENTA = {
  gasto: ['Pagado con', null],
  ingreso: [null, 'Entra a'],
  ahorro: ['Sale de', 'Entra a'],
  transferencia: ['Desde', 'Hacia'],
}

// Las más usadas en Colombia primero; el selector del sistema muestra la lista completa
const OPCIONES_CUOTAS = [1, 2, 3, 4, 5, 6, 9, 12, 18, 24, 36, 48]

const GRUPOS_CUENTA = [
  { etiqueta: 'Cuentas', tipos: ['activo'] },
  { etiqueta: 'Tarjetas de crédito', tipos: ['credito'] },
  { etiqueta: 'Deudas', tipos: ['pasivo'] },
]

export default function TransaccionForm({
  form, onCambio, cuentas, categorias, errores = {}, autoFocusMonto = false, cargando = false,
}) {
  const set = (campo) => (e) => onCambio({ [campo]: e.target.value })
  const categoriasTipo = categorias.filter(c => c.tipo === form.tipo)
  const color = COLOR_TIPO[form.tipo]

  // Moneda: la de la cuenta, o la que elijas para una compra en el exterior con cuenta en pesos
  const caso = casoMoneda(form, cuentas)
  const monedaMonto = monedaDelMonto(caso)
  const tasas = useTasas()?.tasas
  const pesosEstimados = esExtranjera(monedaMonto) && form.monto && tasas ? aPesos(form.monto, monedaMonto, tasas) : 0
  // Gasto o ingreso en una cuenta en pesos: se puede escribir en otra moneda
  const eligeMoneda = caso.tipo === 'pesos' && (form.tipo === 'gasto' || form.tipo === 'ingreso')
  // Entre pesos y otra moneda: lo que llega, sugerido con la tasa de hoy
  const sugeridoLlega = caso.tipo === 'mixta' && form.monto && tasas
    ? (caso.llega === 'COP'
      ? Math.round(Number(form.monto) * tasas[caso.moneda])
      : Math.round((Number(form.monto) / tasas[caso.moneda]) * 100) / 100)
    : null

  const toggleCategoria = (id) => onCambio({
    categorias: form.categorias.includes(id)
      ? form.categorias.filter(c => c !== id)
      : [...form.categorias, id],
  })

  // Con tarjetas o deudas, el selector agrupa para que se vea qué es cada cuenta
  const grupos = GRUPOS_CUENTA
    .map(g => ({ ...g, lista: cuentas.filter(c => g.tipos.includes(c.tipo)) }))
    .filter(g => g.lista.length > 0)
  const opcion = c => <option key={c.id} value={c.id}>{c.nombre}</option>
  const cuentaDe = (campo) => cuentas.find(c => String(c.id) === String(form[campo]))

  const ayudaCuenta = (campo) => {
    const c = cuentaDe(campo)
    if (!c) return null
    if (campo === 'cuenta_origen' && form.tipo === 'gasto' && c.tipo === 'credito') {
      const n = Number(form.cuotas) || 1
      const enPesos = esExtranjera(monedaMonto) ? pesosEstimados : parseInt(form.monto)
      const cuota = n > 1 && enPesos ? Math.round(enPesos / n) : 0
      return n > 1
        ? `${n} cuotas${cuota ? ` de ${formatCOP(cuota)}` : ''}: cada mes se cobra una. Cuando la pagues, registra una transferencia.`
        : 'Queda como deuda en la tarjeta. Cuando la pagues, registra una transferencia.'
    }
    if (campo === 'cuenta_destino' && form.tipo === 'transferencia' && esDeuda(c.tipo)) {
      return 'Pago de deuda: no cuenta como gasto, porque lo que compraste ya se contó.'
    }
    return null
  }

  const filaCuenta = (campo, etiqueta) => {
    const c = cuentaDe(campo)
    return (
      <div className={`fila-campo tocable${errores[campo] ? ' invalida' : ''}`}>
        <span className="fila-campo-label" aria-hidden="true">{etiqueta}</span>
        <span className={`fila-campo-valor${c ? '' : ' vacio'}`} aria-hidden="true">
          {c && <span style={{ width: 8, height: 8, borderRadius: '50%', background: c.color_hex, flexShrink: 0 }} />}
          <span className="nombre">{c ? c.nombre : 'Elegir'}</span>
          <Icono nombre="chevron-down" size={14} grosor={2.4} style={{ flexShrink: 0, color: 'var(--texto-terciario)' }} />
        </span>
        <select
          id={campo}
          className="selector-oculto"
          value={form[campo]}
          onChange={set(campo)}
          aria-label={etiqueta}
          aria-invalid={!!errores[campo] || undefined}
          aria-describedby={errores[campo] ? `${campo}-error` : undefined}
        >
          <option value="">Elegir cuenta…</option>
          {grupos.length > 1
            ? grupos.map(g => <optgroup key={g.etiqueta} label={g.etiqueta}>{g.lista.map(opcion)}</optgroup>)
            : cuentas.map(opcion)}
        </select>
      </div>
    )
  }

  const conTarjeta = form.tipo === 'gasto' && cuentaDe('cuenta_origen')?.tipo === 'credito'
  const cuotas = Number(form.cuotas) || 1
  const montoPesos = esExtranjera(monedaMonto) ? pesosEstimados : parseInt(form.monto)
  const valorCuota = cuotas > 1 && montoPesos ? Math.round(montoPesos / cuotas) : 0

  const camposCuenta = [
    usaOrigen(form.tipo) && ['cuenta_origen', ETIQUETA_CUENTA[form.tipo][0]],
    usaDestino(form.tipo) && ['cuenta_destino', ETIQUETA_CUENTA[form.tipo][1]],
  ].filter(Boolean)

  // Errores y ayudas del grupo, debajo de la lista (como el pie de sección de iOS)
  const avisos = [
    errores.nombre && { id: 'nombre-error', texto: errores.nombre, error: true },
    ...camposCuenta.map(([campo]) => errores[campo]
      ? { id: `${campo}-error`, texto: errores[campo], error: true }
      : ayudaCuenta(campo) && { id: `${campo}-ayuda`, texto: ayudaCuenta(campo) }),
  ].filter(Boolean)

  return (
    <>
      <Segmentado
        grande
        etiqueta="Tipo de transacción"
        opciones={TIPOS_TRANSACCION}
        valor={form.tipo}
        onChange={(tipo) => onCambio(conTipo(form, tipo))}
      />

      {/* Monto: el protagonista de la pantalla */}
      <div style={{ padding: '26px 0 24px', textAlign: 'center' }}>
        <label htmlFor="monto" className="sr-only">Monto en {NOMBRE_MONEDA[monedaMonto]}</label>
        <CampoMonto
          id="monto"
          grande
          moneda={monedaMonto}
          color={form.monto ? color : undefined}
          valor={form.monto}
          onChange={(monto) => onCambio({ monto })}
          invalido={!!errores.monto}
          autoFocus={autoFocusMonto}
          aria-describedby={errores.monto ? 'monto-error' : 'monto-ayuda'}
        />
        {errores.monto && <p id="monto-error" className="campo-error" style={{ textAlign: 'center' }}>{errores.monto}</p>}

        <div id="monto-ayuda" className="monto-pie">
          {eligeMoneda && (
            <label className="moneda-pildora">
              <span>{form.moneda || 'COP'}</span>
              <Icono nombre="chevron-down" size={12} grosor={2.6} />
              <select
                className="selector-oculto"
                value={form.moneda || 'COP'}
                onChange={e => onCambio({ moneda: e.target.value })}
                aria-label="Moneda del monto"
              >
                {MONEDAS.map(m => <option key={m.valor} value={m.valor}>{m.valor === 'COP' ? 'Pesos (COP)' : `${m.valor === 'USD' ? 'Dólares' : 'Euros'} (${m.valor})`}</option>)}
              </select>
            </label>
          )}
          {pesosEstimados > 0 && caso.tipo !== 'mixta' && (
            <span className="texto-nota cifra">≈ {formatCOP(pesosEstimados)} · 1 {monedaMonto} = {formatCOP(tasas[monedaMonto])}</span>
          )}
        </div>
      </div>

      {/* De pesos a dólares (o al revés): cuánto llegó, en la moneda de la otra cuenta */}
      {caso.tipo === 'mixta' && (
        <>
          <div className="lista-grupo">
            <label className="fila-campo" htmlFor="monto_llega">
              <span className="fila-campo-label">Llega a {caso.destino?.nombre}</span>
              <CampoMonto
                id="monto_llega"
                moneda={caso.llega}
                valor={form.monto_llega}
                onChange={(monto_llega) => onCambio({ monto_llega })}
                className="campo-inline cifra"
                style={{ textAlign: 'right', fontWeight: 600 }}
                placeholder={sugeridoLlega ? formatMoneda(sugeridoLlega, caso.llega) : undefined}
              />
            </label>
          </div>
          <p className="campo-ayuda form-avisos" style={{ margin: '8px 16px 22px' }}>
            {tasas
              ? `Con el ${caso.moneda === 'USD' ? 'dólar' : 'euro'} a ${formatCOP(tasas[caso.moneda])}. Si tu banco usó otra tasa, escribe lo que llegó.`
              : 'Escribe lo que llegó a la otra cuenta.'}
          </p>
        </>
      )}

      {!cargando && cuentas.length === 0 && (
        <div className="card" style={{ padding: '14px 16px', marginBottom: 18, display: 'flex', gap: 12, alignItems: 'center' }}>
          <span style={{ color: 'var(--acento)', display: 'flex' }}><Icono nombre="info" /></span>
          <p className="texto-nota" style={{ flex: 1 }}>Necesitas al menos una cuenta para registrar movimientos.</p>
          <Link to="/cuentas" className="btn-texto" style={{ textDecoration: 'none', display: 'inline-flex', alignItems: 'center' }}>Crear</Link>
        </div>
      )}

      {/* Detalle */}
      <div className="lista-grupo">
        <div className={`fila-campo${errores.nombre ? ' invalida' : ''}`}>
          <input
            id="nombre"
            className="campo-inline"
            placeholder="Descripción (Ej: almuerzo, Uber)"
            aria-label="Descripción"
            value={form.nombre}
            onChange={set('nombre')}
            enterKeyHint="done"
            autoCapitalize="sentences"
            aria-invalid={!!errores.nombre || undefined}
            aria-describedby={errores.nombre ? 'nombre-error' : undefined}
          />
        </div>
        <label className="fila-campo" htmlFor="fecha">
          <span className="fila-campo-label">Fecha</span>
          <input id="fecha" className="fecha-pildora" type="date" value={form.fecha} onChange={set('fecha')} required />
        </label>
        {camposCuenta.map(([campo, etiqueta]) => <Fragment key={campo}>{filaCuenta(campo, etiqueta)}</Fragment>)}
        {conTarjeta && (
          <div className="fila-campo tocable">
            <span className="fila-campo-label" aria-hidden="true">Cuotas</span>
            <span className="fila-campo-valor" aria-hidden="true">
              <span className="nombre">
                {cuotas === 1 ? 'Una sola' : `${cuotas}${valorCuota ? ` × ${formatCOP(valorCuota)}` : ''}`}
              </span>
              <Icono nombre="chevron-down" size={14} grosor={2.4} style={{ flexShrink: 0, color: 'var(--texto-terciario)' }} />
            </span>
            <select
              id="cuotas"
              className="selector-oculto"
              value={cuotas}
              onChange={e => onCambio({ cuotas: Number(e.target.value) })}
              aria-label="Número de cuotas"
            >
              {OPCIONES_CUOTAS.map(n => <option key={n} value={n}>{n === 1 ? '1 (una sola cuota)' : `${n} cuotas`}</option>)}
            </select>
          </div>
        )}
      </div>
      {avisos.length > 0 && (
        <div className="form-avisos">
          {avisos.map(a => <p key={a.id} id={a.id} className={a.error ? 'campo-error' : 'campo-ayuda'} style={{ margin: 0 }}>{a.texto}</p>)}
        </div>
      )}

      {categoriasTipo.length > 0 && (
        <section style={{ marginTop: 26 }}>
          <h2 className="seccion-label" id="cats-label">Categorías</h2>
          <div role="group" aria-labelledby="cats-label" style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
            {categoriasTipo.map(cat => {
              const sel = form.categorias.includes(cat.id)
              return (
                <button
                  key={cat.id}
                  type="button"
                  className="chip"
                  aria-pressed={sel}
                  onClick={() => toggleCategoria(cat.id)}
                  style={sel ? {
                    background: cat.color_hex + '26',
                    borderColor: cat.color_hex,
                    color: 'var(--texto-primario)',
                  } : undefined}
                >
                  {sel
                    ? <Icono nombre="check" size={14} grosor={2.6} style={{ color: cat.color_hex }} />
                    : <span style={{ width: 8, height: 8, borderRadius: '50%', background: cat.color_hex }} />}
                  {cat.nombre}
                </button>
              )
            })}
          </div>
          <p className="seccion-pie">Puedes elegir varias.</p>
        </section>
      )}

      <div className="lista-grupo" style={{ marginTop: 26 }}>
        <div className="fila-campo">
          <textarea
            id="notas"
            className="campo-inline"
            placeholder="Notas (opcional)"
            aria-label="Notas"
            value={form.notas}
            onChange={set('notas')}
            rows={3}
          />
        </div>
      </div>
    </>
  )
}
