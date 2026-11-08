from django.db import migrations, models


def preparar_dados(apps, schema_editor):
    alias = schema_editor.connection.alias
    Config = apps.get_model('core', 'ConfiguracaoCobranca')
    Pagador = apps.get_model('core', 'Pagador')
    Config.objects.using(alias).get_or_create(pk=1, defaults={'gateway_padrao': 'efi'})
    # cobranças que já existiam são da Efí
    Pagador.objects.using(alias).exclude(efi_assinatura_id='').update(gateway_cobranca='efi')


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0009_pagador_boleto_vencido'),
    ]

    operations = [
        migrations.CreateModel(
            name='ConfiguracaoCobranca',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('gateway_padrao', models.CharField(
                    choices=[('efi', 'Efí'), ('asaas', 'Asaas')], default='efi', max_length=10,
                    help_text='Gateway usado nas NOVAS cobranças. Cobranças já emitidas continuam no gateway de origem.')),
            ],
            options={
                'verbose_name': 'Configuração de cobrança',
                'verbose_name_plural': 'Configuração de cobrança',
                'db_table': 'configuracao_cobranca',
            },
        ),
        migrations.AddField(
            model_name='pagador', name='asaas_customer_id',
            field=models.CharField(blank=True, max_length=40),
        ),
        migrations.AddField(
            model_name='pagador', name='asaas_assinatura_id',
            field=models.CharField(blank=True, max_length=40),
        ),
        migrations.AddField(
            model_name='pagador', name='gateway',
            field=models.CharField(
                blank=True, default='', max_length=10,
                choices=[('', 'Padrão do sistema'), ('efi', 'Efí'), ('asaas', 'Asaas')],
                help_text='Vazio = usa o gateway padrão (Configuração de cobrança). Vale a partir do próximo boleto gerado.'),
        ),
        migrations.AddField(
            model_name='pagador', name='gateway_cobranca',
            field=models.CharField(blank=True, default='', max_length=10),
        ),
        migrations.RunPython(preparar_dados, migrations.RunPython.noop),
    ]
