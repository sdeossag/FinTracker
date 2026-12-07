# Registro automático desde los SMS del banco.
#
# 1. Patrones conocidos (Bancolombia, Nequi): gratis e instantáneo.
# 2. Si ninguno aplica, IA en Groq (si hay GROQ_API_KEY). El monto que devuelva
#    se verifica contra los números del texto: la IA nunca inventa una cifra.
# 3. Con la terminación (*7992) se busca la cuenta. Si no se sabe cuál es, el
#    mensaje queda por revisar hasta que el usuario la asigne.
import hashlib
import json
import logging
import os
import re
import unicodedata
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

import requests
from django.db import IntegrityError, transaction as db_transaction
from django.utils import timezone

from . import monedas
from .models import Categoria, Cuenta, MensajeBanco, Transaccion, TransaccionCategoria

log = logging.getLogger(__name__)

GROQ_URL = 'https://api.groq.com/openai/v1/chat/completions'
# llama-3.1-8b-instant quedó solo para Enterprise (responde 404 en cuentas normales)
GROQ_MODELO = os.getenv('GROQ_MODEL', 'openai/gpt-oss-20b')

# Minutos en que un envío y un recibo del mismo monto se consideran la misma transferencia
VENTANA_TRANSFERENCIA = timedelta(minutes=30)

# Monto con su moneda: 'COP19.800', '$85.000', 'USD12,99', 'US$ 9.99', '€8,50', '12,99 USD'
MONTO = (r'(?P<moneda>cop|usd|eur|us\$|€|\$)?\s?(?P<monto>\d[\d.,]*\d|\d)'
         r'(?:\s?(?P<moneda2>cop|usd|eur)\b)?')
FECHA = r'(?P<fecha>\d{1,2}/\d{1,2}/\d{2,5})'
# Dónde termina el nombre del comercio: antes de "con tu…", ", el 21/09", ". Si tienes dudas" o el final
COMERCIO = r'(?P<comercio>.+?)(?=\s+(?:con|desde|de)\s+tu\b|,\s|\s+el\s+\d{1,2}/|\.(?:\s|$)|\s*$)'
# "con tu T.Cred *7992", "desde tu producto *3333", "de tu T.Deb *2222"
PRODUCTO = r'(?:\s+(?:con|desde|de)\s+tu\s+[^*\n]{0,30}?\*(?P<digitos>\d+))?'
CUANDO = rf'(?:,?\s+el\s+{FECHA})?'
# A quién: "a la cuenta *9876543210", "a la llave @juan" o "a JUAN PEREZ"
DESTINO = (r'a\s+(?:la\s+cuenta\s+\*(?P<destino>\d+)|la\s+llave\s+(?P<llave>[^\s,]+)'
           r'|(?P<contraparte>[^\s\d*$][^\n]*?))(?=\s+el\s+\d|\s+desde\s|[.,](?:\s|$)|\s*$)')

# Cada patrón: (clase, regex). La clase decide qué transacción se crea.
PATRONES = [
    ('compra', re.compile(rf'compraste\s+{MONTO}\s+en\s+{COMERCIO}{PRODUCTO}{CUANDO}', re.I)),
    ('compra', re.compile(rf'pagaste\s+{MONTO}\s+(?:en|a)\s+{COMERCIO}{PRODUCTO}{CUANDO}', re.I)),
    ('retiro', re.compile(rf'retiraste\s+{MONTO}(?:\s+en\s+{COMERCIO})?{PRODUCTO}{CUANDO}', re.I)),
    ('recibida', re.compile(
        rf'recibiste\s+(?:(?:una|un)\s+(?:transferencia|pago|abono|consignaci[oó]n)\s+)?de\s+(?P<contraparte>.+?)'
        rf'\s+por\s+{MONTO}(?:\s+en\s+tu\s+cuenta\s+\*(?P<digitos>\d+))?(?:.*?\bel\s+{FECHA})?', re.I | re.S)),
    # Nequi: "Recibiste $20.000 de MARIA LOPEZ"
    ('recibida', re.compile(
        rf'recibiste\s+{MONTO}\s+de\s+(?P<contraparte>[^\n]+?)(?=\s+el\s+\d|[.,](?:\s|$)|\s*$)', re.I)),
    ('enviada', re.compile(
        rf'transferiste\s+{MONTO}\s+(?:desde\s+tu\s+(?:cuenta|producto)\s+\*(?P<digitos>\d+)\s+)?{DESTINO}{CUANDO}',
        re.I)),
    # Nequi: "Enviaste $30.000 a JUAN PEREZ"
    ('enviada', re.compile(rf'enviaste\s+{MONTO}\s+{DESTINO}{CUANDO}', re.I)),
]

