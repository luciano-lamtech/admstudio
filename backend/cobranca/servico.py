"""
Cobrança do pagador (boleto) e ciclo de vida da assinatura.
Um pagador pode ter vários CPFs/CNPJs (assinantes) e recebe um único boleto com o valor total.
"""
import re
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from authentication.utils import register_tenant_connection
from core.models import Pagador
from negocio.models import UnidadeNegocio
from core.models import ProdutoPreco
from .gateways import digitos as _digitos
from .gateways import gateway_para_novas_cobrancas, mais_um_mes as _mais_um_mes, obter_gateway

DIAS_AVISO_ANTES_TESTE = 5          # e-mail avisando o fim do teste
DIAS_PARA_DEVEDOR = 1               # 1 dia de atraso: devedor
DIAS_PARA_INATIVO = 30              # 30 dias de atraso: inativo (login bloqueado)


def _hoje():
    return timezone.localdate()


def precos():
    """Valores vigentes, vindos da tabela ProdutoPreco (banco central)."""
    tabela = dict(ProdutoPreco.objects.filter(ativo=True).values_list('codigo', 'valor'))
    return {
        'assinatura_base': Decimal(str(tabela.get('assinatura_base', '49.90'))),
        'unidade_adicional': Decimal(str(tabela.get('unidade_adicional', '19.90'))),
    }


def calcular_tenant(tenant, p=None):
    """Valor mensal de um estabelecimento: base (com 1 unidade) + unidades extras não inativas."""
    p = p or precos()
    alias = register_tenant_connection(tenant)
    unidades = UnidadeNegocio.objects.using(alias).exclude(status='inativo').count()
    extras = max(unidades - 1, 0)
    return p['assinatura_base'] + p['unidade_adicional'] * extras, unidades


def valor_pagador(pagador):
    p = precos()
    total = Decimal('0')
    for tenant in pagador.tenants.all():
        valor, _ = calcular_tenant(tenant, p)
        total += valor
    return total


def cancelar_cobranca(pagador):
    """Cancela a assinatura em aberto, no gateway onde ela foi emitida."""
    if not pagador.tem_assinatura_externa:
        return
    obter_gateway(pagador.gateway_da_cobranca).cancelar(pagador)
    pagador.gateway_cobranca = ''
    pagador.save(update_fields=['gateway_cobranca'])


def gerar_cobranca(pagador):
    """
    Cancela a cobrança anterior (se houver, no gateway dela) e gera uma nova com o valor
    total atual, no gateway escolhido para o pagador (ou o padrão do sistema).
    """
    total = valor_pagador(pagador)
    if total <= 0:
        raise ValueError('Nenhum assinante ativo para cobrar.')

    gateway = gateway_para_novas_cobrancas(pagador)  # valida antes de cancelar a anterior
    cancelar_cobranca(pagador)

    vencimento = _hoje() + timedelta(days=10)
    emissao = gateway.emitir(pagador, total, vencimento)

    # Quem está com o acesso restrito (teste vencido ou inativo) continua restrito
    # até o pagamento ser confirmado; só o "pago" libera (ver sincronizar_pagador).
    situacao_anterior = pagador.status_efetivo()

    pagador.gateway_cobranca = gateway.nome
    pagador.valor_atual = total
    pagador.forma_pagamento = 'boleto'
    pagador.status_cobranca = situacao_anterior if situacao_anterior in ('vencido', 'inativo') else 'ativo'
    pagador.data_vencimento = vencimento
    pagador.link_boleto = emissao.link
    pagador.linha_digitavel = emissao.linha_digitavel
    pagador.save(update_fields=['gateway_cobranca', 'valor_atual', 'forma_pagamento', 'status_cobranca',
                                'data_vencimento', 'link_boleto', 'linha_digitavel'])
    return emissao


def boleto_vigente(pagador):
    """True se já existe um boleto em aberto, dentro do vencimento, que pode ser reaproveitado."""
    return bool(
        pagador.tem_assinatura_externa and pagador.link_boleto
        and pagador.data_vencimento and pagador.data_vencimento >= _hoje()
    )


def garantir_boleto(pagador):
    """Usado pela tela "Minha assinatura": reaproveita o boleto em aberto ou gera um novo."""
    if not boleto_vigente(pagador):
        gerar_cobranca(pagador)
    return pagador


def _enviar_email(pagador, assunto, texto):
    try:
        send_mail(assunto, texto, settings.DEFAULT_FROM_EMAIL, [pagador.email], fail_silently=False)
    except Exception:
        pass  # falha de e-mail não pode travar o ciclo de cobrança


def avisar_fim_teste(pagador):
    _enviar_email(
        pagador,
        'ADMSTUDIO - Seu teste termina em breve',
        f'Olá, {pagador.nome}!\n\n'
        f'Seu período de teste do ADMSTUDIO termina em {pagador.teste_ate:%d/%m/%Y}. '
        'A partir dessa data, a mensalidade passa a ser cobrada por boleto (com Pix), '
        'enviado por e-mail.\n\nQualquer dúvida, responda este e-mail.',
    )
    pagador.aviso_teste_enviado = True
    pagador.save(update_fields=['aviso_teste_enviado'])


def _avisar_mudanca(pagador, novo):
    textos = {
        'devedor': 'Identificamos um pagamento em atraso. Regularize o boleto para evitar o bloqueio do acesso.',
        'inativo': 'Sua assinatura está inativa por falta de pagamento e o acesso ao sistema foi bloqueado. '
                   'Regularize o boleto para reativar.',
        'ativo': 'Pagamento confirmado. Obrigado!',
    }
    if novo in textos:
        _enviar_email(pagador, f'ADMSTUDIO - Assinatura {dict(Pagador.STATUS_CHOICES).get(novo, novo)}',
                      f'Olá, {pagador.nome}!\n\n{textos[novo]}')


