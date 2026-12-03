from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('clientes', '0002_status_sexo_token'),
    ]

    operations = [
        migrations.AddField(model_name='cliente', name='cep',
                            field=models.CharField(blank=True, max_length=8)),
        migrations.AddField(model_name='cliente', name='numero',
                            field=models.CharField(blank=True, max_length=10)),
        migrations.AddField(model_name='cliente', name='complemento',
                            field=models.CharField(blank=True, max_length=60)),
        migrations.AddField(model_name='cliente', name='bairro',
                            field=models.CharField(blank=True, max_length=100)),
        migrations.AddField(model_name='cliente', name='cidade',
                            field=models.CharField(blank=True, max_length=100)),
        migrations.AddField(model_name='cliente', name='uf',
                            field=models.CharField(blank=True, max_length=2)),
    ]