# Hay plata de por medio: con esto un SMS nunca se ignora, en el peor caso queda por revisar
PALABRAS_DINERO = re.compile(
    r'\b(compr|pag|retir|transfer|recib|envi|abon|consign|debit|cobr|avance|compra|pago|retiro)\w*', re.I)

MONEDAS = {'cop': 'COP', '$': 'COP', 'usd': 'USD', 'us$': 'USD', 'eur': 'EUR', '€': 'EUR'}

# Mensajes que jamás son movimientos (y que no conviene guardar)
PALABRAS_SEGURIDAD = re.compile(r'\b(clave|c[oó]digo|otp|contrase[nñ]a|token)\b', re.I)

# Billeteras sin número: el remitente o el prefijo del SMS dice cuál es
BILLETERAS = {'nequi': re.compile(r'^\s*nequi\b', re.I), 'daviplata': re.compile(r'^\s*daviplata\b', re.I)}


# ── Utilidades de texto ─────────────────────────────────────────────

def a_numero(texto):
    """
    '6.345,00' → 6345.00 · '2,250.00' → 2250.00 · '4.500' → 4500 · '12,99' → 12.99.
    Un separador seguido de 1–2 dígitos al final es decimal; los demás son de miles.
    """
    t = (texto or '').strip().rstrip('.,')
    m = re.match(r'^(.*?)[.,](\d{1,2})$', t)
    entero, decimales = (m.group(1), m.group(2)) if m else (t, '0')
    digitos = re.sub(r'\D', '', entero)
    if not digitos:
        return None
    return Decimal(f'{int(digitos)}.{decimales.ljust(2, "0")}')


def a_pesos(texto):
    """El monto redondeado a pesos: '20.799,84' → 20800."""
    n = a_numero(texto)
    return int(n.quantize(Decimal('1'), rounding=ROUND_HALF_UP)) if n is not None else None


def numeros_en_texto(texto):
    return {a_numero(n) for n in re.findall(r'\d[\d.,]*\d|\d', texto)} - {None}


def montos_en_texto(texto):
    return {a_pesos(n) for n in re.findall(r'\d[\d.,]*\d|\d', texto)} - {None}


def leer_fecha(texto, hoy):
    """dd/mm/aa(aa). Si no tiene sentido (p. ej. '20206') o está lejos de hoy, None."""
    if not texto:
        return None
    try:
        d, m, a = (int(x) for x in texto.split('/'))
        if a < 100:
            a += 2000
        f = date(a, m, d)
    except ValueError:
        return None
    return f if hoy - timedelta(days=10) <= f <= hoy + timedelta(days=1) else None


def enmascarar(texto):
    """Números de 6+ dígitos (llaves, cuentas de terceros) quedan como ******6703."""
    return re.sub(r'\d{6,}', lambda m: '*' * (len(m.group()) - 4) + m.group()[-4:], texto)


