from django.db import migrations, models


def crear_triggers_folio_inmutable(apps, schema_editor):
    """Crea triggers a nivel de BD para impedir modificar o borrar folios (ERS-RN-03)."""
    vendor = schema_editor.connection.vendor
    if vendor == 'sqlite':
        schema_editor.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trg_ubicacion_folio_inmutable_update
            BEFORE UPDATE OF folio ON reportes_ubicacionfotografica
            FOR EACH ROW
            WHEN OLD.folio IS NOT NULL AND (NEW.folio IS NULL OR NEW.folio != OLD.folio)
            BEGIN
                SELECT RAISE(ABORT, 'ERS-RN-03: El folio es inmutable y no puede modificarse.');
            END;
            """
        )
        schema_editor.execute(
            """
            CREATE TRIGGER IF NOT EXISTS trg_ubicacion_folio_inmutable_delete
            BEFORE DELETE ON reportes_ubicacionfotografica
            FOR EACH ROW
            WHEN OLD.folio IS NOT NULL
            BEGIN
                SELECT RAISE(ABORT, 'ERS-RN-03: Los reportes con folio no pueden eliminarse.');
            END;
            """
        )
    elif vendor == 'postgresql':
        schema_editor.execute(
            """
            CREATE OR REPLACE FUNCTION fn_proteger_folio_ubicacion()
            RETURNS TRIGGER AS $$
            BEGIN
                IF TG_OP = 'DELETE' THEN
                    IF OLD.folio IS NOT NULL THEN
                        RAISE EXCEPTION 'ERS-RN-03: Los reportes con folio no pueden eliminarse.';
                    END IF;
                    RETURN OLD;
                END IF;
                IF TG_OP = 'UPDATE' THEN
                    IF OLD.folio IS NOT NULL AND NEW.folio IS DISTINCT FROM OLD.folio THEN
                        RAISE EXCEPTION 'ERS-RN-03: El folio es inmutable y no puede modificarse.';
                    END IF;
                    RETURN NEW;
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            """
        )
        schema_editor.execute(
            'DROP TRIGGER IF EXISTS trg_ubicacion_folio_inmutable ON reportes_ubicacionfotografica;'
        )
        schema_editor.execute(
            """
            CREATE TRIGGER trg_ubicacion_folio_inmutable
            BEFORE UPDATE OR DELETE ON reportes_ubicacionfotografica
            FOR EACH ROW
            EXECUTE FUNCTION fn_proteger_folio_ubicacion();
            """
        )


def eliminar_triggers_folio_inmutable(apps, schema_editor):
    """Elimina los triggers de protección de folio al revertir la migración."""
    vendor = schema_editor.connection.vendor
    if vendor == 'sqlite':
        schema_editor.execute(
            'DROP TRIGGER IF EXISTS trg_ubicacion_folio_inmutable_update;'
        )
        schema_editor.execute(
            'DROP TRIGGER IF EXISTS trg_ubicacion_folio_inmutable_delete;'
        )
    elif vendor == 'postgresql':
        schema_editor.execute(
            'DROP TRIGGER IF EXISTS trg_ubicacion_folio_inmutable ON reportes_ubicacionfotografica;'
        )
        schema_editor.execute(
            'DROP FUNCTION IF EXISTS fn_proteger_folio_ubicacion();'
        )


class Migration(migrations.Migration):

    dependencies = [
        ('reportes', '0015_actualizacion_final'),
    ]

    operations = [
        migrations.AlterField(
            model_name='ubicacionfotografica',
            name='estado_analisis',
            field=models.CharField(
                choices=[
                    ('PENDIENTE_ANALISIS', 'Pendiente de Análisis'),
                    ('SIN_ANALIZAR', 'Sin analizar'),
                    ('EN_COLA', 'En cola'),
                    ('PROCESANDO', 'Procesando'),
                    ('COMPLETADO', 'Completado'),
                    ('ERROR', 'Error al analizar'),
                ],
                default='PENDIENTE_ANALISIS',
                help_text='Estado del análisis por IA en el pipeline de Celery.',
                max_length=20,
            ),
        ),
        migrations.RunPython(
            crear_triggers_folio_inmutable,
            reverse_code=eliminar_triggers_folio_inmutable,
        ),
    ]
