from datetime import timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from . import monedas
from .models import Cuenta, TasaCambio, Transaccion, TransaccionRecurrente


def poner_tasas(usd=4000, eur=4500, hace=timedelta(0)):
    for m, cop in (('USD', usd), ('EUR', eur)):
        TasaCambio.objects.update_or_create(moneda=m, defaults={'cop': cop, 'actualizada': timezone.now() - hace})


class TasasTests(TestCase):
    def respuesta(self, cop=3500, eur=0.875, campo='conversion_rates'):
        r = MagicMock()
        r.json.return_value = {'result': 'success', campo: {'COP': cop, 'EUR': eur, 'USD': 1}}
        return r

    @patch.dict('os.environ', {'EXCHANGE_RATE_API_KEY': 'clave123'})
    def test_descarga_con_la_clave_y_guarda(self):
        with patch('core.monedas.requests.get', return_value=self.respuesta()) as get:
            t = monedas.tasas()
        self.assertIn('/v6/clave123/latest/USD', get.call_args.args[0])
        self.assertEqual((t['USD'], t['EUR']), (Decimal('3500'), Decimal('4000')))   # 3500 / 0.875
        self.assertEqual(TasaCambio.objects.count(), 2)

    @patch.dict('os.environ', {'EXCHANGE_RATE_API_KEY': 'mala'})
    def test_si_la_clave_falla_usa_la_abierta(self):
        with patch('core.monedas.requests.get', side_effect=[ValueError(), self.respuesta(campo='rates')]) as get:
            t = monedas.tasas()
        self.assertIn('open.er-api.com', get.call_args.args[0])
        self.assertEqual(t['USD'], Decimal('3500'))

    def test_vigentes_no_llama_a_la_api(self):
        poner_tasas()
        with patch('core.monedas.requests.get') as get:
            self.assertEqual(monedas.tasas()['USD'], Decimal('4000'))
        get.assert_not_called()

    def test_viejas_se_refrescan_y_si_falla_sigue_con_las_guardadas(self):
        poner_tasas(hace=timedelta(hours=7))
        with patch('core.monedas.requests.get', side_effect=ValueError()):
            self.assertEqual(monedas.tasas()['USD'], Decimal('4000'))

    def test_sin_ninguna_tasa(self):
        with patch('core.monedas.requests.get', side_effect=ValueError()), self.assertRaises(monedas.SinTasa):
            monedas.tasas()


class CompletarMontosTests(TestCase):
    def setUp(self):
        poner_tasas()
        self.cop = Cuenta(moneda='COP')
        self.usd = Cuenta(moneda='USD')
        self.eur = Cuenta(moneda='EUR')

    def test_casos(self):
        c = monedas.completar_montos
        self.assertEqual(c(self.cop, None, monto=50000)['moneda'], 'COP')
        r = c(self.usd, None, monto_moneda='12.99')
        self.assertEqual((r['monto'], r['moneda'], r['monto_moneda']), (51960, 'USD', Decimal('12.99')))
        # De pesos a dólares: cada lado su monto, la tasa sale de ahí
        r = c(self.cop, self.usd, monto=400000, monto_moneda='105')
        self.assertEqual((r['monto'], r['monto_moneda'], r['tasa']), (400000, Decimal('105.00'), Decimal('3809.5238')))
        # Falta un lado: se calcula con la de hoy
        self.assertEqual(c(self.cop, self.usd, monto=400000)['monto_moneda'], Decimal('100.00'))
        # Netflix en dólares con la tarjeta en pesos
        r = c(self.cop, None, moneda='USD', monto_moneda='12.99')
        self.assertEqual((r['monto'], r['moneda']), (51960, 'USD'))
        # Euros en una cuenta en dólares: se pasa por pesos
        r = c(self.usd, None, moneda='EUR', monto_moneda='10')
        self.assertEqual((r['monto'], r['monto_moneda']), (45000, Decimal('11.25')))
        with self.assertRaises(ValueError):
            c(self.usd, self.eur, monto_moneda='10')
        with self.assertRaises(ValueError):
            c(self.usd, None)