def limpiar_comercio(nombre):
    """'EPC*EPIC GAMES STORE' → 'Epic Games Store' · 'LAS HERMOSAS COFFEE' → 'Las Hermosas Coffee'."""
    n = re.sub(r'^[A-Z0-9]{2,5}\*\s*', '', nombre.strip(), flags=re.I)
    n = re.sub(r'\s+', ' ', n).strip(' .,')
    return n.title() if n.isupper() or n.islower() else n


def huella(remitente, texto):
    return hashlib.sha256(f'{remitente}|{" ".join(texto.split())}'.encode()).hexdigest()


# ── Entender el SMS ─────────────────────────────────────────────────

def billetera(remitente, texto):
    for nombre, patron in BILLETERAS.items():
        if patron.search(texto):
            return nombre
    return None


def moneda_de(*marcas):
    for m in marcas:
        if m and m.lower() in MONEDAS:
            return MONEDAS[m.lower()]
    return 'COP'


def con_patrones(texto):
    for clase, patron in PATRONES:
        m = patron.search(texto)
        if not m:
            continue
        g = m.groupdict()
        numero = a_numero(g.get('monto'))
        if not numero:
            continue
        moneda = moneda_de(g.get('moneda'), g.get('moneda2'))
        # Una llave es como un nombre: sirve para el nombre del movimiento, no para buscar cuenta
        if g.get('contraparte'):
            contraparte = limpiar_comercio(enmascarar(g['contraparte']))
        else:
            contraparte = f'llave {enmascarar(g["llave"])}' if g.get('llave') else ''
        return {
            'clase': clase,
            'monto': a_pesos(g.get('monto')),
            'moneda': moneda,
            # Con centavos, tal como vino: los dólares y euros los necesitan
            'monto_original': str(numero),
            'comercio': limpiar_comercio(g['comercio']) if g.get('comercio') else '',
            'contraparte': contraparte,
            'digitos': g.get('digitos') or '',
            'destino': (g.get('destino') or '')[-4:],  # de terceros: solo lo necesario
            'fecha_texto': g.get('fecha') or '',
        }
    return None


def parece_movimiento(texto):
    """Habla de plata y trae una cifra: aunque no se entienda, no se ignora."""
    return bool(PALABRAS_DINERO.search(texto or '')) and bool(montos_en_texto(texto or ''))


PROMPT_IA = """Extrae el movimiento de este SMS de un banco colombiano. Responde SOLO un JSON:
{"es_movimiento": bool, "clase": "compra"|"retiro"|"recibida"|"enviada"|"otro",
 "monto": "el monto tal como aparece en el texto, sin la moneda", "moneda": "COP"|"USD"|"EUR",
 "comercio": str, "contraparte": str,
 "digitos": "últimos dígitos de la tarjeta o cuenta propia, sin *", "destino": "dígitos de la cuenta destino o vacío",
 "fecha": "dd/mm/aaaa o vacío"}
"compra" = pago o compra con tarjeta, PSE o QR. "retiro" = retiro de efectivo en cajero o corresponsal.
"recibida" = plata que entra. "enviada" = transferencia o envío que sale.
Cualquier SMS que diga que salió o entró plata ES un movimiento, aunque el formato sea raro.
es_movimiento=false solo para publicidad, códigos, avisos de seguridad o mensajes sin plata."""


def pedir_a_groq(sistema, mensaje):
    """Una pregunta con respuesta JSON. None si no hay clave o Groq falla."""
    clave = os.getenv('GROQ_API_KEY')
    if not clave:
        return None
    try:
        r = requests.post(
            GROQ_URL,
            headers={'Authorization': f'Bearer {clave}'},
            json={
                'model': GROQ_MODELO,
                'temperature': 0,
                # Los gpt-oss razonan antes de responder: para leer un SMS basta con poco
                **({'reasoning_effort': 'low'} if GROQ_MODELO.startswith('openai/gpt-oss') else {}),
                'response_format': {'type': 'json_object'},
                'messages': [
                    {'role': 'system', 'content': sistema},
                    {'role': 'user', 'content': mensaje},
                ],
            },
            timeout=8,
        )
        if not r.ok:
            # El cuerpo dice el motivo real (modelo inexistente, clave inválida, límite…)
            log.warning('Groq no respondió: %s %s', r.status_code, r.text[:300])
            return None
        datos = json.loads(r.json()['choices'][0]['message']['content'])
    except (requests.RequestException, KeyError, ValueError, TypeError) as e:
        log.warning('Groq no respondió: %s', e)
        return None
    return datos if isinstance(datos, dict) else None


