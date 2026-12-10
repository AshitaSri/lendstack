{#- Keyed hash (HMAC-SHA256) of a personal value, as 64 lowercase hex characters.

    Why KEYED: there are only ~1 billion possible SSNs, so a plain SHA-256 of an SSN can be
    reversed by hashing every possible SSN and comparing. With a secret key (PII_HASH_KEY in
    .env), nobody without the key can do that. The same value + key always gives the same hash,
    so hashed columns can still be joined and counted. Null stays null. -#}
{% macro pii_hash(expression) -%}
    lower(to_hex(hmac_sha256(to_utf8({{ expression }}), to_utf8('{{ env_var("PII_HASH_KEY") }}'))))
{%- endmacro %}
