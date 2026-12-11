# Modelos principales de FinTracker
from django.db import models
from django.contrib.auth.models import User


class PerfilUsuario(models.Model):
    """Perfil extendido del usuario — uno por cada User de Django"""

    usuario = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name='perfil',
    )
    # PIN de respaldo hasheado — nunca en texto plano
    pin_hash = models.CharField(max_length=256, blank=True, default='')
    # Día del mes en que resetea el período (1 = mes calendario, 15 = del 15 al 15)
    periodo_inicio = models.PositiveSmallIntegerField(default=1)
    creado_en = models.DateTimeField(auto_now_add=True)
    # Challenge temporal de WebAuthn — se sobreescribe en cada intento
    webauthn_challenge = models.CharField(max_length=256, blank=True, default='')
    # Token del atajo de iPhone que envía los SMS del banco. Solo se guarda su hash.
    token_ingesta = models.CharField(max_length=64, blank=True, default='', db_index=True)
    token_ingesta_creado = models.DateTimeField(null=True, blank=True)
    token_ingesta_usado = models.DateTimeField(null=True, blank=True)
    # Última versión de "Novedades" que vio: se muestra una sola vez por cuenta, en cualquier dispositivo
    novedades_vistas = models.CharField(max_length=60, blank=True, default='')
    # Al cambiar la contraseña: las sesiones abiertas antes de esta fecha ya no se renuevan
    sesiones_desde = models.DateTimeField(null=True, blank=True)
    # Tope de gasto por semana (lunes a domingo). Vacío = sin tope.
    tope_semanal = models.BigIntegerField(null=True, blank=True)

    class Meta:
        verbose_name = 'Perfil de usuario'
        verbose_name_plural = 'Perfiles de usuario'

    def __str__(self):
        return f'Perfil de {self.usuario.username}'


class IntentoAcceso(models.Model):
    """
    Intentos fallidos de inicio de sesión por nombre de usuario (exista o no, para no
    revelar qué cuentas existen). Tras varios seguidos, la cuenta se bloquea un rato.
    """
    usuario_clave = models.CharField(max_length=150, unique=True)
    fallidos = models.PositiveSmallIntegerField(default=0)
    bloqueado_hasta = models.DateTimeField(null=True, blank=True)
    actualizado = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'{self.usuario_clave}: {self.fallidos}'


class Cuenta(models.Model):
    """Cuenta bancaria, de efectivo o ahorro — separada por usuario"""

    TIPOS = [
        ('activo', 'Activo'),
        ('pasivo', 'Pasivo'),
        ('credito', 'Tarjeta de crédito'),
    ]
    # Tipos cuyo saldo es plata que se debe
    TIPOS_DEUDA = ('pasivo', 'credito')
    MONEDAS = [('COP', 'Peso colombiano'), ('USD', 'Dólar'), ('EUR', 'Euro')]

    usuario = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='cuentas',
    )
    nombre = models.CharField(max_length=100)
    tipo = models.CharField(max_length=20, choices=TIPOS, default='activo')
    # En la moneda de la cuenta (con centavos para USD y EUR)
    balance_inicial = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    # Las tarjetas de crédito colombianas facturan en pesos: siempre COP
    moneda = models.CharField(max_length=3, choices=MONEDAS, default='COP')
    color_hex = models.CharField(max_length=7, default='#3A86FF')
    activa = models.BooleanField(default=True)
    creada_en = models.DateTimeField(auto_now_add=True)

    # Solo tarjetas de crédito
    cupo = models.BigIntegerField(null=True, blank=True)
    dia_corte = models.PositiveSmallIntegerField(null=True, blank=True)  # 1-31
    dia_pago = models.PositiveSmallIntegerField(null=True, blank=True)   # 1-31, fecha límite

    # Cómo aparece la cuenta en los SMS del banco: últimos dígitos de tarjetas y cuentas,
    # o una palabra para billeteras sin número. Separados por espacio: "8174 5284", "nequi".
    terminaciones = models.CharField(max_length=120, blank=True, default='')

    class Meta:
        ordering = ['nombre']
        unique_together = ['usuario', 'nombre']
        verbose_name = 'Cuenta'
        verbose_name_plural = 'Cuentas'

    def __str__(self):
        return f'{self.nombre} ({self.usuario.username})'

    @staticmethod
    def calcular_balance(tipo, inicial, entradas, salidas):
        """
        Activo: lo que tienes (entra suma, sale resta).
        Pasivo: lo que debes (cargar a la deuda suma, abonarle resta).
        """
        if tipo in Cuenta.TIPOS_DEUDA:
            return inicial + salidas - entradas
        return inicial + entradas - salidas

    @property
    def balance_actual(self):
        """
        Balance real, en la moneda de la cuenta: las de pesos suman `monto`; las de dólares
        o euros, `monto_moneda`. Usa las sumas anotadas por la vista si existen (1 consulta).
        """
        extranjera = self.moneda != 'COP'
        sufijo = '_moneda' if extranjera else ''
        entradas = getattr(self, f'total_entradas{sufijo}', None)
        salidas = getattr(self, f'total_salidas{sufijo}', None)
        if entradas is None or salidas is None:
            from django.db.models import Sum
            campo = 'monto_moneda' if extranjera else 'monto'
            entradas = self.transacciones_destino.aggregate(total=Sum(campo))['total'] or 0
            salidas = self.transacciones_origen.aggregate(total=Sum(campo))['total'] or 0
        return self.calcular_balance(self.tipo, self.balance_inicial, entradas, salidas)


