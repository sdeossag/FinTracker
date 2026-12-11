# Presupuesto semanal: un tope de gasto de lunes a domingo.
#
# Cuenta lo que sale de verdad esta semana:
# — Solo gastos (las transferencias y los pagos de tarjeta no son gasto nuevo).
# — Una compra a cuotas pesa solo su cuota, no el total.
# — Los gastos de categorías marcadas fuera del tope (arriendo, colegio…) no cuentan.
# Lo que sobra no pasa a la semana siguiente: cada lunes arranca de cero.
from datetime import date, timedelta

from django.db.models import Exists, F, OuterRef, Q, Sum

from .models import PerfilUsuario, Transaccion, TransaccionCategoria

CERCA = 0.8   # a partir de aquí la semana se pone en amarillo y llega el aviso


def inicio_semana(fecha):
    return fecha - timedelta(days=fecha.weekday())


def _fuera_del_tope():
    return Exists(TransaccionCategoria.objects.filter(transaccion=OuterRef('pk'), categoria__en_tope_semanal=False))


def gastos_del_tope(usuario):
    """Los gastos que cuentan para el tope (sin filtrar fechas)."""
    return Transaccion.objects.filter(usuario=usuario, tipo='gasto').exclude(_fuera_del_tope())


def gastado_entre(usuario, desde, hasta):
    """Suma de [desde, hasta) contando solo la cuota de las compras a cuotas."""
    return gastos_del_tope(usuario).filter(fecha__gte=desde, fecha__lt=hasta).aggregate(
        t=Sum(F('monto') / F('cuotas')))['t'] or 0


def situacion(gastado, tope):
    if not tope:
        return 'sin_tope'
    if gastado > tope:
        return 'pasado'
    if gastado >= tope * CERCA:
        return 'cerca'
    return 'bien'


def redondear(n, paso=10_000):
    return int(round(n / paso) * paso)


def estado_semana(usuario, hoy, fecha=None):
    """
    Todo lo que muestran Inicio, Presupuesto y Gráficas, en 3 consultas.
    `fecha`: cualquier día de otra semana (por defecto, la de hoy).
    """
    inicio = inicio_semana(fecha or hoy)
    fin = inicio + timedelta(days=7)
    tope = PerfilUsuario.objects.filter(usuario=usuario).values_list('tope_semanal', flat=True).first()

    # Todos los gastos de la semana; los de categorías fijas se listan pero no suman
    todos = list(
        Transaccion.objects.filter(usuario=usuario, tipo='gasto', fecha__gte=inicio, fecha__lt=fin)
        .annotate(fuera=_fuera_del_tope())
        .select_related('cuenta_origen')
        .prefetch_related('transaccion_categorias__categoria')
        .order_by('fecha', 'id')
    )
    movimientos = [t for t in todos if not t.fuera]
    por_dia = [0] * 7
    por_categoria = {}
    gastos_por_dia = [[] for _ in range(7)]
    for t in todos:
        tc = next(iter(t.transaccion_categorias.all()), None)
        c = tc.categoria if tc else None
        gastos_por_dia[(t.fecha - inicio).days].append({
            'id': t.id,
            'nombre': t.nombre,
            'monto': t.monto // t.cuotas,      # lo que pesa en la semana
            'monto_total': t.monto,
            'cuotas': t.cuotas,
            'moneda': t.moneda,
            'monto_moneda': t.monto_moneda,
            'categoria': c.nombre if c else None,
            'color_hex': c.color_hex if c else None,
            'cuenta': t.cuenta_origen.nombre if t.cuenta_origen else None,
            'en_tope': not t.fuera,
        })
    for t in movimientos:
        valor = t.monto // t.cuotas
        por_dia[(t.fecha - inicio).days] += valor
        # Con varias categorías, cuenta en la primera: así la suma del desglose es el total
        tc = next(iter(t.transaccion_categorias.all()), None)
        c = tc.categoria if tc else None
        clave = c.id if c else 0
        fila = por_categoria.setdefault(clave, {
            'id': clave or None,
            'nombre': c.nombre if c else 'Sin categoría',
            'color_hex': c.color_hex if c else '#8E8E93',
            'total': 0,
        })
        fila['total'] += valor
    gastado = sum(por_dia)

    # Las 4 semanas anteriores en una sola consulta: la pasada y el promedio sugerido
    semanas = {f's{i}': Sum(F('monto') / F('cuotas'), filter=Q(
        fecha__gte=inicio - timedelta(weeks=i), fecha__lt=inicio - timedelta(weeks=i - 1)))
        for i in range(1, 5)}
    anteriores = gastos_del_tope(usuario).filter(
        fecha__gte=inicio - timedelta(weeks=4), fecha__lt=inicio).aggregate(**semanas)
    totales = [anteriores[f's{i}'] or 0 for i in range(1, 5)]
    con_gasto = [t for t in totales if t]

    return {
        'tope': tope,
        'inicio': inicio.isoformat(),
        'fin': (fin - timedelta(days=1)).isoformat(),
        # Qué día de esa semana es hoy (0 = lunes); 7 si ya pasó entera, -1 si no ha empezado
        'dia': (hoy - inicio).days if inicio <= hoy < fin else (7 if hoy >= fin else -1),
        'actual': inicio <= hoy < fin,
        'gastos_por_dia': gastos_por_dia,
        'gastado': gastado,
        'queda': (tope - gastado) if tope else None,
        'estado': situacion(gastado, tope),
        'por_dia': por_dia,
        'por_categoria': sorted(por_categoria.values(), key=lambda f: -f['total']),
        'movimientos': len(movimientos),
        'semana_pasada': totales[0],
        # Para la primera vez: el promedio de las semanas con gasto, redondeado
        'sugerido': redondear(sum(con_gasto) / len(con_gasto)) if con_gasto else None,
    }