def con_ia(texto):
    if not os.getenv('GROQ_API_KEY'):
        return None, 'No reconocí este formato de SMS.'
    datos = pedir_a_groq(PROMPT_IA, enmascarar(texto))
    if datos is None:
        return None, 'No pude leer este SMS automáticamente.'
    if not datos.get('es_movimiento'):
        return {'clase': 'otro'}, 'No parece un movimiento de plata.'
    numero = a_numero(str(datos.get('monto', '')))
    # La IA puede equivocarse con los números: el monto tiene que estar en el SMS
    if not numero or numero not in numeros_en_texto(texto):
        return None, 'No pude confirmar el monto de este SMS.'
    clase = datos.get('clase') if datos.get('clase') in ('compra', 'retiro', 'recibida', 'enviada') else None
    if not clase:
        return None, 'No entendí qué tipo de movimiento es.'
    moneda = str(datos.get('moneda') or 'COP').upper()
    return {
        'clase': clase,
        'monto': a_pesos(str(datos.get('monto'))),
        'moneda': moneda if moneda in ('COP', 'USD', 'EUR') else 'COP',
        'monto_original': str(numero),
        'comercio': limpiar_comercio(str(datos.get('comercio') or '')),
        'contraparte': limpiar_comercio(str(datos.get('contraparte') or '')),
        'digitos': re.sub(r'\D', '', str(datos.get('digitos') or '')),
        'destino': re.sub(r'\D', '', str(datos.get('destino') or ''))[-4:],
        'fecha_texto': str(datos.get('fecha') or ''),
    }, ''


def entender(remitente, texto):
    """Devuelve (datos, metodo, motivo). datos=None si no se entendió."""
    datos = con_patrones(texto)
    if datos:
        return datos, 'patron', ''
    datos, motivo = con_ia(texto)
    return datos, ('ia' if datos else 'ninguno'), motivo


# ── Cuentas ─────────────────────────────────────────────────────────

def identificadores(cuenta):
    return [t.lower() for t in re.split(r'[\s,;]+', cuenta.terminaciones or '') if t]


def buscar_cuenta(cuentas, ident):
    """Por los últimos 4 dígitos (o la palabra 'nequi'). También por el nombre de la billetera."""
    if not ident:
        return None
    ident = ident.lower()
    corto = ident[-4:] if ident.isdigit() else ident
    for c in cuentas:
        for t in identificadores(c):
            if t == ident or (t.isdigit() and corto.isdigit() and t[-4:] == corto):
                return c
    if not ident.isdigit():
        return next((c for c in cuentas if ident in c.nombre.lower()), None)
    return None


# ── Categorías ──────────────────────────────────────────────────────

# Palabras que no distinguen un comercio de otro: razón social, ciudad, sucursal…
RELLENO = {
    'a', 'al', 'y', 'de', 'del', 'la', 'el', 'los', 'las', 'en', 'the', 'por',
    'colombia', 'col', 'co', 'sas', 'sa', 's', 'ltda', 'ltd', 'inc', 'cia', 'bic',
    'bogota', 'medellin', 'cali', 'barranquilla', 'cartagena', 'bucaramanga', 'pereira', 'manizales',
    'envigado', 'itagui', 'sabaneta', 'rionegro', 'bello', 'chia', 'cucuta', 'ibague', 'santa', 'marta',
    'cll', 'calle', 'cra', 'carrera', 'kr', 'cr', 'av', 'avenida', 'diag', 'tv', 'cc', 'centro', 'comercial',
    'sucursal', 'suc', 'local', 'piso', 'sede', 'tienda', 'almacen', 'store',
    'www', 'com', 'net', 'online', 'pago', 'pagos', 'pse', 'compra',
    'transferencia', 'recibida', 'enviada',
}
# Cuántas transacciones anteriores se revisan para aprender
HISTORIA_CATEGORIAS = 500


