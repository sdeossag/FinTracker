# Vistas de FinTracker — endpoints de la API REST
from datetime import date, timedelta

from django.db import IntegrityError, transaction as db_transaction
from django.db.models import BigIntegerField, DecimalField, Exists, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce, TruncMonth
from django.utils import timezone
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
import base64
import hashlib
import secrets

import json
from webauthn import (
    generate_registration_options, verify_registration_response,
    generate_authentication_options, verify_authentication_response,
    options_to_json, base64url_to_bytes,
)
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.structs import PublicKeyCredentialDescriptor

from . import monedas, notificaciones, semana
from .seguridad import error_email, error_usuario
from .tarjetas import estados_tarjetas
from .ingesta import (
    billetera, entender, fragmento, parece_sms, plan_de_registro, procesar_sms, releer, releer_ignorados,
    reprocesar_pendientes,
    resumen_para_atajo,
)
from .models import (
    Cuenta, Categoria, MensajeBanco, Transaccion, TransaccionCategoria, TransaccionRecurrente,
    UserCredential, PerfilUsuario, SuscripcionPush,
)
from .serializers import (
    MensajeBancoSerializer,
    CuentaSerializer,
    CategoriaSerializer,
    TransaccionSerializer,
    TransaccionRecurrenteSerializer,
    UserCredentialSerializer,
    WebAuthnRegistrationResponseSerializer,
    WebAuthnAuthResponseSerializer,
)


def rango_mes(anio, mes):
    """[primer día del mes, primer día del mes siguiente) — filtro por rango, usa el índice."""
    inicio = date(anio, mes, 1)
    fin = date(anio + 1, 1, 1) if mes == 12 else date(anio, mes + 1, 1)
    return inicio, fin


def restar_meses(anio, mes, n):
    """Devuelve (año, mes) n meses antes."""
    total = anio * 12 + (mes - 1) - n
    return total // 12, total % 12 + 1


def sumas_por_tipo(qs):
    """Totales de ingresos, gastos y ahorros en una sola consulta."""
    return qs.aggregate(**{
        clave: Coalesce(Sum('monto', filter=Q(tipo=tipo)), 0)
        for clave, tipo in (('ingresos', 'ingreso'), ('gastos', 'gasto'), ('ahorros', 'ahorro'))
    })


def cuentas_con_saldo(usuario):
    """
    Cuentas activas con entradas y salidas anotadas: el saldo de todas en una sola consulta.
    En pesos (`monto`) y en la moneda extranjera (`monto_moneda`), para las cuentas en USD/EUR.
    """
    def total(campo, suma='monto', tipo=BigIntegerField()):
        return Coalesce(
            Subquery(
                Transaccion.objects.filter(**{campo: OuterRef('pk')})
                .order_by().values(campo).annotate(t=Sum(suma)).values('t'),
                output_field=tipo,
            ),
            0,
            output_field=tipo,
        )

    decimal = DecimalField(max_digits=18, decimal_places=2)
    return Cuenta.objects.filter(usuario=usuario, activa=True).annotate(
        total_entradas=total('cuenta_destino'),
        total_salidas=total('cuenta_origen'),
        total_entradas_moneda=total('cuenta_destino', 'monto_moneda', decimal),
        total_salidas_moneda=total('cuenta_origen', 'monto_moneda', decimal),
    )


def tasas_para(cuentas):
    """Solo se consultan las tasas si hay alguna cuenta en otra moneda."""
    if not any(c.moneda != 'COP' for c in cuentas):
        return {}
    try:
        return monedas.tasas()
    except monedas.SinTasa:
        return {}


class CuentaViewSet(viewsets.ModelViewSet):
    """CRUD completo de cuentas — solo las del usuario autenticado"""
    serializer_class = CuentaSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return cuentas_con_saldo(self.request.user)

    def list(self, request, *args, **kwargs):
        cuentas = list(self.get_queryset())
        # Estado de todas las tarjetas con una sola consulta extra
        contexto = {
            **self.get_serializer_context(),
            'estados_tarjeta': estados_tarjetas(cuentas, timezone.localdate()),
            'tasas': tasas_para(cuentas),
        }
        return Response(CuentaSerializer(cuentas, many=True, context=contexto).data)


