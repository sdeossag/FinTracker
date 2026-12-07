// Monedas de las cuentas (COP, USD, EUR) y la tasa del día para pasar a pesos
import { useEffect, useState } from 'react'
import api from '../api'
import { formatCOP } from './formato'

export const MONEDAS = [
  { valor: 'COP', etiqueta: 'COP' },
  { valor: 'USD', etiqueta: 'USD' },
  { valor: 'EUR', etiqueta: 'EUR' },
]

export const SIMBOLO = { COP: '$', USD: 'US$', EUR: '€' }
export const NOMBRE_MONEDA = { COP: 'pesos', USD: 'dólares', EUR: 'euros' }

const formatos = {
  USD: new Intl.NumberFormat('es-CO', { style: 'currency', currency: 'USD', minimumFractionDigits: 2 }),
  EUR: new Intl.NumberFormat('es-CO', { style: 'currency', currency: 'EUR', currencyDisplay: 'narrowSymbol', minimumFractionDigits: 2 }),
}

// "$ 51.960" · "US$ 12,99" · "€ 8,50"
export const formatMoneda = (n, moneda = 'COP') =>
  moneda === 'COP' || !formatos[moneda] ? formatCOP(n) : formatos[moneda].format(Number(n) || 0)

export const esExtranjera = (moneda) => !!moneda && moneda !== 'COP'

// Pesos por dólar y por euro. Una sola consulta por sesión: todas las pantallas la comparten.
let pedido = null
export function useTasas() {
  const [datos, setDatos] = useState(null)
  useEffect(() => {
    let vivo = true
    pedido ??= api.get('/tasas/').then(r => r.data).catch(() => { pedido = null; return null })
    pedido.then(d => { if (vivo) setDatos(d) })
    return () => { vivo = false }
  }, [])
  return datos   // { tasas: { USD, EUR }, actualizada, fuente } o null
}

export const aPesos = (valor, moneda, tasas) =>
  moneda === 'COP' ? Number(valor) || 0 : Math.round((Number(valor) || 0) * (tasas?.[moneda] || 0))

// Cómo mostrar el monto de un movimiento: en una cuenta en dólares, primero los dólares;
// en una en pesos (Netflix en USD con tu Visa), primero los pesos y debajo lo que fue en USD.
export function montosDe(t) {
  if (!esExtranjera(t.moneda) || !t.monto_moneda) return { principal: formatCOP(t.monto), secundario: null }
  const monedaCuenta = t.tipo === 'ingreso' ? t.cuenta_destino_moneda : t.cuenta_origen_moneda
  const enMoneda = formatMoneda(t.monto_moneda, t.moneda)
  return esExtranjera(monedaCuenta)
    ? { principal: enMoneda, secundario: `≈ ${formatCOP(t.monto)}` }
    : { principal: formatCOP(t.monto), secundario: enMoneda }
}