def sin_tildes(texto):
    return ''.join(c for c in unicodedata.normalize('NFKD', texto) if not unicodedata.combining(c))


def clave_comercio(nombre):
    """
    Lo que identifica al comercio, sin sucursal ni razón social:
    'ÉXITO LAURELES' → ('exito', 'laureles') · 'Exito Colombia S.A.' → ('exito',) · 'Tienda D1 123' → ('d1',)
    """
    palabras = re.split(r'[^a-z0-9]+', sin_tildes(nombre or '').lower())
    return tuple(p for p in palabras if p and p not in RELLENO and not p.isdigit())


def parecido(a, b):
    """
    Qué tanto se parecen dos comercios: 3 = mismo nombre, 2 = mismo comercio en otra forma,
    1 = misma primera palabra (otra sucursal o el mismo tipo de negocio), 0 = nada.
    """
    if not a or not b:
        return 0
    if a == b:
        return 2
    corto, largo = sorted((a, b), key=len)
    if largo[:len(corto)] == corto:
        return 2  # 'Exito' ⊂ 'Exito Laureles'
    if a[0] == b[0] and len(a[0]) >= 4:
        return 1
    return 0


def categorias_aprendidas(usuario, nombre, tipo):
    """
    Las categorías de la última vez que registraste ese comercio, aunque el banco
    lo escriba distinto (otra sucursal, con o sin 'S.A.S.', con tildes…).
    """
    clave = clave_comercio(nombre)
    exacto = nombre.strip().lower()
    previas = (
        Transaccion.objects.filter(usuario=usuario, tipo=tipo)
        .exclude(transaccion_categorias=None)
        .order_by('-fecha', '-id').values_list('id', 'nombre')[:HISTORIA_CATEGORIAS]
    )
    mejor, puntaje = None, 0
    for id_, previo in previas:  # de la más reciente a la más vieja: gana la última
        p = 3 if previo.strip().lower() == exacto else parecido(clave, clave_comercio(previo))
        if p > puntaje:
            mejor, puntaje = id_, p
            if p == 3:
                break
    if mejor:
        return list(TransaccionCategoria.objects.filter(transaccion_id=mejor, categoria__activa=True)
                    .values_list('categoria_id', flat=True))
    return categoria_con_ia(usuario, nombre, tipo)


PROMPT_CATEGORIA = """Clasifica una compra hecha en Colombia en UNA de las categorías de la persona.
Responde SOLO un JSON: {"categoria": "el nombre exacto de la lista, o vacío si ninguna encaja con claridad"}"""


def categoria_con_ia(usuario, nombre, tipo):
    """Comercio nuevo: la IA elige entre las categorías que ya tienes (nunca inventa una)."""
    if tipo != 'gasto' or not clave_comercio(nombre) or not os.getenv('GROQ_API_KEY'):
        return []
    categorias = dict(
        (n.lower(), id_) for id_, n in
        Categoria.objects.filter(usuario=usuario, tipo='gasto', activa=True).values_list('id', 'nombre')
    )
    if not categorias:
        return []
    lista = ', '.join(sorted(categorias))
    datos = pedir_a_groq(PROMPT_CATEGORIA, f'Comercio: {nombre}\nCategorías: {lista}')
    elegida = str((datos or {}).get('categoria') or '').strip().lower()
    return [categorias[elegida]] if elegida in categorias else []


# ── Registrar ───────────────────────────────────────────────────────