class CategoriaViewSet(viewsets.ModelViewSet):
    """CRUD completo de categorías — solo las del usuario autenticado"""
    serializer_class = CategoriaSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        qs = Categoria.objects.filter(
            usuario=self.request.user,
            activa=True,
        )
        # Filtro opcional por tipo: /api/categorias/?tipo=gasto
        tipo = self.request.query_params.get('tipo')
        if tipo:
            qs = qs.filter(tipo=tipo)
        return qs

    @action(detail=False, methods=['get'], url_path='gastos-mes')
    def gastos_mes(self, request):
        """
        Retorna cuánto se gastó en cada categoría en el mes actual.
        Usado por la pantalla de presupuesto para las barras de progreso.
        Formato: { categoria_id: monto_gastado }
        """
        hoy = timezone.localdate()
        inicio, fin = rango_mes(hoy.year, hoy.month)
        filas = (
            TransaccionCategoria.objects.filter(
                transaccion__usuario=request.user,
                transaccion__tipo='gasto',
                transaccion__fecha__gte=inicio,
                transaccion__fecha__lt=fin,
            )
            .values('categoria_id')
            .annotate(total=Sum('transaccion__monto'))
        )
        return Response({f['categoria_id']: f['total'] for f in filas})


class TransaccionViewSet(viewsets.ModelViewSet):
    """CRUD completo de transacciones — solo las del usuario autenticado"""
    serializer_class = TransaccionSerializer
    permission_classes = [IsAuthenticated]

    LIMITE_MAXIMO = 200

    def get_queryset(self):
        # Cuentas y categorías en 2 consultas extra, no 3 por cada fila
        qs = (
            Transaccion.objects.filter(usuario=self.request.user)
            .select_related('cuenta_origen', 'cuenta_destino')
            .prefetch_related('transaccion_categorias__categoria')
            .order_by('-fecha', '-id')
        )
        params = self.request.query_params

        # Filtro opcional por tipo: /api/transacciones/?tipo=gasto
        tipo = params.get('tipo')
        if tipo:
            qs = qs.filter(tipo=tipo)

        # Filtro opcional por mes: /api/transacciones/?mes=2026-06
        mes = params.get('mes')
        if mes:
            try:
                anio, num = (int(x) for x in mes.split('-'))
                inicio, fin = rango_mes(anio, num)
                qs = qs.filter(fecha__gte=inicio, fecha__lt=fin)
            except ValueError:
                pass

        # Solo esta semana (lunes a domingo): ?semana=actual
        if params.get('semana') == 'actual':
            inicio = semana.inicio_semana(timezone.localdate())
            qs = qs.filter(fecha__gte=inicio, fecha__lt=inicio + timedelta(days=7))

        # Búsqueda por descripción o nombre de categoría: ?q=rappi
        q = params.get('q', '').strip()
        if q:
            qs = qs.filter(
                Q(nombre__icontains=q)
                | Exists(TransaccionCategoria.objects.filter(
                    transaccion=OuterRef('pk'), categoria__nombre__icontains=q,
                ))
            )

        return qs

    # Un gasto nuevo o editado puede cruzar el 80 % o el 100 % del tope semanal
    def perform_create(self, serializer):
        t = serializer.save()
        if t.tipo == 'gasto':
            semana.revisar_tope(self.request.user, timezone.localdate(), t.fecha)

    def perform_update(self, serializer):
        t = serializer.save()
        if t.tipo == 'gasto':
            semana.revisar_tope(self.request.user, timezone.localdate(), t.fecha)

    def list(self, request, *args, **kwargs):
        """
        Sin ?limite= devuelve la lista completa (compatibilidad).
        Con ?limite=N devuelve una página: { resultados, siguiente }.
        `siguiente` es el cursor para ?antes=, del tipo 2026-09-22_1534.
        """
        qs = self.get_queryset()
        limite = request.query_params.get('limite')
        if limite is None:
            return Response(self.get_serializer(qs, many=True).data)

        try:
            limite = max(1, min(int(limite), self.LIMITE_MAXIMO))
        except ValueError:
            limite = 50

        antes = request.query_params.get('antes')
        if antes:
            try:
                fecha_txt, id_txt = antes.split('_')
                fecha = date.fromisoformat(fecha_txt)
                qs = qs.filter(Q(fecha__lt=fecha) | Q(fecha=fecha, id__lt=int(id_txt)))
            except ValueError:
                return Response({'error': 'Cursor inválido.'}, status=status.HTTP_400_BAD_REQUEST)

        pagina = list(qs[:limite + 1])
        hay_mas = len(pagina) > limite
        pagina = pagina[:limite]
        ultima = pagina[-1] if pagina else None
        return Response({
            'resultados': self.get_serializer(pagina, many=True).data,
            'siguiente': f'{ultima.fecha.isoformat()}_{ultima.id}' if hay_mas else None,
        })

    @action(detail=False, methods=['get'], url_path='resumen-mes')
    def resumen_mes(self, request):
        """
        Retorna totales de ingresos, gastos y ahorros del mes actual.
        Usado por la pantalla de inicio.
        Formato: { ingresos: N, gastos: N, ahorros: N }
        """
        hoy = timezone.localdate()
        inicio, fin = rango_mes(hoy.year, hoy.month)
        return Response(sumas_por_tipo(Transaccion.objects.filter(
            usuario=request.user, fecha__gte=inicio, fecha__lt=fin,
        )))

    @action(detail=False, methods=['get'], url_path='analytics')
    def analytics(self, request):
        """
        Devuelve resumen, evolución mensual y gastos por categoría para el período dado.
        Param: periodo = mes | 3meses | 6meses | anio
        Todo se agrega en la base de datos: 3 consultas sin importar cuántas transacciones haya.
        """
        periodo = request.query_params.get('periodo', 'mes')
        hoy = timezone.localdate()
        n = {'mes': 1, '3meses': 3, '6meses': 6, 'anio': 12}.get(periodo, 1)

        fecha_inicio = date(*restar_meses(hoy.year, hoy.month, n - 1), 1)
        # Período anterior equivalente (misma duración, inmediatamente antes)
        prev_inicio = date(*restar_meses(fecha_inicio.year, fecha_inicio.month, n), 1)

        base = Transaccion.objects.filter(usuario=request.user)
        del_periodo = base.filter(fecha__gte=fecha_inicio, fecha__lte=hoy)

        # 1) Totales por mes y tipo
        filas = (
            del_periodo.annotate(m=TruncMonth('fecha'))
            .values('m', 'tipo').annotate(total=Sum('monto')).order_by()
        )
        por_mes = {(f['m'].year, f['m'].month, f['tipo']): f['total'] for f in filas}

        MESES = ['ene','feb','mar','abr','may','jun','jul','ago','sep','oct','nov','dic']
        mensual = []
        for i in range(n):
            y, m = restar_meses(hoy.year, hoy.month, n - 1 - i)
            mensual.append({
                'mes': f'{y}-{str(m).zfill(2)}',
                'mes_corto': MESES[m - 1],
                'ingresos': por_mes.get((y, m, 'ingreso'), 0),
                'gastos':   por_mes.get((y, m, 'gasto'), 0),
                'ahorros':  por_mes.get((y, m, 'ahorro'), 0),
            })
        ingresos_t = sum(x['ingresos'] for x in mensual)
        gastos_t   = sum(x['gastos'] for x in mensual)
        ahorros_t  = sum(x['ahorros'] for x in mensual)

        # 2) Período anterior
        ant = sumas_por_tipo(base.filter(fecha__gte=prev_inicio, fecha__lt=fecha_inicio))

        # 3) Gasto por categoría
        cats = list(
            TransaccionCategoria.objects.filter(
                transaccion__usuario=request.user,
                transaccion__tipo='gasto',
                transaccion__fecha__gte=fecha_inicio,
                transaccion__fecha__lte=hoy,
            )
            .values('categoria_id', 'categoria__nombre', 'categoria__color_hex')
            .annotate(monto=Sum('transaccion__monto'))
            .order_by('-monto')
        )
        total_cat = sum(c['monto'] for c in cats)
        por_categoria = [
            {
                'nombre': c['categoria__nombre'],
                'color':  c['categoria__color_hex'],
                'monto':  c['monto'],
                'porcentaje': round(c['monto'] / total_cat * 100) if total_cat else 0,
            }
            for c in cats
        ]

        return Response({
            'resumen': {
                'ingresos': ingresos_t,
                'gastos':   gastos_t,
                'ahorros':  ahorros_t,
                'balance':  ingresos_t - gastos_t,
            },
            'resumen_anterior': {
                **ant,
                'balance': ant['ingresos'] - ant['gastos'],
            },
            'mensual': mensual,
            'por_categoria': por_categoria,
        })


