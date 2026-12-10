{#- A reusable test: every value in the column must be greater than zero.
    (A dbt test is a query that returns the BAD rows; zero rows = pass.) -#}
{% test positive(model, column_name) %}
    select {{ column_name }}
    from {{ model }}
    where {{ column_name }} <= 0
{% endtest %}