def plan_de_registro(usuario, datos, cuentas, pista_billetera, hoy):
    """
    Traduce lo entendido a una transacción. Devuelve (campos, motivo_si_falta_algo).
    Una compra en dólares o euros se pasa a pesos con la tasa de hoy (o se guarda en
    dólares, si la cuenta es en dólares).
    """
    campos, motivo = plan_en_pesos(usuario, datos, cuentas, pista_billetera, hoy)
    if not campos:
        return None, motivo
    moneda = datos.get('moneda') or 'COP'
    try:
        campos.update(monedas.completar_montos(
            campos.get('cuenta_origen'), campos.get('cuenta_destino'),
            monto=campos['monto'] if moneda == 'COP' else None,
            moneda=moneda,
            monto_moneda=datos.get('monto_original') if moneda != 'COP' else None,
        ))
    except monedas.SinTasa:
        return None, f'Fue en {moneda} {datos.get("monto_original")} y no hay tasa de cambio ahora: regístralo a mano.'
    except ValueError as e:
        return None, str(e)
    return campos, ''


def plan_en_pesos(usuario, datos, cuentas, pista_billetera, hoy):
    ident = datos.get('digitos') or pista_billetera or ''
    cuenta = buscar_cuenta(cuentas, ident)
    fecha = leer_fecha(datos.get('fecha_texto'), hoy) or hoy
    base = {'usuario': usuario, 'monto': datos['monto'], 'fecha': fecha, 'origen': 'sms'}
    etiqueta = f'*{ident[-4:]}' if ident.isdigit() else ident.capitalize()

    if not cuenta:
        if not ident:
            return None, 'El SMS no dice de qué cuenta salió la plata.'
        return None, f'No sé a qué cuenta corresponde {etiqueta}.'

    clase = datos['clase']
    if clase == 'retiro':
        # Sacar plata del cajero no es gasto si tienes una cuenta de efectivo: es moverla
        efectivo = next((c for c in cuentas if c.id != cuenta.id and 'efectivo' in c.nombre.lower()), None)
        if efectivo:
            return {**base, 'tipo': 'transferencia', 'nombre': f'Retiro a {efectivo.nombre}',
                    'cuenta_origen': cuenta, 'cuenta_destino': efectivo}, ''
        return {**base, 'tipo': 'gasto', 'nombre': 'Retiro de efectivo', 'cuenta_origen': cuenta}, ''
    if clase == 'compra':
        nombre = datos.get('comercio') or 'Compra'
        return {**base, 'tipo': 'gasto', 'nombre': nombre, 'cuenta_origen': cuenta}, ''
    if clase == 'recibida':
        de = datos.get('contraparte')
        return {**base, 'tipo': 'ingreso', 'nombre': f'Transferencia de {de}' if de else 'Transferencia recibida',
                'cuenta_destino': cuenta}, ''
    if clase == 'enviada':
        destino = buscar_cuenta([c for c in cuentas if c.id != cuenta.id], datos.get('destino'))
        if destino:
            return {**base, 'tipo': 'transferencia', 'nombre': f'Transferencia a {destino.nombre}',
                    'cuenta_origen': cuenta, 'cuenta_destino': destino}, ''
        d = datos.get('destino') or ''
        a = datos.get('contraparte')
        nombre = f'Transferencia a *{d[-4:]}' if d else f'Transferencia a {a}' if a else 'Transferencia enviada'
        return {**base, 'tipo': 'gasto', 'nombre': nombre, 'cuenta_origen': cuenta}, ''
    return None, 'No entendí qué tipo de movimiento es.'