class TransaccionRecurrenteViewSet(viewsets.ModelViewSet):
    """CRUD de transacciones recurrentes — sin datos precargados"""
    serializer_class = TransaccionRecurrenteSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return TransaccionRecurrente.objects.filter(
            usuario=self.request.user,
        ).select_related('cuenta_origen', 'cuenta_destino', 'categoria')

    @action(detail=False, methods=['post'], url_path='ejecutar')
    def ejecutar(self, request):
        """
        Revisa todas las recurrentes activas del usuario y crea transacciones
        reales para las que correspondan ejecutarse hoy.
        """
        # Fecha de Colombia, no la del servidor (UTC): a las 7 p. m. el servidor ya está en "mañana"
        hoy = timezone.localdate()
        creadas = 0

        for rec in self.get_queryset().filter(activa=True):
            if not self._es_hoy(rec, hoy):
                continue
            try:
                # La restricción única (recurrente, fecha) impide duplicados si la app
                # se abre en dos dispositivos al mismo tiempo.
                # El monto de la plantilla va en la moneda de su cuenta principal
                principal = rec.cuenta_origen or rec.cuenta_destino
                extranjera = bool(principal and principal.moneda != 'COP')
                try:
                    montos = monedas.completar_montos(
                        rec.cuenta_origen, rec.cuenta_destino,
                        monto=None if extranjera else rec.monto,
                        monto_moneda=rec.monto if extranjera else None,
                        moneda=principal.moneda if principal else None,
                    )
                except (ValueError, monedas.SinTasa):
                    continue   # sin tasa hoy: se intenta en la próxima apertura
                with db_transaction.atomic():
                    transaccion = Transaccion.objects.create(
                        usuario=request.user,
                        recurrente=rec,
                        nombre=rec.nombre,
                        **montos,
                        tipo=rec.tipo,
                        fecha=hoy,
                        cuenta_origen=rec.cuenta_origen,
                        cuenta_destino=rec.cuenta_destino,
                        notas=f'Auto-registrada desde recurrente: {rec.nombre}',
                    )
                    if rec.categoria_id:
                        TransaccionCategoria.objects.create(
                            transaccion=transaccion,
                            categoria_id=rec.categoria_id,
                        )
                    rec.ultima_ejecucion = hoy
                    rec.save(update_fields=['ultima_ejecucion'])
            except IntegrityError:
                continue
            creadas += 1

        if creadas:
            semana.revisar_tope(request.user, hoy)
        return Response({'creadas': creadas})

    def _es_hoy(self, rec, hoy):
        """Determina si la recurrente debe ejecutarse hoy."""
        ult = rec.ultima_ejecucion

        if rec.frecuencia == 'diaria':
            return ult != hoy

        if rec.frecuencia == 'semanal':
            if rec.dia_ejecucion is None:
                return False
            if hoy.isoweekday() != rec.dia_ejecucion:
                return False
            return ult is None or (hoy - ult).days >= 7

        if rec.frecuencia == 'quincenal':
            if rec.dia_ejecucion is None:
                return False
            dia_alt = rec.dia_ejecucion + 15
            if hoy.day not in (rec.dia_ejecucion, dia_alt):
                return False
            return ult is None or (hoy - ult).days >= 14

        if rec.frecuencia == 'mensual':
            if rec.dia_ejecucion is None:
                return False
            if hoy.day != rec.dia_ejecucion:
                return False
            return ult is None or not (ult.year == hoy.year and ult.month == hoy.month)

        return False

