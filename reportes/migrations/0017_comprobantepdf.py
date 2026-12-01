from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('reportes', '0016_folio_inmutable_y_estado_pendiente'),
    ]

    operations = [
        migrations.CreateModel(
            name='ComprobantePDF',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('codigo_qr_hash', models.CharField(editable=False, help_text='Hash SHA-256 único para verificar la autenticidad del comprobante.', max_length=64, unique=True)),
                ('archivo_pdf', models.FileField(blank=True, help_text='Copia del PDF emitido al momento de la recepción formal.', null=True, upload_to='comprobantes/')),
                ('timestamp_emision', models.DateTimeField(auto_now_add=True)),
                ('registro', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='comprobante', to='reportes.ubicacionfotografica')),
            ],
            options={
                'verbose_name': 'Comprobante PDF',
                'verbose_name_plural': 'Comprobantes PDF',
                'ordering': ['-timestamp_emision'],
            },
        ),
    ]
