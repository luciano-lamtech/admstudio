"""
Camada multi-gateway de cobrança.

Cada gateway (Efí, Asaas...) implementa a mesma interface:
    emitir(pagador, valor, vencimento) -> Emissao      cria a assinatura mensal e o primeiro boleto
    cancelar(pagador)                                  cancela a assinatura atual desse gateway
    consultar(pagador) -> SituacaoPagamento            diz se o ciclo atual foi pago

Qual gateway emite as NOVAS cobranças de um pagador:
    1) Pagador.gateway (se preenchido no /admin/), senão
    2) ConfiguracaoCobranca.gateway_padrao (/admin/ -> Configuração de cobrança).

Cobranças já emitidas continuam sendo consultadas no gateway onde nasceram
(Pagador.gateway_cobranca), mesmo depois de trocar o gateway.
"""
import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from django.conf import settings

from . import asaas, efi
from .erros import GatewayError


def digitos(texto):
    return re.sub(r'\D', '', texto or '')


def mais_um_mes(data):
    """Soma um mês à data (dia 31 vira o último dia do mês seguinte, se preciso)."""
    mes = data.month % 12 + 1
    ano = data.year + (1 if data.month == 12 else 0)
    return data.replace(year=ano, month=mes, day=min(data.day, calendar.monthrange(ano, mes)[1]))


@dataclass
class Emissao:
    assinatura_id: str
    link: str = ''
    linha_digitavel: str = ''


@dataclass
class SituacaoPagamento:
    pago: bool
    proximo_vencimento: date | None = None


def _data(texto):
    try:
        return datetime.strptime(str(texto)[:10], '%Y-%m-%d').date()
    except ValueError:
        return None


# --------------------------------------------------------------------------- Efí

class EfiGateway:
    nome = 'efi'
    rotulo = 'Efí'

    def _cliente(self, pagador):
        doc = digitos(pagador.cpf_cnpj)
        cliente = {
            'name': pagador.nome,
            'email': pagador.email,
            'phone_number': digitos(pagador.telefone),
            'address': {
                'street': pagador.rua,
                'number': pagador.numero,
                'neighborhood': pagador.bairro,
                'zipcode': digitos(pagador.cep),
                'city': pagador.cidade,
                'complement': pagador.complemento,
                'state': pagador.uf,
            },
        }
        if len(doc) == 14:
            cliente['juridical_person'] = {'corporate_name': pagador.nome, 'cnpj': doc}
        else:
            cliente['cpf'] = doc
        return cliente

    def emitir(self, pagador, valor, vencimento):
        if not pagador.efi_plano_id:
            plano = efi.chamar('POST', '/v1/plan', {
                'name': f'ADMSTUDIO {pagador.nome}'[:100],
                'interval': 1,
                'repeats': None,
            })
            pagador.efi_plano_id = str(plano['plan_id'])
            pagador.save(update_fields=['efi_plano_id'])

        assinatura = efi.chamar('POST', f'/v1/plan/{pagador.efi_plano_id}/subscription', {
            'items': [{'name': 'ADMSTUDIO - Mensalidade', 'value': int(valor * 100), 'amount': 1}],
        })
        assinatura_id = str(assinatura['subscription_id'])
        pagador.efi_assinatura_id = assinatura_id
        pagador.save(update_fields=['efi_assinatura_id'])
        self._registrar_notificacao(assinatura_id, pagador)

        boleto = efi.chamar('POST', f'/v1/subscription/{assinatura_id}/pay', {
            'payment': {
                'banking_billet': {
                    'customer': self._cliente(pagador),
                    'expire_at': vencimento.isoformat(),
                    'message': 'Mensalidade ADMSTUDIO',
                },
            },
        })
        boleto = boleto or {}
        pdf = boleto.get('pdf') or {}
        link = pdf.get('charge') or boleto.get('link') or boleto.get('billet_link') or ''
        return Emissao(assinatura_id, link, boleto.get('barcode') or '')

    def _registrar_notificacao(self, assinatura_id, pagador):
        """Pede à Efí para avisar o nosso webhook quando o boleto for pago."""
        if not settings.EFI_WEBHOOK_URL:
            return
        try:
            efi.chamar('PUT', f'/v1/subscription/{assinatura_id}/metadata', {
                'custom_id': f'pagador-{pagador.pk}',
                'notification_url': settings.EFI_WEBHOOK_URL,
            })
        except efi.EfiError:
            pass  # sem webhook, o ciclo diário e o botão "verificar pagamento" ainda confirmam

    def cancelar(self, pagador):
        if not pagador.efi_assinatura_id:
            return
        try:
            efi.chamar('PUT', f'/v1/subscription/{pagador.efi_assinatura_id}/cancel')
        except efi.EfiError:
            pass  # já cancelada ou expirada na Efí: segue para a nova cobrança
        pagador.efi_assinatura_id = ''
        pagador.save(update_fields=['efi_assinatura_id'])

    def consultar(self, pagador):
        dados = efi.chamar('GET', f'/v1/subscription/{pagador.efi_assinatura_id}')
        historico = sorted(dados.get('history') or [], key=lambda h: str(h.get('created_at', '')))
        ultima = historico[-1] if historico else {}
        proximo = dados.get('next_expire_at')
        return SituacaoPagamento(
            pago=ultima.get('status') == 'paid',
            proximo_vencimento=_data(proximo) if proximo else None,
        )