class PerfilView(APIView):
    """Retorna y actualiza el perfil del usuario autenticado"""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        perfil, _ = PerfilUsuario.objects.get_or_create(usuario=request.user)
        return Response({
            'username': request.user.username,
            'email': request.user.email,
            'periodo_inicio': perfil.periodo_inicio,
            'novedades_vistas': perfil.novedades_vistas,
        })

    def patch(self, request):
        perfil, _ = PerfilUsuario.objects.get_or_create(usuario=request.user)

        # Usuario y correo, con las mismas reglas del registro. Si el usuario no cambia
        # no se revalida: las cuentas viejas conservan el suyo.
        nuevo_username = str(request.data.get('username', '')).strip().lower()
        if nuevo_username:
            nuevo_email = str(request.data.get('email', '')).strip().lower()
            yo = request.user
            cambia_usuario = nuevo_username != yo.username.lower()
            motivo = error_usuario(nuevo_username, excluir=yo) if cambia_usuario else ''
            if not motivo and nuevo_email != yo.email.lower():
                motivo = error_email(nuevo_email, excluir=yo)
            if motivo:
                return Response({'error': motivo}, status=status.HTTP_400_BAD_REQUEST)
            if cambia_usuario:
                yo.username = nuevo_username
            yo.email = nuevo_email
            yo.save(update_fields=['username', 'email'])

        # Novedades vistas (versión)
        vistas = request.data.get('novedades_vistas')
        if vistas is not None:
            perfil.novedades_vistas = str(vistas)[:60]
            perfil.save(update_fields=['novedades_vistas'])

        # Actualizar período de inicio
        periodo = request.data.get('periodo_inicio')
        if periodo is not None:
            try:
                periodo = int(periodo)
                if not (1 <= periodo <= 28):
                    return Response({'error': 'El período debe estar entre 1 y 28.'}, status=status.HTTP_400_BAD_REQUEST)
                perfil.periodo_inicio = periodo
                perfil.save()
            except (ValueError, TypeError):
                return Response({'error': 'Valor inválido.'}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            'username': request.user.username,
            'email': request.user.email,
            'periodo_inicio': perfil.periodo_inicio,
            'novedades_vistas': perfil.novedades_vistas,
        })


