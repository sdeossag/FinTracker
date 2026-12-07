// Reglas compartidas de las transacciones (tipos, colores, validación, monedas)
import { esExtranjera } from './moneda'

export const TIPOS_TRANSACCION = [
  { valor: 'gasto',   etiqueta: 'Gasto',   color: 'var(--gasto)' },
  { valor: 'ingreso', etiqueta: 'Ingreso', color: 'var(--ingreso)' },
  { valor: 'ahorro',  etiqueta: 'Ahorro',  color: 'var(--ahorro)', colorTexto: '#000' },
  { valor: 'transferencia', etiqueta: 'Transferir', color: 'var(--acento)' },
]

export const COLOR_TIPO = {
  gasto: 'var(--gasto)', ingreso: 'var(--ingreso)', ahorro: 'var(--ahorro)', transferencia: 'var(--acento)',
}

// Qué cuentas usa cada tipo: de dónde sale la plata y a dónde entra
export const usaOrigen = (tipo) => tipo !== 'ingreso'
export const usaDestino = (tipo) => tipo !== 'gasto'
export const usaDosCuentas = (tipo) => tipo === 'ahorro' || tipo === 'transferencia'

/**
 * En qué moneda se escribe el monto, según las cuentas elegidas:
 * — 'pesos': todo en COP; `moneda` es la que eligió (Netflix en dólares con la tarjeta en pesos).
 * — 'extranjera': la cuenta es en USD/EUR (o las dos lo son): se escribe en esa moneda.
 * — 'mixta': entre una cuenta en pesos y una en USD/EUR: sale en una, llega en otra.
 * — 'imposible': entre dólares y euros.
 */
export function casoMoneda(form, cuentas) {
  const buscar = (id) => cuentas.find(c => String(c.id) === String(id))
  const o = usaOrigen(form.tipo) ? buscar(form.cuenta_origen) : null
  const d = usaDestino(form.tipo) ? buscar(form.cuenta_destino) : null
  const usadas = [o, d].filter(Boolean)
  const extranjeras = [...new Set(usadas.map(c => c.moneda).filter(esExtranjera))]
  if (extranjeras.length > 1) return { tipo: 'imposible', moneda: 'COP' }
  if (extranjeras.length === 1) {
    const moneda = extranjeras[0]
    if (usadas.some(c => !esExtranjera(c.moneda))) {
      return { tipo: 'mixta', moneda, sale: o.moneda || 'COP', llega: d.moneda || 'COP', destino: d }
    }
    return { tipo: 'extranjera', moneda }
  }
  return { tipo: 'pesos', moneda: form.moneda || 'COP' }
}

// La moneda del campo grande de monto
export const monedaDelMonto = (caso) => (caso.tipo === 'mixta' ? caso.sale : caso.moneda)

// Lo que se manda al servidor. En una cuenta extranjera no va `monto` (pesos): así, al
// editar, el servidor conserva la tasa del día en que se registró.
export function payloadMontos(form, caso) {
  const num = (v) => (v === '' || v == null ? null : Number(v))
  if (caso.tipo === 'mixta') {
    const [pesos, otra] = caso.sale === 'COP' ? [form.monto, form.monto_llega] : [form.monto_llega, form.monto]
    return {
      moneda: caso.moneda,
      ...(num(pesos) != null ? { monto: Math.round(num(pesos)) } : {}),
      monto_moneda: num(otra),
    }
  }
  if (esExtranjera(caso.moneda)) return { moneda: caso.moneda, monto_moneda: num(form.monto) }
  return { moneda: 'COP', monto: Math.round(num(form.monto)), monto_moneda: null }
}

// Para editar: los montos del formulario a partir de la transacción guardada
export function montosDesdeTransaccion(t, cuentas) {
  if (t.moneda === 'COP' || !t.monto_moneda) return { monto: String(t.monto), moneda: 'COP', monto_llega: '' }
  const caso = casoMoneda({ tipo: t.tipo, cuenta_origen: t.cuenta_origen, cuenta_destino: t.cuenta_destino, moneda: t.moneda }, cuentas)
  if (caso.tipo === 'mixta') {
    return caso.sale === 'COP'
      ? { monto: String(t.monto), monto_llega: String(t.monto_moneda), moneda: 'COP' }
      : { monto: String(t.monto_moneda), monto_llega: String(t.monto), moneda: 'COP' }
  }
  return { monto: String(t.monto_moneda), moneda: t.moneda, monto_llega: '' }
}

// Devuelve { campo: mensaje } — vacío si todo está bien
export function validarTransaccion(f, caso) {
  const e = {}
  if (!(parseFloat(f.monto) > 0)) e.monto = 'Escribe un monto mayor a 0.'
  if (caso?.tipo === 'imposible') e.cuenta_destino = 'Entre una cuenta en dólares y una en euros no se puede directo: pasa por una en pesos.'
  if (!f.nombre.trim()) e.nombre = 'Agrega una descripción.'
  if (usaOrigen(f.tipo) && !f.cuenta_origen) e.cuenta_origen = 'Elige de qué cuenta sale.'
  if (usaDestino(f.tipo) && !f.cuenta_destino) e.cuenta_destino = 'Elige a qué cuenta entra.'
  if (usaDosCuentas(f.tipo) && f.cuenta_origen && f.cuenta_origen === f.cuenta_destino) {
    e.cuenta_destino = 'La cuenta destino debe ser distinta a la de origen.'
  }
  return e
}

// Cambiar de tipo conserva lo escrito; solo reinicia lo que depende del tipo
export const conTipo = (f, tipo) => ({ ...f, tipo, cuenta_origen: '', cuenta_destino: '', categorias: [], cuotas: 1, monto_llega: '' })