class Categoria(models.Model):
    """
    Categoría de presupuesto — separada por usuario.
    Samuel arranca con las 14 categorías traducidas al español.
    """

    TIPOS = [
        ('ingreso', 'Ingreso'),
        ('gasto', 'Gasto'),
        ('ahorro', 'Ahorro'),
    ]

    usuario = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='categorias',
    )
    nombre = models.CharField(max_length=100)
    tipo = models.CharField(max_length=20, choices=TIPOS)
    # Nullable — arrancan vacíos, Samuel los llena cuando quiera
    presupuesto_mensual = models.BigIntegerField(null=True, blank=True)
    presupuesto_semanal = models.BigIntegerField(null=True, blank=True)
    color_hex = models.CharField(max_length=7, default='#3A86FF')
    activa = models.BooleanField(default=True)
    # ¿Sus gastos cuentan en el tope semanal? Los fijos (arriendo, colegio) se apagan.
    en_tope_semanal = models.BooleanField(default=True)

    class Meta:
        ordering = ['tipo', 'nombre']
        unique_together = ['usuario', 'nombre']
        verbose_name = 'Categoría'
        verbose_name_plural = 'Categorías'

    def __str__(self):
        return f'{self.nombre} ({self.tipo}) — {self.usuario.username}'


class Transaccion(models.Model):
    """Transacción financiera — gasto, ingreso o ahorro"""

    TIPOS = [
        ('gasto', 'Gasto'),
        ('ingreso', 'Ingreso'),
        ('ahorro', 'Ahorro'),
        # Mover plata entre cuentas propias, p. ej. pagar la tarjeta.
        # No es gasto ni ingreso: el gasto ya se contó al comprar con la tarjeta.
        ('transferencia', 'Transferencia'),
    ]

    # Dueño directo: no depende de las cuentas (si se borra una cuenta,
    # la transacción sigue en el historial) y permite indexar por usuario.
    usuario = models.ForeignKey(
        User,
        null=True,
        on_delete=models.CASCADE,
        related_name='transacciones',
    )
    nombre = models.CharField(max_length=200)
    # Siempre en pesos (lo que vale el movimiento en COP): con él se hacen los reportes,
    # el presupuesto y el tope semanal, sin importar la moneda de la cuenta.
    monto = models.BigIntegerField()
    # Si fue en otra moneda: cuánto en esa moneda y a qué tasa (pesos por unidad)
    moneda = models.CharField(max_length=3, default='COP')
    monto_moneda = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    tasa = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    fecha = models.DateField()
    tipo = models.CharField(max_length=20, choices=TIPOS)

    # De dónde sale la plata — vacío si es ingreso nuevo
    cuenta_origen = models.ForeignKey(
        Cuenta,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='transacciones_origen',
    )

    # A dónde entra la plata — vacío si es gasto
    cuenta_destino = models.ForeignKey(
        Cuenta,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='transacciones_destino',
    )

    # Multi-categoría: ej. "Novia + Comida y bebidas"
    categorias = models.ManyToManyField(
        Categoria,
        through='TransaccionCategoria',
        blank=True,
    )

    # Plantilla que la generó (si fue auto-registrada). Evita duplicados por día.
    recurrente = models.ForeignKey(
        'TransaccionRecurrente',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='transacciones',
    )

    ORIGENES = [
        ('manual', 'Manual'),
        ('sms', 'SMS del banco'),
    ]
    origen = models.CharField(max_length=10, choices=ORIGENES, default='manual')

    # Compras con tarjeta de crédito a cuotas: se factura una cuota por corte
    cuotas = models.PositiveSmallIntegerField(default=1)

    notas = models.TextField(blank=True, default='')
    creada_en = models.DateTimeField(auto_now_add=True)
    actualizada_en = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-fecha', '-id']
        verbose_name = 'Transacción'
        verbose_name_plural = 'Transacciones'
        indexes = [
            # Historial, resumen del mes y gráficas: siempre usuario + rango de fechas
            models.Index(fields=['usuario', '-fecha', '-id'], name='trans_usuario_fecha'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['recurrente', 'fecha'],
                condition=models.Q(recurrente__isnull=False),
                name='recurrente_una_vez_por_dia',
            ),
        ]

    def __str__(self):
        return f'{self.nombre} — ${self.monto:,}'


