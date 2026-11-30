from grunt.metadata.field import FieldType, register_field_type_class


class ValueMappingField(FieldType):
    """DataImport: ``{fieldname: {"value in the file": "value to store"}}``."""

    name = "ValueMapping"
    column_spec = ("JSON",)
    searchable = False
    python_type = "dict[str, dict[str, Any]] | None"


def register():
    register_field_type_class(ValueMappingField)
