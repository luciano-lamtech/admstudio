import re

from rest_framework import serializers
from .models import Cliente


# Campos de texto que são gravados em MAIÚSCULAS.
# O e-mail é exceção: sempre em minúsculas.
CAMPOS_MAIUSCULAS = ['nome', 'cpf_cnpj', 'token', 'endereco', 'observacoes',
                     'complemento', 'bairro', 'cidade', 'uf']


def _so_digitos(valor):
    return re.sub(r'\D', '', valor or '')


class ClienteSerializer(serializers.ModelSerializer):
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    sexo_display = serializers.CharField(source='get_sexo_display', read_only=True)

    class Meta:
        model = Cliente
        fields = ['id', 'nome', 'cpf_cnpj', 'telefone', 'email', 'data_nascimento',
                  'sexo', 'sexo_display', 'token',
                  'cep', 'endereco', 'numero', 'complemento', 'bairro', 'cidade', 'uf',
                  'observacoes', 'status', 'status_display', 'created_at']

    def validate_telefone(self, valor):
        digitos = _so_digitos(valor)
        if len(digitos) not in (10, 11):
            raise serializers.ValidationError('Informe DDD + número (10 ou 11 dígitos).')
        return digitos

    def validate_cep(self, valor):
        digitos = _so_digitos(valor)
        if digitos and len(digitos) != 8:
            raise serializers.ValidationError('O CEP deve ter 8 dígitos.')
        return digitos

    def validate(self, attrs):
        for campo in CAMPOS_MAIUSCULAS:
            if isinstance(attrs.get(campo), str):
                attrs[campo] = attrs[campo].strip().upper()
        if isinstance(attrs.get('numero'), str):
            attrs['numero'] = attrs['numero'].strip().upper()
        if isinstance(attrs.get('email'), str):
            attrs['email'] = attrs['email'].strip().lower()
        return attrs
