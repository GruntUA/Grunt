from grunt.metadata.field import FieldType, register_field_type_class


class AutomationParamsField(FieldType):
    """An automation step's parameters - ``{param: value}`` for its step type."""

    name = "AutomationParams"
    column_spec = ("JSON",)
    searchable = False
    python_type = "dict[str, Any] | None"


def register():
    register_field_type_class(AutomationParamsField)