# ── Avisos ──────────────────────────────────────────────────────────

def revisar_tope(usuario, hoy, fecha=None):
    """
    Tras registrar un gasto: avisa una sola vez por semana al llegar al 80 % del tope
    y otra al pasarlo. No hace nada si el gasto no es de esta semana, si no hay tope
    o si el usuario no tiene notificaciones.
    """
    from .models import AvisoEnviado, SuscripcionPush
    from .notificaciones import enviar, pesos

    inicio = inicio_semana(hoy)
    if fecha and not (inicio <= fecha < inicio + timedelta(days=7)):
        return None
    tope = PerfilUsuario.objects.filter(usuario=usuario).values_list('tope_semanal', flat=True).first()
    if not tope or not SuscripcionPush.objects.filter(usuario=usuario).exists():
        return None

    gastado = gastado_entre(usuario, inicio, inicio + timedelta(days=7))
    estado = situacion(gastado, tope)
    if estado == 'pasado':
        nuevo = ['tope-80', 'tope-100']   # pasarse cubre también el 80 %: no llega después
        titulo, cuerpo = 'Te pasaste del tope de la semana', f'Vas {pesos(gastado - tope)} por encima de {pesos(tope)}.'
    elif estado == 'cerca':
        nuevo = ['tope-80']
        titulo, cuerpo = 'Vas llegando al tope de la semana', f'Llevas {pesos(gastado)} de {pesos(tope)}. Te quedan {pesos(tope - gastado)}.'
    else:
        return None

    ya = set(AvisoEnviado.objects.filter(usuario=usuario, clave__in=[f'{n}:{inicio}' for n in nuevo])
             .values_list('clave', flat=True))
    pendientes = [f'{n}:{inicio}' for n in nuevo if f'{n}:{inicio}' not in ya]
    if f'{nuevo[-1]}:{inicio}' not in pendientes:
        return None   # el aviso de este nivel ya salió esta semana
    AvisoEnviado.objects.bulk_create([AvisoEnviado(usuario=usuario, clave=c) for c in pendientes],
                                     ignore_conflicts=True)
    enviar(usuario, titulo, cuerpo, url='/presupuesto?vista=semana', etiqueta='tope-semanal')
    return nuevo[-1]


def resumen_semana_pasada(usuario, hoy):
    """Los lunes: cómo terminó la semana anterior. (clave, título, cuerpo) o None."""
    from .notificaciones import pesos

    tope = PerfilUsuario.objects.filter(usuario=usuario).values_list('tope_semanal', flat=True).first()
    if hoy.weekday() != 0 or not tope:
        return None
    inicio = inicio_semana(hoy) - timedelta(days=7)
    gastado = gastado_entre(usuario, inicio, inicio + timedelta(days=7))
    if gastado > tope:
        cuerpo = f'Gastaste {pesos(gastado)}: te pasaste {pesos(gastado - tope)} del tope. Esta semana arranca de cero.'
    else:
        cuerpo = f'Gastaste {pesos(gastado)} de {pesos(tope)} y te sobraron {pesos(tope - gastado)}. ¡Bien!'
    return f'semana:{inicio}', 'Así cerró tu semana', cuerpo


def semanas_del_mes(usuario, hoy, anio, mes):
    """
    Las semanas (lunes a domingo, completas) que tocan el mes, con lo gastado frente al tope.
    Completas para que cuadren con el tope y con lo que se vio cada semana en Inicio.
    """
    import calendar
    primero = date(anio, mes, 1)
    ultimo = date(anio, mes, calendar.monthrange(anio, mes)[1])
    inicio, fin = inicio_semana(primero), inicio_semana(ultimo) + timedelta(days=7)
    tope = PerfilUsuario.objects.filter(usuario=usuario).values_list('tope_semanal', flat=True).first()

    n = (fin - inicio).days // 7
    sumas = gastos_del_tope(usuario).filter(fecha__gte=inicio, fecha__lt=fin).aggregate(**{
        f's{i}': Sum(F('monto') / F('cuotas'), filter=Q(
            fecha__gte=inicio + timedelta(weeks=i), fecha__lt=inicio + timedelta(weeks=i + 1)))
        for i in range(n)
    })
    semanas = []
    for i in range(n):
        a = inicio + timedelta(weeks=i)
        gastado = sumas[f's{i}'] or 0
        semanas.append({
            'inicio': a.isoformat(),
            'fin': (a + timedelta(days=6)).isoformat(),
            'gastado': gastado,
            'estado': situacion(gastado, tope),
            'actual': a <= hoy < a + timedelta(days=7),
            'futura': a > hoy,
        })
    pasadas = [w['gastado'] for w in semanas if not w['futura']]
    return {
        'tope': tope,
        'mes': f'{anio}-{mes:02d}',
        'semanas': semanas,
        'promedio': round(sum(pasadas) / len(pasadas)) if pasadas else 0,
    }
