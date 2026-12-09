{#- Use the model's schema name as-is ("silver", "gold"), instead of dbt's default
    "<target schema>_<custom schema>" (which would give "silver_gold"). -#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {{ custom_schema_name if custom_schema_name else target.schema }}
{%- endmacro %}