def unir_con_contraparte(campos, clase):
    """
    Plata que pasa entre dos cuentas propias llega como dos SMS (uno sale, otro entra).
    Si ya se registró la otra mitad hace poco, se convierte en una sola transferencia.
    """
    if clase not in ('recibida', 'enviada'):
        return None
    desde = timezone.now() - VENTANA_TRANSFERENCIA
    otra = Transaccion.objects.filter(
        usuario=campos['usuario'], origen='sms', monto=campos['monto'], creada_en__gte=desde,
        mensajes__datos__clase='enviada' if clase == 'recibida' else 'recibida',
    )
    if clase == 'recibida':
        otra = otra.filter(tipo='gasto').exclude(cuenta_origen=campos['cuenta_destino'])
    else:
        otra = otra.filter(tipo='ingreso').exclude(cuenta_destino=campos['cuenta_origen'])
    otra = otra.order_by('-creada_en').first()
    if not otra:
        return None
    origen = otra.cuenta_origen if clase == 'recibida' else campos['cuenta_origen']
    destino = campos['cuenta_destino'] if clase == 'recibida' else otra.cuenta_destino
    otra.tipo = 'transferencia'
    otra.cuenta_origen, otra.cuenta_destino = origen, destino
    otra.nombre = f'Transferencia a {destino.nombre}'
    otra.save()
    otra.transaccion_categorias.all().delete()
    return otra


def registrar(mensaje, datos, cuentas, hoy):
    """Crea la transacción de un mensaje entendido. Devuelve el motivo si no se pudo."""
    campos, motivo = plan_de_registro(mensaje.usuario, datos, cuentas, billetera(mensaje.remitente, mensaje.texto), hoy)
    if not campos:
        return motivo
    with db_transaction.atomic():
        trans = unir_con_contraparte(campos, datos['clase'])
        if not trans:
            trans = Transaccion.objects.create(**campos, notas='Registrada automáticamente desde un SMS del banco.')
            cats = categorias_aprendidas(mensaje.usuario, trans.nombre, trans.tipo)
            TransaccionCategoria.objects.bulk_create([
                TransaccionCategoria(transaccion=trans, categoria_id=c) for c in cats
            ])
        mensaje.transaccion = trans
        mensaje.estado = 'registrado'
        mensaje.motivo = ''
        mensaje.save()
    if trans.tipo == 'gasto':
        from .semana import revisar_tope
        revisar_tope(mensaje.usuario, hoy, trans.fecha)
    return ''


def procesar_sms(usuario, remitente, texto):
    """
    Punto de entrada del atajo. Devuelve (mensaje, creado).
    creado=False si el mismo SMS ya había llegado antes.
    """
    texto = (texto or '').strip()
    remitente = (remitente or '').strip()[:40]
    hoy = timezone.localdate()
    h = huella(remitente, texto)

    existente = MensajeBanco.objects.filter(usuario=usuario, huella=h).first()
    if existente:
        return existente, False

    if PALABRAS_SEGURIDAD.search(texto) and not con_patrones(texto) and not parece_movimiento(texto):
        # Códigos y claves: no se guarda el texto
        msg = MensajeBanco(usuario=usuario, remitente=remitente, texto='(mensaje de seguridad, no se guarda)',
                           huella=h, estado='descartado', motivo='Mensaje de seguridad.')
    else:
        msg = MensajeBanco(usuario=usuario, remitente=remitente, texto=enmascarar(texto), huella=h)
        leer(msg, texto)
    try:
        msg.save()
    except IntegrityError:
        # Llegó dos veces al mismo tiempo
        return MensajeBanco.objects.get(usuario=usuario, huella=h), False

    intentar_registro(msg, hoy)
    return msg, True


CLASES = ('compra', 'retiro', 'recibida', 'enviada')


def leer(msg, texto):
    """Entiende el SMS y deja el mensaje en su estado inicial (sin guardar)."""
    datos, metodo, motivo = entender(msg.remitente, texto)
    msg.datos, msg.metodo, msg.motivo = datos or {}, metodo, motivo
    msg.estado = 'pendiente'
    if datos and datos.get('clase') == 'otro':
        if parece_movimiento(texto):
            # La IA dijo que no, pero habla de plata y trae una cifra: mejor que lo mires tú
            msg.datos = {'monto': monto_probable(texto)}
            msg.motivo = 'No estoy seguro de qué movimiento es. Revísalo y regístralo a mano.'
        else:
            msg.estado = 'descartado'