class TransaccionCategoria(models.Model):
    """Tabla intermedia explícita entre Transaccion y Categoria"""

    transaccion = models.ForeignKey(
        Transaccion,
        on_delete=models.CASCADE,
        related_name='transaccion_categorias',
    )
    categoria = models.ForeignKey(
        Categoria,
        on_delete=models.CASCADE,
        related_name='transaccion_categorias',
    )

    class Meta:
        unique_together = ['transaccion', 'categoria']
        verbose_name = 'Categoría de transacción'
        verbose_name_plural = 'Categorías de transacciones'

    def __str__(self):
        return f'{self.transaccion} → {self.categoria}'


class TransaccionRecurrente(models.Model):
    """
    Plantilla para transacciones que se repiten.
    SIN datos precargados — Samuel las crea manualmente.
    """

    FRECUENCIAS = [
        ('diaria', 'Diaria'),
        ('semanal', 'Semanal'),
        ('quincenal', 'Quincenal'),
        ('mensual', 'Mensual'),
    ]

    usuario = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='recurrentes',
    )
    nombre = models.CharField(max_length=200)
    monto = models.BigIntegerField()
    tipo = models.CharField(max_length=20, choices=Transaccion.TIPOS)
    categoria = models.ForeignKey(
        Categoria,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    cuenta_origen = models.ForeignKey(
        Cuenta,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='recurrentes_origen',
    )
    cuenta_destino = models.ForeignKey(
        Cuenta,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='recurrentes_destino',
    )
    frecuencia = models.CharField(
        max_length=20,
        choices=FRECUENCIAS,
        default='mensual',
    )
    # Día de ejecución: para mensual/quincenal = día del mes (1-28),
    # para semanal = día de la semana (1=lunes … 7=domingo).
    # Nulo = sin auto-registro (solo manual).
    dia_ejecucion = models.PositiveSmallIntegerField(null=True, blank=True)
    # Fecha de la última ejecución automática
    ultima_ejecucion = models.DateField(null=True, blank=True)
    activa = models.BooleanField(default=True)
    creada_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['nombre']
        verbose_name = 'Transacción recurrente'
        verbose_name_plural = 'Transacciones recurrentes'

    def __str__(self):
        return f'{self.nombre} ({self.frecuencia}) — {self.usuario.username}'


class UserCredential(models.Model):
    """Almacena las llaves públicas de WebAuthn para el login biométrico"""
    usuario = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='credentials',
    )
    credential_id = models.BinaryField(unique=True)
    public_key = models.BinaryField()
    sign_count = models.IntegerField(default=0)
    nickname = models.CharField(max_length=100, blank=True, default='Dispositivo desconocido')
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Credencial de usuario'
        verbose_name_plural = 'Credenciales de usuario'

    def __str__(self):
        return f'Llave {self.nickname} — {self.usuario.username}'

