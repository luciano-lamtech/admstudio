"""
Cliente mínimo da API da Asaas v3 (JSON, só biblioteca padrão).
Documentação: https://docs.asaas.com
Autenticação: header `access_token`. Contas novas exigem o header `User-Agent`.
"""
import json
import urllib.error
import urllib.request

from django.conf import settings

from .erros import GatewayError


class AsaasError(GatewayError):
    pass


def _base():
    if settings.ASAAS_BASE_URL:
        return settings.ASAAS_BASE_URL.rstrip('/')
    if settings.ASAAS_AMBIENTE == 'producao':
        return 'https://api.asaas.com/v3'
    return 'https://api-sandbox.asaas.com/v3'


def _descricao_erro(conteudo):
    try:
        erros = json.loads(conteudo).get('errors') or []
        textos = [e.get('description') for e in erros if e.get('description')]
        if textos:
            return ' '.join(textos)
    except (ValueError, AttributeError):
        pass
    return conteudo[:300]


def chamar(metodo, caminho, corpo=None):
    """Faz a chamada autenticada e devolve o JSON da resposta (listas vêm em ['data'])."""
    if not settings.ASAAS_API_KEY:
        raise AsaasError('ASAAS_API_KEY não está configurada no servidor.')
    req = urllib.request.Request(
        _base() + caminho,
        data=json.dumps(corpo).encode() if corpo is not None else None,
        method=metodo,
    )
    req.add_header('Content-Type', 'application/json')
    req.add_header('access_token', settings.ASAAS_API_KEY)
    req.add_header('User-Agent', 'ADMSTUDIO')
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            conteudo = resp.read()
    except urllib.error.HTTPError as exc:
        detalhe = _descricao_erro(exc.read().decode(errors='ignore'))
        if exc.code == 401:
            detalhe = (f'chave inválida. Confira ASAAS_API_KEY e se ASAAS_AMBIENTE '
                       f'({settings.ASAAS_AMBIENTE}) é o mesmo da chave. {detalhe}')
        raise AsaasError(f'Asaas respondeu {exc.code} em {caminho}: {detalhe}')
    except (urllib.error.URLError, OSError) as exc:
        raise AsaasError(f'Sem conexão com a Asaas: {exc}')
    try:
        return json.loads(conteudo) if conteudo else {}
    except ValueError:
        raise AsaasError(f'Resposta inesperada da Asaas em {caminho}.')