# ------------------------------------------------------------------------- Asaas

class AsaasGateway:
    nome = 'asaas'
    rotulo = 'Asaas'
    PAGOS = ('RECEIVED', 'CONFIRMED', 'RECEIVED_IN_CASH')
    ABERTOS = ('PENDING', 'OVERDUE')

    def _garantir_cliente(self, pagador):
        if pagador.asaas_customer_id:
            return pagador.asaas_customer_id
        corpo = {
            'name': pagador.nome,
            'cpfCnpj': digitos(pagador.cpf_cnpj),
            'email': pagador.email,
            'externalReference': f'pagador-{pagador.pk}',
        }
        fone = digitos(pagador.telefone)
        if len(fone) == 11:
            corpo['mobilePhone'] = fone
        elif len(fone) == 10:
            corpo['phone'] = fone
        for campo, valor in (('postalCode', digitos(pagador.cep)), ('address', pagador.rua),
                             ('addressNumber', pagador.numero), ('complement', pagador.complemento),
                             ('province', pagador.bairro)):
            if valor:
                corpo[campo] = valor
        cliente = asaas.chamar('POST', '/customers', corpo)
        pagador.asaas_customer_id = str(cliente['id'])
        pagador.save(update_fields=['asaas_customer_id'])
        return pagador.asaas_customer_id

    def _remover_assinatura(self, assinatura_id):
        try:
            asaas.chamar('DELETE', f'/subscriptions/{assinatura_id}')
        except asaas.AsaasError:
            pass

    def emitir(self, pagador, valor, vencimento):
        cliente_id = self._garantir_cliente(pagador)
        assinatura = asaas.chamar('POST', '/subscriptions', {
            'customer': cliente_id,
            'billingType': 'BOLETO',
            'value': float(round(valor, 2)),
            'nextDueDate': vencimento.isoformat(),
            'cycle': 'MONTHLY',
            'description': 'ADMSTUDIO - Mensalidade',
            'externalReference': f'pagador-{pagador.pk}',
        })
        assinatura_id = str(assinatura['id'])
        try:
            pagamentos = (asaas.chamar('GET', f'/subscriptions/{assinatura_id}/payments').get('data')) or []
            if not pagamentos:
                raise asaas.AsaasError('A Asaas ainda não gerou o boleto desta assinatura. Tente novamente em instantes.')
            cobranca = pagamentos[0]
            link = cobranca.get('bankSlipUrl') or cobranca.get('invoiceUrl') or ''
            if not link:
                raise asaas.AsaasError('A Asaas não devolveu o link do boleto.')
            linha = ''
            try:
                campo = asaas.chamar('GET', f'/payments/{cobranca["id"]}/identificationField')
                linha = campo.get('identificationField') or ''
            except asaas.AsaasError:
                pass  # a linha digitável é opcional; o link do boleto basta
        except asaas.AsaasError:
            self._remover_assinatura(assinatura_id)  # não deixa assinatura órfã na Asaas
            raise
        pagador.asaas_assinatura_id = assinatura_id
        pagador.save(update_fields=['asaas_assinatura_id'])
        return Emissao(assinatura_id, link, linha)

    def cancelar(self, pagador):
        if not pagador.asaas_assinatura_id:
            return
        self._remover_assinatura(pagador.asaas_assinatura_id)
        pagador.asaas_assinatura_id = ''
        pagador.save(update_fields=['asaas_assinatura_id'])

    def consultar(self, pagador):
        """
        A Asaas gera uma cobrança por mês dentro da assinatura. O ciclo atual está pago
        quando existe cobrança paga com vencimento >= ao vencimento que guardamos no pagador.
        """
        lista = asaas.chamar('GET', f'/subscriptions/{pagador.asaas_assinatura_id}/payments?limit=100')
        pagamentos = lista.get('data') or []
        referencia = pagador.data_vencimento
        pagos = []
        for p in pagamentos:
            venc = _data(p.get('dueDate'))
            if p.get('status') in self.PAGOS and venc and (referencia is None or venc >= referencia):
                pagos.append(venc)
        if not pagos:
            return SituacaoPagamento(False)
        venc_pago = max(pagos)
        futuros = sorted(
            d for d in (_data(p.get('dueDate')) for p in pagamentos if p.get('status') in self.ABERTOS)
            if d and d > venc_pago
        )
        return SituacaoPagamento(True, futuros[0] if futuros else mais_um_mes(venc_pago))


# ---------------------------------------------------------------------- Registro

_REGISTRO = {g.nome: g for g in (EfiGateway(), AsaasGateway())}


def obter_gateway(nome):
    try:
        return _REGISTRO[nome]
    except KeyError:
        raise GatewayError(f'Gateway de pagamento desconhecido: "{nome}".')


def gateway_para_novas_cobrancas(pagador):
    """Gateway escolhido para o pagador; se ele não tem preferência, o padrão do sistema."""
    from core.models import ConfiguracaoCobranca
    return obter_gateway(pagador.gateway or ConfiguracaoCobranca.atual().gateway_padrao)