class WebAuthnCredentialsView(APIView):
    """Lista y elimina las credenciales biométricas del usuario autenticado"""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        credentials = UserCredential.objects.filter(
            usuario=request.user
        ).order_by('-creado_en')
        serializer = UserCredentialSerializer(credentials, many=True)
        return Response(serializer.data)

    def patch(self, request, pk=None):
        try:
            cred = UserCredential.objects.get(pk=pk, usuario=request.user)
            nickname = request.data.get('nickname', '').strip()
            if not nickname:
                return Response({'error': 'El nombre no puede estar vacío.'}, status=status.HTTP_400_BAD_REQUEST)
            cred.nickname = nickname
            cred.save()
            serializer = UserCredentialSerializer(cred)
            return Response(serializer.data)
        except UserCredential.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)

    def delete(self, request, pk=None):
        try:
            cred = UserCredential.objects.get(pk=pk, usuario=request.user)
            cred.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)
        except UserCredential.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)


# --- WebAuthn Implementation ---
import os

RP_ID   = os.getenv('WEBAUTHN_RP_ID',   'localhost')
RP_NAME = 'FinTracker'
ORIGIN  = os.getenv('WEBAUTHN_ORIGIN',  'http://localhost:5173')


def _get_or_create_perfil(user):
    from .models import PerfilUsuario
    perfil, _ = PerfilUsuario.objects.get_or_create(usuario=user)
    return perfil


class WebAuthnRegisterOptionsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        existing = UserCredential.objects.filter(usuario=user)

        options = generate_registration_options(
            rp_id=RP_ID,
            rp_name=RP_NAME,
            user_id=str(user.id).encode(),
            user_name=user.username,
            user_display_name=user.username,
            exclude_credentials=[
                PublicKeyCredentialDescriptor(id=bytes(c.credential_id))
                for c in existing
            ],
        )

        perfil = _get_or_create_perfil(user)
        perfil.webauthn_challenge = bytes_to_base64url(options.challenge)
        perfil.save(update_fields=['webauthn_challenge'])

        return Response(json.loads(options_to_json(options)))


class WebAuthnRegisterVerifyView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        try:
            perfil = _get_or_create_perfil(request.user)
            challenge_b64 = perfil.webauthn_challenge
            if not challenge_b64:
                return Response({'error': 'No challenge found'}, status=status.HTTP_400_BAD_REQUEST)

            verification = verify_registration_response(
                credential=dict(request.data),
                expected_challenge=base64url_to_bytes(challenge_b64),
                expected_rp_id=RP_ID,
                expected_origin=ORIGIN,
            )

            UserCredential.objects.create(
                usuario=request.user,
                credential_id=bytes(verification.credential_id),
                public_key=bytes(verification.credential_public_key),
                sign_count=verification.sign_count,
                nickname=request.data.get('nickname', 'Nuevo dispositivo'),
            )

            perfil.webauthn_challenge = ''
            perfil.save(update_fields=['webauthn_challenge'])

            return Response({'status': 'registered'}, status=status.HTTP_201_CREATED)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)


class WebAuthnAuthOptionsView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'login'

    def get(self, request):
        username = request.query_params.get('username')
        if not username:
            return Response({'error': 'Username required'}, status=status.HTTP_400_BAD_REQUEST)

        from django.contrib.auth.models import User
        user = User.objects.filter(username__iexact=username.strip()).first()
        credentials = UserCredential.objects.filter(usuario=user) if user else []

        options = generate_authentication_options(
            rp_id=RP_ID,
            allow_credentials=[
                PublicKeyCredentialDescriptor(id=bytes(c.credential_id))
                for c in credentials
            ],
        )
        # Usuario inexistente: la misma respuesta, para no revelar qué cuentas existen
        if not user:
            return Response(json.loads(options_to_json(options)))

        perfil = _get_or_create_perfil(user)
        perfil.webauthn_challenge = bytes_to_base64url(options.challenge)
        perfil.save(update_fields=['webauthn_challenge'])

        return Response(json.loads(options_to_json(options)))