class MensajeBanco(models.Model):
    """
    SMS del banco recibido por el atajo del iPhone.
    Si se entiende y se sabe de qué cuenta es, se registra solo; si no, queda por revisar.
    """

    ESTADOS = [
        ('registrado', 'Registrado'),
        ('pendiente', 'Por revisar'),
        ('descartado', 'Descartado'),
    ]
    METODOS = [
        ('patron', 'Patrón conocido'),
        ('ia', 'IA'),
        ('ninguno', 'No reconocido'),
    ]

    usuario = models.ForeignKey(User, on_delete=models.CASCADE, related_name='mensajes_banco')
    remitente = models.CharField(max_length=40, blank=True, default='')
    # Texto con los números largos enmascarados (llaves, cuentas de terceros)
    texto = models.TextField()
    # Hash del texto original: el mismo SMS no se registra dos veces
    huella = models.CharField(max_length=64)
    recibido_en = models.DateTimeField(auto_now_add=True)
    estado = models.CharField(max_length=12, choices=ESTADOS, default='pendiente')
    metodo = models.CharField(max_length=10, choices=METODOS, default='ninguno')
    # Lo que se entendió: clase, monto, comercio, dígitos, fecha…
    datos = models.JSONField(default=dict, blank=True)
    motivo = models.CharField(max_length=200, blank=True, default='')
    transaccion = models.ForeignKey(
        Transaccion, null=True, blank=True, on_delete=models.SET_NULL, related_name='mensajes',
    )

    class Meta:
        ordering = ['-recibido_en']
        verbose_name = 'Mensaje del banco'
        verbose_name_plural = 'Mensajes del banco'
        constraints = [
            models.UniqueConstraint(fields=['usuario', 'huella'], name='mensaje_unico_por_usuario'),
        ]

    def __str__(self):
        return f'{self.remitente}: {self.texto[:40]}'


class SuscripcionPush(models.Model):
    """Un teléfono o navegador que recibe notificaciones (Web Push)."""
    usuario = models.ForeignKey(User, on_delete=models.CASCADE, related_name='suscripciones_push')
    endpoint = models.URLField(max_length=600, unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    dispositivo = models.CharField(max_length=120, blank=True, default='')
    creada_en = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.usuario.username} · {self.dispositivo or self.endpoint[:40]}'


class AvisoEnviado(models.Model):
    """Recordatorios ya enviados: cada uno sale una sola vez aunque el cron corra varias."""
    usuario = models.ForeignKey(User, on_delete=models.CASCADE, related_name='avisos_enviados')
    clave = models.CharField(max_length=120)   # p. ej. 'pago-3:12:2026-10-05'
    enviado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ['usuario', 'clave']


class TasaCambio(models.Model):
    """Cuántos pesos vale una unidad de cada moneda. Se refresca sola cada pocas horas."""
    moneda = models.CharField(max_length=3, unique=True)
    cop = models.DecimalField(max_digits=16, decimal_places=4)
    actualizada = models.DateTimeField()
    fuente = models.CharField(max_length=60, blank=True, default='')

    def __str__(self):
        return f'1 {self.moneda} = {self.cop} COP'


class TasaDiaria(models.Model):
    """Una tasa por moneda y día: sirve para mostrar cuánto subió o bajó desde ayer."""
    moneda = models.CharField(max_length=3)
    fecha = models.DateField()
    cop = models.DecimalField(max_digits=16, decimal_places=4)

    class Meta:
        unique_together = ['moneda', 'fecha']
        ordering = ['-fecha']
