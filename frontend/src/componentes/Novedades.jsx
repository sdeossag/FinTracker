// "Novedades": se abre sola una vez por versión, la primera vez que la persona entra
// después de actualizar. Estilo "What's New" de iOS: título grande, filas con ícono
// de color y un solo botón. Las cuentas nuevas no la ven (para ellas todo es nuevo):
// el registro y el onboarding la marcan como vista.
// Se marca como vista apenas se muestra (no al cerrarla): así, aunque cierres la app
// con la hoja abierta, no vuelve a salir.
import { useEffect, useState } from 'react'
import Sheet from './Sheet'
import Icono from './Icono'
import { hayNovedades, marcarNovedadesVistas } from '../utils/novedades'

const HAY_ATAJO = !!import.meta.env.VITE_ATAJO_URL

const NOVEDADES = [
  { icono: 'calendario', color: '#FF9F0A', titulo: 'Tu semana, día por día',
    texto: 'Toca una barrita de la semana en Inicio y ves qué gastaste ese día. Los gastos fijos salen en gris: están, pero no cuentan en el tope.' },
  { icono: 'grafica', color: '#64D2FF', titulo: 'Semanas del mes',
    texto: 'En Gráficas → Mes, cada semana frente a tu tope. Toca una para ver su detalle.' },
  { icono: 'moneda', color: '#30D158', titulo: 'Tasas de cambio a un toque',
    texto: 'El botón $ arriba en Inicio muestra el dólar y el euro de hoy, cuánto se movieron desde ayer y un convertidor.' },
  { icono: 'banco', color: '#30D158', titulo: 'Cuentas en dólares y euros',
    texto: 'Al crear una cuenta elige COP, USD o EUR. Sus movimientos van en esa moneda y en Inicio todo se suma en pesos con la tasa del día.' },
  { icono: 'transferencia', color: '#0A84FF', titulo: 'Cambiar de pesos a dólares',
    texto: 'En una transferencia entre monedas pones cuánto salió y cuánto llegó. Te sugerimos el monto con la tasa de hoy.' },
  { icono: 'tarjeta', color: '#BF5AF2', titulo: 'Compras en el exterior',
    texto: 'Netflix o Amazon en dólares con tu tarjeta en pesos: el SMS se convierte solo. A mano, toca la moneda debajo del monto.' },
  { icono: 'mensaje', color: '#FF9F0A', titulo: 'Se leen más SMS',
    texto: 'Ahora entran solos los pagos, retiros, transferencias a llaves y los envíos de Nequi. Si un SMS habla de plata, nunca se ignora: queda por revisar.' },
]

const NOTAS = [
  'En SMS por revisar → Ignorados toca "Leer todos" para recuperar los que no se registraron antes.',
  'Lo que gastaste en otra moneda guarda la tasa de ese día: tus meses pasados no cambian cuando se mueve el dólar.',
]

export default function Novedades() {
  const [abierta, setAbierta] = useState(false)

  useEffect(() => {
    let vivo = true
    hayNovedades().then(mostrar => {
      if (!vivo || !mostrar) return
      marcarNovedadesVistas()
      setAbierta(true)
    })
    return () => { vivo = false }
  }, [])

  const cerrar = () => setAbierta(false)

  return (
    <Sheet
      abierto={abierta}
      onCerrar={cerrar}
      pie={<button className="btn-primario" onClick={cerrar}>Continuar</button>}
    >
      <p className="texto-nota" style={{ color: 'var(--acento)', fontWeight: 600, marginBottom: 2 }}>Actualización</p>
      <h2 className="titulo-grande" style={{ marginBottom: 6 }}>Novedades</h2>
      <p className="texto-callout" style={{ color: 'var(--texto-secundario)', marginBottom: 24 }}>
        Esto es lo que cambió en FinTracker.
      </p>

      <div style={{ display: 'flex', flexDirection: 'column', gap: 20, marginBottom: 28 }}>
        {NOVEDADES.map(({ icono, color, titulo, texto }, i) => (
          // Entrada escalonada: se ve una sola vez, así que aquí sí cabe un poco de encanto
          <div key={titulo} className="aparecer" style={{ display: 'flex', gap: 14, animationDelay: `${120 + i * 45}ms` }}>
            <span className="mosaico" style={{ width: 40, height: 40, borderRadius: 12, background: color, color: '#fff' }}>
              <Icono nombre={icono} size={21} grosor={2} />
            </span>
            <span style={{ minWidth: 0 }}>
              <span className="texto-cuerpo" style={{ display: 'block', fontWeight: 600, marginBottom: 2 }}>{titulo}</span>
              <span className="texto-nota" style={{ display: 'block', lineHeight: 1.45 }}>{texto}</span>
            </span>
          </div>
        ))}
      </div>

      <h3 className="seccion-label" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <Icono nombre="info" size={14} grosor={2.2} /> Notas de la actualización
      </h3>
      <div className="card" style={{ padding: '14px 16px', marginBottom: 8 }}>
        <ul style={{ margin: 0, paddingLeft: 18, display: 'flex', flexDirection: 'column', gap: 8 }}>
          {NOTAS.map(n => <li key={n} className="texto-nota" style={{ lineHeight: 1.45 }}>{n}</li>)}
        </ul>
      </div>
    </Sheet>
  )
}