class WebAuthnAuthVerifyView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'login'

    def post(self, request):
        try:
            data = request.data
            cred_id_bytes = base64url_to_bytes(data.get('id', ''))
            cred_obj = UserCredential.objects.get(credential_id=cred_id_bytes)

            perfil = _get_or_create_perfil(cred_obj.usuario)
            challenge_b64 = perfil.webauthn_challenge
            if not challenge_b64:
                return Response({'error': 'No challenge found'}, status=status.HTTP_400_BAD_REQUEST)

            verification = verify_authentication_response(
                credential=dict(data),
                expected_challenge=base64url_to_bytes(challenge_b64),
                expected_rp_id=RP_ID,
                expected_origin=ORIGIN,
                credential_public_key=bytes(cred_obj.public_key),
                credential_current_sign_count=cred_obj.sign_count,
            )

            cred_obj.sign_count = verification.new_sign_count
            cred_obj.save()

            perfil.webauthn_challenge = ''
            perfil.save(update_fields=['webauthn_challenge'])

            from rest_framework_simplejwt.tokens import RefreshToken
            refresh = RefreshToken.for_user(cred_obj.usuario)

            return Response({
                'access': str(refresh.access_token),
                'refresh': str(refresh),
            })
        except UserCredential.DoesNotExist:
            return Response({'error': 'Credencial no encontrada.'}, status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)


# ── Registro automático por SMS ─────────────────────────────────────

def _hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


class IngestaSMSView(APIView):
    """
    Lo llama el atajo del iPhone cada vez que llega un SMS del banco.
    Se autentica con un token propio (cabecera X-Token-Ingesta), no con la sesión:
    el atajo no puede renovar un JWT.
    """
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'ingesta'

    def post(self, request):
        token = request.headers.get('X-Token-Ingesta', '').strip()
        perfil = (
            PerfilUsuario.objects.select_related('usuario').filter(token_ingesta=_hash_token(token)).first()
            if len(token) >= 20 else None
        )
        if not perfil:
            return Response({'error': 'Token inválido.', 'mensaje': 'FinTracker: token inválido, genera uno nuevo.'},
                            status=status.HTTP_401_UNAUTHORIZED)

        # Se marca antes de validar: así la app muestra que el atajo sí llamó,
        # aunque haya mandado el SMS vacío (variable mal elegida en Atajos)
        perfil.token_ingesta_usado = timezone.now()
        perfil.save(update_fields=['token_ingesta_usado'])

        texto = str(request.data.get('texto', ''))[:1000]
        if not texto.strip():
            return Response({'error': 'El SMS llegó vacío.', 'mensaje': 'Conexión OK. Falta el texto del SMS.'},
                            status=status.HTTP_400_BAD_REQUEST)

        if not parece_sms(texto):
            # No se guarda: así, cuando se arregle el atajo, el SMS real no choca con este
            return Response({
                'error': 'Lo que llegó no es el texto de un SMS.',
                'mensaje': f'FinTracker recibió «{fragmento(texto)}» y no el SMS. En el atajo, el campo '
                           'texto debe ser la variable Entrada del atajo (con su propiedad Contenido).',
            }, status=status.HTTP_400_BAD_REQUEST)

        msg, nuevo = procesar_sms(perfil.usuario, str(request.data.get('remitente', '')), texto)
        return Response(
            {'estado': msg.estado, 'mensaje': resumen_para_atajo(msg), 'repetido': not nuevo},
            status=status.HTTP_201_CREATED if nuevo else status.HTTP_200_OK,
        )


class TokenIngestaView(APIView):
    """Crear, consultar y revocar el token del atajo. El token solo se muestra al crearlo."""
    permission_classes = [IsAuthenticated]

    def _estado(self, perfil):
        return {
            'activo': bool(perfil.token_ingesta),
            'creado_en': perfil.token_ingesta_creado,
            'ultimo_uso': perfil.token_ingesta_usado,
        }

    def get(self, request):
        return Response(self._estado(_get_or_create_perfil(request.user)))

    def post(self, request):
        perfil = _get_or_create_perfil(request.user)
        token = secrets.token_urlsafe(32)
        perfil.token_ingesta = _hash_token(token)
        perfil.token_ingesta_creado = timezone.now()
        perfil.token_ingesta_usado = None
        perfil.save(update_fields=['token_ingesta', 'token_ingesta_creado', 'token_ingesta_usado'])
        return Response({**self._estado(perfil), 'token': token}, status=status.HTTP_201_CREATED)

    def delete(self, request):
        perfil = _get_or_create_perfil(request.user)
        perfil.token_ingesta = ''
        perfil.save(update_fields=['token_ingesta'])
        return Response(status=status.HTTP_204_NO_CONTENT)