def sincronizar_pagador(pagador):
    """
    Consulta o gateway da cobrança atual (Efí ou Asaas) e atualiza o status: ativo, devedor (1 dia) ou inativo (30 dias).
    Pagamento confirmado libera o acesso e garante mais um mês de uso.
    """
    situacao = obter_gateway(pagador.gateway_da_cobranca).consultar(pagador)
    anterior = pagador.status_cobranca
    hoje = _hoje()

    if situacao.pago:
        novo = 'ativo'
        if situacao.proximo_vencimento:
            pagador.data_vencimento = situacao.proximo_vencimento
        elif anterior != 'ativo' or not pagador.data_vencimento:
            # O gateway não informou a próxima cobrança: garante um mês de uso.
            # Quem estava restrito (teste vencido / inativo) ganha um mês a contar de hoje;
            # nos demais casos, a contar do vencimento do boleto pago (se ainda não passou).
            if anterior in ('teste', 'vencido', 'inativo') or not pagador.data_vencimento:
                base = hoje
            else:
                base = max(hoje, pagador.data_vencimento)
            pagador.data_vencimento = _mais_um_mes(base)
    elif pagador.status_efetivo() in ('vencido', 'inativo'):
        novo = pagador.status_efetivo()  # continua restrito até o pagamento ser confirmado
    else:
        atraso = (hoje - pagador.data_vencimento).days if pagador.data_vencimento else 0
        if atraso >= DIAS_PARA_INATIVO:
            novo = 'inativo'
        elif atraso >= DIAS_PARA_DEVEDOR:
            novo = 'devedor'
        else:
            novo = 'ativo'

    pagador.status_cobranca = novo
    pagador.save(update_fields=['status_cobranca', 'data_vencimento'])
    if novo != anterior:
        _avisar_mudanca(pagador, novo)
    return novo


def executar_ciclo():
    """
    Roda uma vez por dia. Para cada pagador:
    - teste: avisa 5 dias antes do fim e gera o boleto no fim do teste;
    - demais: consulta a Efí e atualiza o status (em dia, devedor ou inativo).
    """
    hoje = _hoje()
    resultado = []
    for pagador in Pagador.objects.all():
        try:
            situacao = pagador.status_efetivo()
            if situacao == 'teste':
                if (pagador.teste_ate and not pagador.aviso_teste_enviado
                        and pagador.teste_ate - timedelta(days=DIAS_AVISO_ANTES_TESTE) <= hoje):
                    avisar_fim_teste(pagador)
                resultado.append((pagador.nome, 'em teste'))
            elif situacao == 'vencido' and not pagador.tem_assinatura_externa:
                # teste acabou: gera o boleto (a pessoa fica restrita à tela de assinatura até pagar)
                if pagador.forma_pagamento == 'boleto':
                    gerar_cobranca(pagador)
                    resultado.append((pagador.nome, 'boleto gerado'))
                else:
                    resultado.append((pagador.nome, 'teste vencido'))
            elif pagador.tem_assinatura_externa:
                novo = sincronizar_pagador(pagador)
                resultado.append((pagador.nome, novo))
            else:
                resultado.append((pagador.nome, 'sem cobrança gerada'))
        except Exception as exc:
            resultado.append((pagador.nome, f'erro: {exc}'))
    return resultado


def resumo_pagador(pagador):
    """Dados para a tela 'Minha assinatura': contas do pagador, valor total e preços vigentes."""
    p = precos()
    contas = []
    total = Decimal('0')
    for tenant in pagador.tenants.all():
        valor, unidades = calcular_tenant(tenant, p)
        total += valor
        contas.append({
            'nome': tenant.nome_fantasia or tenant.razao_social,
            'cnpj_cpf': tenant.cnpj_cpf,
            'unidades_ativas': unidades,
            'valor': str(valor),
        })
    return {
        'valor_total': str(total),
        'contas': contas,
        'precos': {k: str(v) for k, v in p.items()},
        'forma_pagamento': pagador.forma_pagamento,
        'status_cobranca': pagador.status_efetivo(),
        'bloqueado': pagador.bloqueado,
        'teste_ate': pagador.teste_ate,
        'valor_atual': str(pagador.valor_atual),
        'data_vencimento': pagador.data_vencimento,
        'link_boleto': pagador.link_boleto if boleto_vigente(pagador) else '',
        'linha_digitavel': pagador.linha_digitavel if boleto_vigente(pagador) else '',
        'tem_boleto': boleto_vigente(pagador),
    }


def atualizar_cobranca(tenant):
    """Chamado quando uma unidade é criada, ativada ou inativada: refaz o boleto com o novo valor."""
    if tenant is None or tenant.pagador_id is None:
        return None
    pagador = tenant.pagador
    if not pagador.tem_assinatura_externa:
        return None  # ainda em teste: o valor será calculado quando o boleto for gerado
    return gerar_cobranca(pagador)


def vincular_ao_pagador(tenant, cpf_responsavel):
    """
    Liga o assinante ao pagador pelo CPF do responsável.
    Se o pagador já existe, o assinante herda a forma de pagamento dele
    e o boleto é refeito com o novo valor total.
    """
    doc = _digitos(cpf_responsavel)
    pagador, criado = Pagador.objects.get_or_create(
        cpf_cnpj=doc,
        defaults={'nome': tenant.nome_responsavel or tenant.razao_social,
                  'email': tenant.email_responsavel},
    )
    tenant.pagador = pagador
    tenant.save(update_fields=['pagador'])
    if not criado and pagador.tem_assinatura_externa:
        gerar_cobranca(pagador)
    return pagador, criado