class CuentasEnDolaresTests(TestCase):
    def setUp(self):
        poner_tasas()
        self.ana = User.objects.create_user('ana', password='x')
        self.api = APIClient()
        self.api.force_authenticate(self.ana)
        self.pesos = Cuenta.objects.create(usuario=self.ana, nombre='Bancolombia', balance_inicial=1_000_000)
        r = self.api.post('/api/cuentas/', {'nombre': 'Wise', 'tipo': 'activo', 'moneda': 'USD',
                                            'balance_inicial': '1000.50'}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.wise = Cuenta.objects.get(nombre='Wise')

    def cuenta(self, nombre):
        return next(c for c in self.api.get('/api/cuentas/').data if c['nombre'] == nombre)

    def test_gasto_en_dolares_y_saldos(self):
        r = self.api.post('/api/transacciones/', {'nombre': 'Netflix', 'tipo': 'gasto', 'fecha': '2026-12-01',
                                                  'cuenta_origen': self.wise.id, 'monto_moneda': '12.99'},
                          format='json')
        self.assertEqual((r.status_code, r.data['monto'], r.data['moneda']), (201, 51960, 'USD'))
        w = self.cuenta('Wise')
        self.assertEqual((w['moneda'], w['balance_actual'], w['balance_cop']), ('USD', Decimal('987.51'), 3950040))
        self.assertEqual(self.cuenta('Bancolombia')['balance_cop'], 1_000_000)

    def test_transferencia_de_pesos_a_dolares(self):
        r = self.api.post('/api/transacciones/', {'nombre': 'Cambio', 'tipo': 'transferencia', 'fecha': '2026-12-01',
                                                  'cuenta_origen': self.pesos.id, 'cuenta_destino': self.wise.id,
                                                  'monto': 400000, 'monto_moneda': '100'}, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(self.cuenta('Bancolombia')['balance_actual'], 600_000)
        self.assertEqual(self.cuenta('Wise')['balance_actual'], Decimal('1100.50'))

    def test_editar_no_cambia_los_pesos_aunque_se_mueva_el_dolar(self):
        r = self.api.post('/api/transacciones/', {'nombre': 'Netflix', 'tipo': 'gasto', 'fecha': '2026-12-01',
                                                  'cuenta_origen': self.wise.id, 'monto_moneda': '10'}, format='json')
        poner_tasas(usd=5000)
        r = self.api.patch(f'/api/transacciones/{r.data["id"]}/', {'nombre': 'Netflix USA'}, format='json')
        self.assertEqual(r.data['monto'], 40000)
        r = self.api.patch(f'/api/transacciones/{r.data["id"]}/', {'monto_moneda': '20'}, format='json')
        self.assertEqual(r.data['monto'], 80000)   # el monto cambió: misma tasa del día que se registró

    def test_reglas_de_moneda(self):
        Transaccion.objects.create(usuario=self.ana, nombre='x', monto=1000, moneda='USD', monto_moneda=1,
                                   tipo='gasto', fecha=timezone.localdate(), cuenta_origen=self.wise)
        r = self.api.patch(f'/api/cuentas/{self.wise.id}/', {'moneda': 'EUR'}, format='json')
        self.assertEqual(r.status_code, 400)
        r = self.api.post('/api/cuentas/', {'nombre': 'Visa', 'tipo': 'credito', 'moneda': 'USD',
                                            'dia_corte': 15, 'dia_pago': 30}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_recurrente_en_dolares(self):
        TransaccionRecurrente.objects.create(usuario=self.ana, nombre='iCloud', monto=3, tipo='gasto',
                                             frecuencia='diaria', cuenta_origen=self.wise)
        self.api.post('/api/recurrentes/ejecutar/')
        t = Transaccion.objects.get(nombre='iCloud')
        self.assertEqual((t.monto, t.moneda, t.monto_moneda), (12000, 'USD', Decimal('3.00')))

    def test_endpoint_de_tasas(self):
        r = self.api.get('/api/tasas/')
        self.assertEqual(r.data['tasas'], {'USD': 4000.0, 'EUR': 4500.0})


class VariacionTests(TestCase):
    def test_variacion_contra_ayer(self):
        from .models import TasaDiaria
        poner_tasas(usd=4010)
        TasaDiaria.objects.create(moneda='USD', fecha=timezone.localdate() - timedelta(days=1), cop=4000)
        info = monedas.info_tasas()
        self.assertEqual(info['variacion'], {'USD': 10.0, 'EUR': None})

    def test_al_refrescar_guarda_la_del_dia(self):
        from .models import TasaDiaria
        r = MagicMock()
        r.json.return_value = {'rates': {'COP': 3500, 'EUR': 0.875}}
        with patch('core.monedas.requests.get', return_value=r):
            monedas.tasas()
        self.assertEqual(TasaDiaria.objects.get(moneda='USD').cop, Decimal('3500'))