class ProbarSMSView(APIView):
    """Muestra qué se registraría con un SMS, sin guardar nada."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        texto = str(request.data.get('texto', ''))[:1000].strip()
        if not texto:
            return Response({'error': 'Pega el texto de un SMS.'}, status=status.HTTP_400_BAD_REQUEST)
        remitente = str(request.data.get('remitente', ''))
        datos, metodo, motivo = entender(remitente, texto)
        if not datos or datos.get('clase') == 'otro':
            return Response({'entendido': False, 'metodo': metodo, 'motivo': motivo})
        cuentas = list(Cuenta.objects.filter(usuario=request.user, activa=True))
        campos, motivo = plan_de_registro(
            request.user, datos, cuentas, billetera(remitente, texto), timezone.localdate(),
        )
        if not campos:
            return Response({'entendido': True, 'metodo': metodo, 'datos': datos, 'motivo': motivo})
        return Response({
            'entendido': True,
            'metodo': metodo,
            'datos': datos,
            'registro': {
                'tipo': campos['tipo'],
                'nombre': campos['nombre'],
                'monto': campos['monto'],
                'fecha': campos['fecha'],
                'cuenta_origen': getattr(campos.get('cuenta_origen'), 'nombre', None),
                'cuenta_destino': getattr(campos.get('cuenta_destino'), 'nombre', None),
            },
        })


class MensajeBancoViewSet(viewsets.ReadOnlyModelViewSet):
    """Bandeja de SMS: los que quedaron por revisar y el historial de lo registrado."""
    serializer_class = MensajeBancoSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        qs = MensajeBanco.objects.filter(usuario=self.request.user).select_related('transaccion')
        estado = self.request.query_params.get('estado')
        return qs.filter(estado=estado) if estado else qs

    def list(self, request, *args, **kwargs):
        # Los últimos 100 bastan para la bandeja
        return Response(self.get_serializer(self.get_queryset()[:100], many=True).data)

    @action(detail=True, methods=['post'])
    def descartar(self, request, pk=None):
        msg = self.get_object()
        msg.estado = 'descartado'
        msg.save(update_fields=['estado'])
        return Response(self.get_serializer(msg).data)

    @action(detail=False, methods=['post'], url_path='releer-ignorados')
    def releer_todos(self, request):
        """Los ignorados de los últimos 60 días, leídos otra vez con el lector de hoy."""
        return Response({'registrados': releer_ignorados(request.user)})

    @action(detail=True, methods=['post'], url_path='releer')
    def releer_mensaje(self, request, pk=None):
        """Un SMS ignorado que sí era un movimiento: se lee de nuevo y se registra si se puede."""
        msg = self.get_object()
        if msg.texto.startswith('(mensaje de seguridad'):
            return Response({'error': 'Ese mensaje no se guardó por seguridad.'}, status=status.HTTP_400_BAD_REQUEST)
        return Response(self.get_serializer(releer(msg)).data)

    @action(detail=True, methods=['post'], url_path='asignar-cuenta')
    def asignar_cuenta(self, request, pk=None):
        """'*7992 es mi Visa': se guarda en la cuenta y se registra todo lo que esperaba."""
        msg = self.get_object()
        ident = msg.datos.get('digitos') or billetera(msg.remitente, msg.texto)
        if not ident:
            return Response({'error': 'Este SMS no trae número de cuenta.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            cuenta = Cuenta.objects.get(pk=request.data.get('cuenta'), usuario=request.user)
        except (Cuenta.DoesNotExist, ValueError, TypeError):
            return Response({'error': 'Elige una de tus cuentas.'}, status=status.HTTP_400_BAD_REQUEST)
        ident = ident[-4:] if ident.isdigit() else ident.lower()
        actuales = cuenta.terminaciones.split()
        if ident not in actuales:
            cuenta.terminaciones = ' '.join(actuales + [ident])
            cuenta.save(update_fields=['terminaciones'])
        registrados = reprocesar_pendientes(request.user)
        return Response({'registrados': registrados, 'cuenta': cuenta.nombre, 'terminacion': ident})


# ── Notificaciones push ─────────────────────────────────────────────

class PushView(APIView):
    """
    GET: la llave pública para suscribirse y cuántos dispositivos tiene el usuario.
    POST: guarda la suscripción de este dispositivo. DELETE: la borra.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response({
            'clave_publica': os.getenv('VAPID_PUBLIC_KEY', ''),
            'dispositivos': SuscripcionPush.objects.filter(usuario=request.user).count(),
        })

    def post(self, request):
        endpoint = str(request.data.get('endpoint', ''))
        claves = request.data.get('keys') or {}
        if not endpoint.startswith('https://') or not claves.get('p256dh') or not claves.get('auth'):
            return Response({'error': 'Suscripción inválida.'}, status=status.HTTP_400_BAD_REQUEST)
        SuscripcionPush.objects.update_or_create(endpoint=endpoint[:600], defaults={
            'usuario': request.user,
            'p256dh': str(claves['p256dh'])[:200],
            'auth': str(claves['auth'])[:100],
            'dispositivo': str(request.META.get('HTTP_USER_AGENT', ''))[:120],
        })
        return Response({'status': 'ok'}, status=status.HTTP_201_CREATED)

    def delete(self, request):
        SuscripcionPush.objects.filter(usuario=request.user, endpoint=str(request.data.get('endpoint', ''))).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class ProbarPushView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'login'

    def post(self, request):
        n = notificaciones.enviar(request.user, 'Notificaciones activadas',
                                  'Así te vamos a avisar de los cortes y pagos de tus tarjetas.', url='/configuracion')
        if not n:
            return Response({'error': 'No se pudo enviar. Vuelve a activar las notificaciones.'}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'enviadas': n})


