from io import StringIO

from django.contrib import admin, messages
from django.core.management import call_command
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from .models import Tenant, RoadmapItem, InstanciaWhatsApp, Pagador, ProdutoPreco, ConfiguracaoCobranca

admin.site.site_header = 'ADMSTUDIO - Administração'
admin.site.site_title = 'ADMSTUDIO'
admin.site.index_title = 'Painel de Administração Central'


@admin.register(InstanciaWhatsApp)
class InstanciaWhatsAppAdmin(admin.ModelAdmin):
    list_display = ('nome', 'nome_instancia', 'numero', 'intervalo_segundos', 'ativo', 'total_assinantes')
    list_editable = ('ativo',)
    search_fields = ('nome', 'nome_instancia', 'numero')

    def total_assinantes(self, obj):
        return obj.assinantes.count()
    total_assinantes.short_description = 'Assinantes vinculados'


@admin.action(description='Gerar NOVO token de integração (invalida o anterior)')
def gerar_novo_token(modeladmin, request, queryset):
    for tenant in queryset:
        tenant.gerar_novo_token()
        tenant.save(update_fields=['token_integracao'])
    modeladmin.message_user(request, f'{queryset.count()} token(s) regenerado(s).')


@admin.register(Tenant)
class TenantAdmin(admin.ModelAdmin):
    change_form_template = 'admin/core/tenant/change_form.html'

    list_display = ('nome_fantasia', 'cnpj_cpf', 'is_active', 'instancia_whatsapp')
    search_fields = ('cnpj_cpf', 'razao_social', 'nome_fantasia')
    list_filter = ('tipo_negocio', 'plano', 'is_active')
    list_select_related = ('instancia_whatsapp',)
    readonly_fields = ('token_integracao',)
    actions = [gerar_novo_token]

    def get_urls(self):
        urls = super().get_urls()
        extra = [
            path('<int:pk>/provisionar/',
                 self.admin_site.admin_view(self.provisionar_view),
                 name='core_tenant_provisionar'),
        ]
        return extra + urls

    def provisionar_view(self, request, pk):
        tenant = get_object_or_404(Tenant, pk=pk)
        if request.method == 'POST':
            email = (request.POST.get('admin_email') or '').strip().lower()
            senha = request.POST.get('admin_senha') or ''
            nome = (request.POST.get('admin_nome') or 'Administrador').strip()
            if not email or not senha:
                messages.error(request, 'Informe o e-mail e a senha do administrador.')
            else:
                saida = StringIO()
                try:
                    call_command(
                        'provision_tenant',
                        cnpj_cpf=tenant.cnpj_cpf,
                        razao_social=tenant.razao_social,
                        nome_fantasia=tenant.nome_fantasia or '',
                        tipo_negocio=tenant.tipo_negocio,
                        db_name=tenant.db_name,
                        db_host=tenant.db_host,
                        db_port=tenant.db_port,
                        db_user=tenant.db_user,
                        db_password=tenant.db_password,
                        admin_email=email,
                        admin_senha=senha,
                        admin_nome=nome,
                        stdout=saida,
                        stderr=saida,
                    )
                    messages.success(request, f'Assinante provisionado. Acesso: {email}')
                except Exception as exc:
                    messages.error(request, f'Falha ao provisionar: {exc}')
                resumo = saida.getvalue().strip().splitlines()
                for linha in resumo[-6:]:
                    messages.info(request, linha)
            return redirect(reverse('admin:core_tenant_change', args=[pk]))

        contexto = dict(
            self.admin_site.each_context(request),
            tenant=tenant,
            title='Provisionar assinante',
            opts=self.model._meta,
        )
        return render(request, 'admin/core/tenant/provisionar.html', contexto)
    fieldsets = (
        ('Dados do assinante', {
            'fields': ('cnpj_cpf', 'razao_social', 'nome_fantasia', 'tipo_negocio', 'plano', 'is_active',
                       'nome_responsavel', 'email_responsavel', 'telefone_responsavel', 'aceite_termos_em', 'pagador'),
        }),
        ('Banco de dados do assinante', {
            'fields': ('usa_servidor_central', 'db_name', 'db_host', 'db_port', 'db_user', 'db_password'),
        }),
        ('WhatsApp / Integração (n8n)', {
            'fields': ('instancia_whatsapp', 'token_integracao'),
            'description': 'O token é usado pelo n8n para acessar a integração deste assinante.',
        }),
    )


@admin.register(RoadmapItem)
class RoadmapItemAdmin(admin.ModelAdmin):
    list_display = ('titulo', 'fase', 'concluido', 'ordem')
    list_editable = ('concluido',)  # marca direto na listagem, sem abrir o registro
    list_filter = ('fase', 'concluido')
    search_fields = ('titulo', 'descricao')
    ordering = ('fase', 'ordem')


@admin.register(ConfiguracaoCobranca)
class ConfiguracaoCobrancaAdmin(admin.ModelAdmin):
    """Uma única linha: escolhe o gateway padrão (Efí ou Asaas) das novas cobranças."""
    list_display = ('__str__',)

    def has_add_permission(self, request):
        return not ConfiguracaoCobranca.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Pagador)
class PagadorAdmin(admin.ModelAdmin):
    list_display = ('nome', 'cpf_cnpj', 'status_cobranca', 'gateway', 'gateway_cobranca', 'forma_pagamento',
                    'valor_atual', 'teste_ate', 'data_vencimento')
    list_filter = ('status_cobranca', 'gateway', 'gateway_cobranca', 'forma_pagamento')
    search_fields = ('nome', 'cpf_cnpj', 'email')
    readonly_fields = ('valor_atual', 'efi_plano_id', 'efi_assinatura_id', 'asaas_customer_id',
                       'asaas_assinatura_id', 'gateway_cobranca', 'status_cobranca', 'link_boleto',
                       'linha_digitavel')
    actions = ['acao_gerar_boleto', 'acao_usar_efi', 'acao_usar_asaas', 'acao_usar_padrao']

    @admin.action(description='Gerar boleto (cancela o anterior e cobra o valor total atual)')
    def acao_gerar_boleto(self, request, queryset):
        from cobranca.servico import gerar_cobranca
        from cobranca.erros import GatewayError
        for pagador in queryset:
            try:
                gerar_cobranca(pagador)
                messages.success(request, f'{pagador.nome}: boleto gerado.')
            except (GatewayError, ValueError) as exc:
                messages.error(request, f'{pagador.nome}: {exc}')

    @admin.action(description='Definir gateway: Efí (vale a partir do próximo boleto)')
    def acao_usar_efi(self, request, queryset):
        queryset.update(gateway='efi')

    @admin.action(description='Definir gateway: Asaas (vale a partir do próximo boleto)')
    def acao_usar_asaas(self, request, queryset):
        queryset.update(gateway='asaas')

    @admin.action(description='Definir gateway: usar o padrão do sistema')
    def acao_usar_padrao(self, request, queryset):
        queryset.update(gateway='')


@admin.register(ProdutoPreco)
class ProdutoPrecoAdmin(admin.ModelAdmin):
    list_display = ('nome', 'codigo', 'valor', 'ativo')
    list_editable = ('valor', 'ativo')
    readonly_fields = ('codigo',)

