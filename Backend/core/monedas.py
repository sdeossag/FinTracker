# Monedas: tasas de cambio y conversión a pesos.
#
# Las tasas vienen de ExchangeRate-API (con la clave de EXCHANGE_RATE_API_KEY; sin
# clave, su versión abierta) y se guardan en la base. Se refrescan cuando tienen más
# de unas horas: si la API falla, se sigue con la última guardada.
#
# Cada transacción guarda `monto` en pesos. Si fue en dólares o euros guarda además
# `monto_moneda` y la `tasa` de ese momento: así lo que gastaste en octubre no cambia
# cuando se mueve el dólar.
import logging
import os
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

import requests
from django.utils import timezone

from .models import TasaCambio, TasaDiaria

log = logging.getLogger(__name__)

EXTRANJERAS = ('USD', 'EUR')
VIGENCIA = timedelta(hours=6)
CENTAVOS = Decimal('0.01')


class SinTasa(Exception):
    """No hay tasa guardada y la API no respondió."""


def pesos(valor):
    return int(Decimal(valor).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def descargar():
    """{'USD': pesos por dólar, 'EUR': pesos por euro} desde la API, o None."""
    clave = os.getenv('EXCHANGE_RATE_API_KEY', '').strip()
    fuentes = []
    if clave:
        fuentes.append(('ExchangeRate-API', f'https://v6.exchangerate-api.com/v6/{clave}/latest/USD'))
    fuentes.append(('ExchangeRate-API (abierta)', 'https://open.er-api.com/v6/latest/USD'))
    for nombre, url in fuentes:
        try:
            r = requests.get(url, timeout=8)
            datos = r.json()
            tasas = datos.get('conversion_rates') or datos.get('rates') or {}
            cop, eur = Decimal(str(tasas['COP'])), Decimal(str(tasas['EUR']))
            return nombre, {'USD': cop, 'EUR': cop / eur}
        except (requests.RequestException, ValueError, KeyError, TypeError, ArithmeticError) as e:
            # Sin la URL en el log: lleva la clave
            log.warning('Tasas de cambio: %s no respondió (%s)', nombre, type(e).__name__)
    return None, None


def tasas(forzar=False):
    """{'USD': Decimal, 'EUR': Decimal}. Refresca si están viejas; lanza SinTasa si no hay ninguna."""
    guardadas = {t.moneda: t for t in TasaCambio.objects.filter(moneda__in=EXTRANJERAS)}
    vieja = len(guardadas) < len(EXTRANJERAS) or any(
        timezone.now() - t.actualizada > VIGENCIA for t in guardadas.values())
    if forzar or vieja:
        fuente, nuevas = descargar()
        if nuevas:
            ahora = timezone.now()
            for moneda, cop in nuevas.items():
                cop = cop.quantize(Decimal('0.0001'))
                guardadas[moneda], _ = TasaCambio.objects.update_or_create(
                    moneda=moneda, defaults={'cop': cop, 'actualizada': ahora, 'fuente': fuente})
                # La última del día queda como la tasa de ese día
                TasaDiaria.objects.update_or_create(moneda=moneda, fecha=timezone.localdate(), defaults={'cop': cop})
    if len(guardadas) < len(EXTRANJERAS):
        raise SinTasa()
    return {m: t.cop for m, t in guardadas.items()}


def info_tasas():
    """Para la app: las tasas, cuándo se actualizaron y de dónde salieron."""
    valores = tasas()
    filas = TasaCambio.objects.filter(moneda__in=EXTRANJERAS)
    # Variación: contra el último día anterior a hoy que tenga tasa guardada
    hoy = timezone.localdate()
    variacion = {}
    for m, v in valores.items():
        antes = TasaDiaria.objects.filter(moneda=m, fecha__lt=hoy).values_list('cop', flat=True).first()
        variacion[m] = float(v - antes) if antes is not None else None
    return {
        'tasas': {m: float(v) for m, v in valores.items()},
        'variacion': variacion,
        'actualizada': max(f.actualizada for f in filas).isoformat(),
        'fuente': next((f.fuente for f in filas), ''),
    }


def completar_montos(origen, destino, monto=None, moneda=None, monto_moneda=None, tasa_fija=None):
    """
    Decide cuánto vale el movimiento en pesos y en la moneda extranjera.
    Devuelve {'monto', 'moneda', 'monto_moneda', 'tasa'} o lanza ValueError con el motivo.

    — Cuenta en USD/EUR (gasto, ingreso o entre dos cuentas de esa moneda): se escribe en
      esa moneda y los pesos salen de la tasa.
    — Entre una cuenta en pesos y una en USD/EUR: cada lado pone su monto (salió X pesos,
      llegaron Y dólares). Si falta uno, se calcula con la tasa de hoy.
    — Todo en pesos, pero pagado en otra moneda (Netflix en dólares con tu Visa): se
      convierte a pesos con la tasa de hoy, salvo que digas cuánto te cobraron.
    `moneda`: en qué se escribió el monto; None = en la de la cuenta.
    `tasa_fija`: la de la transacción guardada, para que editarla no cambie sus pesos.
    """
    monedas = [c.moneda for c in (origen, destino) if c]
    extranjeras = {m for m in monedas if m != 'COP'}
    if len(extranjeras) > 1:
        raise ValueError('Entre una cuenta en dólares y una en euros no se puede directo: pasa por una en pesos.')

    monto = pesos(monto) if monto not in (None, '') else None
    monto_moneda = Decimal(str(monto_moneda)).quantize(CENTAVOS) if monto_moneda not in (None, '') else None
    if (monto is not None and monto <= 0) or (monto_moneda is not None and monto_moneda <= 0):
        raise ValueError('El monto debe ser mayor que cero.')

    def tasa_de(m):
        return Decimal(tasa_fija) if tasa_fija else tasas()[m]

    if extranjeras:
        m = extranjeras.pop()
        # Vino en una tercera moneda (euros en una cuenta en dólares): se pasa por pesos
        if moneda in EXTRANJERAS and moneda != m and monto_moneda is not None:
            monto, monto_moneda = pesos(monto_moneda * tasas()[moneda]), None
        elif moneda == 'COP' and 'COP' not in monedas:
            monto_moneda = None   # lo que se escribió eran pesos
        mixta = 'COP' in monedas
        if mixta and monto is not None and monto_moneda is not None:
            return {'monto': monto, 'moneda': m, 'monto_moneda': monto_moneda,
                    'tasa': (Decimal(monto) / monto_moneda).quantize(Decimal('0.0001'))}
        if monto_moneda is not None:
            t = tasa_de(m)
            return {'monto': pesos(monto_moneda * t), 'moneda': m, 'monto_moneda': monto_moneda, 'tasa': t}
        if monto is not None:
            t = tasa_de(m)
            return {'monto': monto, 'moneda': m, 'monto_moneda': (Decimal(monto) / t).quantize(CENTAVOS), 'tasa': t}
        raise ValueError(f'Escribe el monto en {m}.')

    if moneda in EXTRANJERAS and monto_moneda is not None:
        if monto is not None:   # sabes cuánto te cobró el banco en pesos
            return {'monto': monto, 'moneda': moneda, 'monto_moneda': monto_moneda,
                    'tasa': (Decimal(monto) / monto_moneda).quantize(Decimal('0.0001'))}
        t = tasa_de(moneda)
        return {'monto': pesos(monto_moneda * t), 'moneda': moneda, 'monto_moneda': monto_moneda, 'tasa': t}
    if monto is None:
        raise ValueError('Escribe el monto.')
    return {'monto': monto, 'moneda': 'COP', 'monto_moneda': None, 'tasa': None}