def intentar_registro(msg, hoy):
    if msg.estado == 'pendiente' and msg.datos.get('monto') and msg.datos.get('clase') in CLASES:
        motivo = registrar(msg, msg.datos, list(Cuenta.objects.filter(usuario=msg.usuario, activa=True)), hoy)
        if motivo:
            msg.motivo = motivo
            msg.save(update_fields=['motivo'])


def monto_probable(texto):
    """La primera cifra con signo de moneda ('$85.000', 'COP19.800'), o la más grande."""
    m = re.search(r'(?:cop|usd|eur|us\$|€|\$)\s?(\d[\d.,]*\d|\d)', texto, re.I)
    if m:
        return a_pesos(m.group(1))
    montos = montos_en_texto(texto)
    return max(montos) if montos else None


def reprocesar_pendientes(usuario):
    """Tras asignar una terminación a una cuenta, registra lo que estaba esperando."""
    cuentas = list(Cuenta.objects.filter(usuario=usuario, activa=True))
    hoy = timezone.localdate()
    registrados = 0
    for msg in MensajeBanco.objects.filter(usuario=usuario, estado='pendiente').exclude(datos={}):
        if not msg.datos.get('monto') or msg.datos.get('clase') not in CLASES:
            continue
        motivo = registrar(msg, msg.datos, cuentas, hoy)
        if motivo:
            if motivo != msg.motivo:
                msg.motivo = motivo
                msg.save(update_fields=['motivo'])
        else:
            registrados += 1
    return registrados


def fragmento(texto, n=50):
    t = ' '.join((texto or '').split())
    return t if len(t) <= n else t[:n - 1] + '…'


def parece_sms(texto):
    """
    Un SMS de movimiento trae letras y un número. Si llega algo como '85784' o 'Mensaje',
    el atajo está mandando otra variable (el remitente, el nombre del objeto) y no el texto.
    """
    t = (texto or '').strip()
    return len(t) >= 20 and re.search(r'[a-záéíóúñ]', t, re.I) and re.search(r'\d', t)


def releer(msg, hoy=None):
    """Vuelve a leer un SMS guardado (p. ej. uno ignorado) con las reglas de hoy."""
    leer(msg, msg.texto)
    msg.save()
    intentar_registro(msg, hoy or timezone.localdate())
    return msg


def releer_ignorados(usuario, dias=60):
    """Tras mejorar el lector: vuelve a leer los ignorados recientes. Devuelve cuántos se registraron."""
    desde = timezone.now() - timedelta(days=dias)
    hoy = timezone.localdate()
    registrados = 0
    for msg in MensajeBanco.objects.filter(usuario=usuario, estado='descartado', recibido_en__gte=desde) \
            .exclude(texto__startswith='(mensaje de seguridad'):
        releer(msg, hoy)
        registrados += msg.estado == 'registrado'
    return registrados


def resumen_para_atajo(msg):
    """Texto corto para la notificación del iPhone."""
    if msg.estado == 'registrado' and msg.transaccion:
        t = msg.transaccion
        monto = f'${t.monto:,.0f}'.replace(',', '.')
        if t.moneda != 'COP' and t.monto_moneda:
            monto += f' ({t.moneda} {t.monto_moneda})'
        return f'Registrado: {monto} · {t.nombre}'
    if msg.estado == 'descartado':
        # Mostrar lo que llegó: si no es el SMS, el problema está en la variable del atajo
        return f'Ignorado: no parece un movimiento. Llegó: «{fragmento(msg.texto)}»'
    return f'Por revisar en FinTracker: {msg.motivo or "falta un dato"}'