@method_decorator(csrf_exempt, name='dispatch')
class RecordatoriosView(APIView):
    """Lo llama GitHub Actions una vez al día, con el header X-Cron-Token."""
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        esperado = os.getenv('RECORDATORIOS_TOKEN', '')
        recibido = request.META.get('HTTP_X_CRON_TOKEN', '')
        if not esperado or not secrets.compare_digest(esperado, recibido):
            return Response(status=status.HTTP_403_FORBIDDEN)
        return Response(notificaciones.enviar_recordatorios())


class SemanaView(APIView):
    """GET: cómo va la semana frente al tope. PATCH {tope}: lo cambia (null = sin tope)."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        # ?fecha=2026-11-12: la semana que contiene ese día (para el detalle desde Gráficas)
        fecha = None
        if request.query_params.get('fecha'):
            try:
                fecha = date.fromisoformat(request.query_params['fecha'])
            except ValueError:
                return Response({'error': 'Fecha inválida.'}, status=status.HTTP_400_BAD_REQUEST)
        return Response(semana.estado_semana(request.user, timezone.localdate(), fecha))

    def patch(self, request):
        tope = request.data.get('tope')
        if tope in (None, ''):
            tope = None
        else:
            try:
                tope = int(tope)
            except (TypeError, ValueError):
                return Response({'error': 'El tope debe ser un número.'}, status=status.HTTP_400_BAD_REQUEST)
            if not (1_000 <= tope <= 1_000_000_000):
                return Response({'error': 'Pon un tope entre $1.000 y $1.000.000.000.'}, status=status.HTTP_400_BAD_REQUEST)
        PerfilUsuario.objects.update_or_create(usuario=request.user, defaults={'tope_semanal': tope})
        hoy = timezone.localdate()
        semana.revisar_tope(request.user, hoy)
        return Response(semana.estado_semana(request.user, hoy))


class TasasView(APIView):
    """Pesos por dólar y por euro, con la hora de la última actualización."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            return Response(monedas.info_tasas())
        except monedas.SinTasa:
            return Response({'error': 'No hay tasa de cambio disponible ahora. Intenta en un momento.'},
                            status=status.HTTP_503_SERVICE_UNAVAILABLE)


class SemanasMesView(APIView):
    """GET ?mes=2026-11: cada semana del mes frente al tope semanal (para Gráficas)."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        hoy = timezone.localdate()
        try:
            anio, mes = (int(x) for x in request.query_params.get('mes', f'{hoy.year}-{hoy.month}').split('-'))
            date(anio, mes, 1)
        except ValueError:
            return Response({'error': 'Mes inválido.'}, status=status.HTTP_400_BAD_REQUEST)
        return Response(semana.semanas_del_mes(request.user, hoy, anio, mes))
